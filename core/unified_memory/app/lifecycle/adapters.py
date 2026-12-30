# -*- coding: utf-8 -*-
"""adapters — the boundary between core and optional external systems (P3).

Core never imports Hermes, DSH, TDAI or OpenClaw code. Anything that talks to
them is an adapter registered here, and every adapter declares:

    name / version      stable id + its own contract version
    mode                read_only (never writes) | post_commit (runs after a
                        local write has COMMITTED; its failure is queued for
                        retry and never rolls the local write back)
    timeout_s           wall-clock cap per call (enforced by a worker thread;
                        a timed-out call is reported, not killed)
    inputs / outputs    required request keys / guaranteed response keys
    implemented         False = skeleton; every call returns ``unavailable``

Requests carry references (file names, counts, ids), never fact text or
credentials, because a failed request is persisted in the retry queue.
Errors are ``AdapterError(error_class, message)`` with error_class one of
transient / permanent / needs_human / unavailable; any other exception counts
as transient. The idempotency key is ``tasks.idempotency_key`` over
``adapter:<name>`` + {version, request}: a request that already succeeded
after a queued failure is not re-run.

Shipped in P3: two local read-only adapters (session-archive candidates,
repair-existing preview) and skeletons for TDAI sync, OpenClaw
pull/ack/publish and the remaining Hermes side duties. None of them is wired
into any schedule.
"""
from __future__ import annotations

import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from ...infra.vault import ensure_vault
from ..maintain.repair import plan_repair
from . import archive_handoff, tasks
from .contract import scrub

SCHEMA_VERSION = 1
ERROR_CLASSES = ("transient", "permanent", "needs_human", "unavailable")
ARCHIVE_DIRS = archive_handoff.ARCHIVE_DIRS


class AdapterError(Exception):
    def __init__(self, error_class: str, message: str):
        if error_class not in ERROR_CLASSES:
            raise ValueError(f"unknown adapter error class {error_class!r}")
        super().__init__(message)
        self.error_class = error_class


@dataclass(frozen=True)
class AdapterSpec:
    name: str
    version: str
    mode: str
    timeout_s: float
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    implemented: bool
    summary: str


_REGISTRY: dict[str, tuple[AdapterSpec, Callable[[Path, dict], dict]]] = {}
_PROBES: dict[str, Callable[[Path], bool]] = {}


def register(spec: AdapterSpec, fn: Callable[[Path, dict], dict], *, replace: bool = False,
             probe: Callable[[Path], bool] | None = None) -> None:
    """A post-commit adapter must supply a side-effect-free probe to recover automatically."""
    if spec.mode not in ("read_only", "post_commit"):
        raise ValueError(f"adapter mode must be read_only or post_commit, got {spec.mode!r}")
    if spec.name in _REGISTRY and not replace:
        raise ValueError(f"adapter {spec.name!r} is already registered")
    _REGISTRY[spec.name] = (spec, fn)
    _PROBES.pop(spec.name, None)
    if probe is not None:
        _PROBES[spec.name] = probe


def unregister(name: str) -> None:
    _REGISTRY.pop(name, None)
    _PROBES.pop(name, None)


def get_spec(name: str) -> AdapterSpec | None:
    entry = _REGISTRY.get(name)
    return entry[0] if entry else None


def describe() -> list[dict]:
    return [{**asdict(spec), "schema_version": SCHEMA_VERSION} for spec, _fn in
            sorted(_REGISTRY.values(), key=lambda pair: pair[0].name)]


def _kind(spec: AdapterSpec) -> str:
    return f"adapter:{spec.name}"


def _payload(spec: AdapterSpec, request: dict) -> dict:
    return {"version": spec.version, "request": request}


def _call(spec: AdapterSpec, fn, vault: Path, request: dict) -> dict:
    """Validate, run under the timeout, validate the response."""
    if not spec.implemented:
        raise AdapterError("unavailable", f"{spec.name} is not implemented in this runtime")
    missing = [key for key in spec.inputs if key not in request]
    if missing:
        raise AdapterError("permanent", "request is missing: " + ", ".join(missing))
    box: dict = {}

    def worker() -> None:
        try:
            box["out"] = fn(vault, request)
        except BaseException as exc:  # noqa: BLE001 — re-raised in the caller's thread
            box["exc"] = exc

    thread = threading.Thread(target=worker, name=f"adapter-{spec.name}", daemon=True)
    thread.start()
    thread.join(spec.timeout_s)
    if thread.is_alive():
        error = AdapterError("transient", f"{spec.name} timed out after {spec.timeout_s:g}s")
        error.delivery_unknown = spec.mode == "post_commit"
        raise error
    if "exc" in box:
        raise box["exc"]
    out = box.get("out")
    if not isinstance(out, dict) or any(key not in out for key in spec.outputs):
        raise AdapterError("permanent", f"{spec.name} returned a response outside its contract")
    return out


def _deliver(spec: AdapterSpec, fn, vault: Path, payload: dict) -> dict:
    if payload.get("version") != spec.version:
        raise AdapterError("permanent", "adapter version changed")
    guarded = spec.implemented and spec.mode == "post_commit"
    if guarded:
        tasks.mark_delivery(vault, _kind(spec), payload, True)
    try:
        return _call(spec, fn, vault, payload.get("request", {}))
    except TimeoutError as exc:
        error = AdapterError("transient", "adapter timed out")
        error.delivery_unknown = guarded
        raise error from exc
    except AdapterError as exc:
        if guarded and exc.error_class == "unavailable":
            tasks.mark_delivery(vault, _kind(spec), payload, False)
        raise
    except Exception as exc:
        if not guarded:
            raise
        error = AdapterError('transient', 'post-commit delivery not confirmed')
        error.delivery_unknown = True
        raise error from exc


def invoke(vault: Path, name: str, request: dict, *, queue_failures: bool = True) -> dict:
    """Run one adapter; failures become queue items, never exceptions."""
    if name not in _REGISTRY:
        return {"adapter": name, "status": "unavailable", "error_class": "unavailable",
                "message": "unknown adapter"}
    spec, fn = _REGISTRY[name]
    kind, payload = _kind(spec), _payload(spec, request)
    result = {"adapter": name, "version": spec.version,
              "key": tasks.idempotency_key(kind, payload)}
    if queue_failures:
        outcome = tasks.execute(vault, kind, payload, lambda row: _deliver(spec, fn, vault, row))
        status = outcome["result"]
        if status == "already_done":
            return {**result, "status": "ok", "skipped": status}
        if status == "ok":
            return {**result, "status": "ok", "output": outcome["output"]}
        result.update(status="unavailable" if status == "unavailable" else "failed",
                      error_class=outcome.get("error_class", "unavailable"), message=outcome.get("reason", status))
        if status not in ("unavailable", "busy"):
            result["queued"] = outcome.get("status", tasks.RETRYABLE)
        return result
    try:
        output = _call(spec, fn, vault, request)
    except Exception as exc:  # noqa: BLE001 — classified below
        error_class = getattr(exc, "error_class", "transient")
        result.update(status="unavailable" if error_class == "unavailable" else "failed",
                      error_class=error_class, message=scrub(str(exc), vault)[:200])
        return result
    return {**result, "status": "ok", "output": output}


def run_post_commit(vault: Path, names: list[str], event: dict) -> list[dict]:
    """Fire post-commit adapters after a local write already committed."""
    results = []
    for name in names:
        spec = _REGISTRY.get(name, (None, None))[0]
        if spec is not None and spec.mode != "post_commit":
            results.append({"adapter": name, "status": "failed", "error_class": "permanent",
                            "message": "not a post_commit adapter"})
            continue
        results.append(invoke(vault, name, event))
    return results


def retry_handlers(vault: Path) -> dict:
    """``memory retry`` handlers: one per registered adapter kind."""
    handlers = {}
    for spec, fn in _REGISTRY.values():
        if not spec.implemented or (spec.mode == 'post_commit' and spec.name not in _PROBES):
            continue
        handlers[_kind(spec)] = lambda payload, spec=spec, fn=fn: _deliver(spec, fn, vault, payload)
    return handlers


def retry_probes(vault: Path) -> dict:
    probes = {}
    handlers = retry_handlers(vault)
    for spec, _fn in _REGISTRY.values():
        if not spec.implemented:
            continue
        if spec.name in _PROBES:
            probes[_kind(spec)] = lambda payload, check=_PROBES[spec.name]: check(vault)
        elif spec.mode == "read_only":
            probes[_kind(spec)] = lambda payload, check=handlers[_kind(spec)]: check(payload) is not None
    return probes


def retry_routes(vault: Path) -> dict:
    handlers, probes = retry_handlers(vault), retry_probes(vault)
    return {_kind(spec): tasks.RetryRoute('adapters.invoke', spec.name, _kind(spec),
            spec.mode if spec.implemented else 'unimplemented', 'validated adapter response',
            handlers.get(_kind(spec)), probes.get(_kind(spec)), spec.version) for spec, _fn in _REGISTRY.values()}


def _session_archive_candidates(vault: Path, request: dict) -> dict:
    """Read-only: the 候选长期事实 bullets in the daily session archives."""
    since = str(request.get("since", "") or "")
    candidates, archives = archive_handoff.iter_archive_candidates(vault, since)
    return {"archives": archives, "count": len(candidates), "candidates": candidates}


def _repair_existing_preview(vault: Path, request: dict) -> dict:
    """Read-only: what core's own repair-existing would drop (no backup, no write)."""
    ensure_vault(vault)
    drops = {ch.meta["name"]: len(ch.meta["drops"]) for ch in plan_repair(vault).changes
             if ch.op == "rewrite_doc"}
    return {"notes": len(drops), "lines": sum(drops.values()), "by_note": drops}


def _not_implemented(vault: Path, request: dict) -> dict:
    raise AdapterError("unavailable", "not implemented in P3")


def _register_builtins() -> None:
    builtins = [
        (AdapterSpec("session-archive-candidates", "1", "read_only", 30.0, (), ("archives", "count", "candidates"),
                     True, "list 候选长期事实 bullets in 会话归档 daily archives (no inbox write)"),
         _session_archive_candidates),
        (AdapterSpec("repair-existing", "1", "read_only", 30.0, (), ("notes", "lines", "by_note"),
                     True, "preview core repair-existing (apply stays `promoter --repair-existing`)"),
         _repair_existing_preview),
        (AdapterSpec("tdai-sync", "0", "post_commit", 60.0, ("event",), ("synced",),
                     False, "push committed changes to TDAI (skeleton)"), _not_implemented),
        (AdapterSpec("openclaw-pull", "0", "read_only", 60.0, (), ("items",),
                     False, "pull OpenClaw items for review (skeleton)"), _not_implemented),
        (AdapterSpec("openclaw-ack", "0", "post_commit", 60.0, ("event",), ("acked",),
                     False, "acknowledge pulled OpenClaw items (skeleton)"), _not_implemented),
        (AdapterSpec("openclaw-publish", "0", "post_commit", 60.0, ("event",), ("published",),
                     False, "publish committed facts to OpenClaw (skeleton)"), _not_implemented),
        (AdapterSpec("hermes-side-duties", "0", "post_commit", 60.0, ("event",), ("done",),
                     False, "remaining Hermes cron side duties (skeleton; see docs)"), _not_implemented),
    ]
    for spec, fn in builtins:
        register(spec, fn, replace=True)


_register_builtins()
