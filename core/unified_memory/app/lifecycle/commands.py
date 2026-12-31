# -*- coding: utf-8 -*-
"""commands — bodies of the P3 core verbs; each returns an exit code.

Writes happen only with an explicit ``--apply`` (``retry`` needs a key or
``--all-due --yes``); every write path below goes through the existing core
executor (vault lock → journal recover → intent → atomic writes → commit).
Exit codes and statuses: see ``contract.py``.
"""
from __future__ import annotations

import sys
from argparse import Namespace
from collections import Counter
from pathlib import Path

from ...domain.policy import SUBMISSION_DIR
from ...infra import journal as journal_mod
from ...infra.config import (  # noqa: F401  (ConfigError re-exported for surface)
    ConfigError,
    clear_config_override,
    resolve_vault,
    use_config,
)
from ...infra.store import index_state
from ...infra.vault import VaultMissing, canonical_dir, ensure_vault
from ..govern.forget import forget_outcome
from ..govern.promote import auto_promote_outcome
from ..govern.review import review
from ..maintain import dispatch
from . import adapters as adapters_mod
from . import archive_handoff
from .contract import EXIT_USAGE, emit, error_info, run_verb
from .maintenance import JOBS, submission_route
from .tasks import OWNER_JOBS, RetryRoute, queue_view, retry
from .validate import validate


def select_config(path: str | None) -> None:
    """Apply this invocation's ``--config`` (strict; raises ConfigError).

    No ``--config`` clears any earlier selection, so one in-process ``main()``
    call can never inherit another call's config.
    """
    if path:
        use_config(path)
    else:
        clear_config_override()


def report_config_error(command: str, exc: Exception, as_json: bool) -> int:
    return emit(command, "untrusted", {}, [error_info(exc)], as_json)


def _vault(args: Namespace) -> Path:
    return Path(args.vault) if getattr(args, "vault", None) else resolve_vault()


def _ready_vault(args: Namespace) -> Path:
    vault = _vault(args)
    ensure_vault(vault)
    if not (canonical_dir(vault) / SUBMISSION_DIR).is_dir():
        raise VaultMissing(f"inbox missing — {SUBMISSION_DIR} not found; run memory init")
    return vault


def promote_preview(vault: Path) -> tuple[str, dict]:
    """``promote --dry-run``: counts and names only; writes nothing anywhere."""
    result = review(vault, verbose=False, dry_run=True)
    pending = result["pending"]
    targets = Counter(Path(p["target"]).as_posix() for p in pending)
    data = {
        "dry_run": True,
        "sources": sorted(result["source_files"]),
        "candidates": len(pending),
        "new": len(pending) - result["supersessions"],
        "supersessions": result["supersessions"],
        "duplicates": result["duplicates"],
        "conflicts": result["conflicts"],
        "cross_conflicts": result["cross_conflicts"],
        "unclassified": sum(1 for p in pending if p["doc"] == "other"),
        "adjudicated": result["adjudicated"],
        "conflicted_sources": sorted(result["conflicted_sources"]),
        "targets": dict(sorted(targets.items())),
        "index": index_state(vault),
        "journal_pending_intent": journal_mod.pending_intent(vault) is not None,
    }
    return ("ok" if result["source_files"] else "nothing_due"), data


def promote_apply(vault: Path) -> tuple[str, dict]:
    return promote_summary(auto_promote_outcome(vault))


def promote_summary(outcome: dict) -> tuple[str, dict]:
    recovered = [{"name": r.get("name"), "action": r.get("action")} for r in outcome["recovered"]]
    data = {
        "dry_run": False,
        "promoted": len(outcome["promoted"]),
        "duplicates": outcome["duplicates"],
        "conflicts": outcome["conflicts"],
        "supersessions": outcome["supersessions"],
        "sources": outcome["sources"],
        "archived": outcome["archived"],
        "held_conflict": outcome["held_conflict"],
        "changed": outcome["changed"],
        "new_version_held": outcome["new_version_held"],
        "archive_failed": outcome["archive_failed"],
        "recovered": recovered,
        "journal_recovered": outcome["journal_recovered"],
        "stamped": outcome["ran"],
    }
    if outcome.get('held_evidence'):
        data['held_evidence'] = outcome['held_evidence']
        data['quarantined'] = outcome['quarantined']
    held = (outcome["held_conflict"] or outcome.get('held_evidence') or outcome["changed"] or outcome["new_version_held"]
            or outcome["archive_failed"] or outcome["rejected"]
            or any(r["action"] in ("partial", "failed") for r in recovered))
    if held:
        return "partial", data
    if not outcome["sources"] and not recovered:
        return "nothing_due", data
    return "ok", data


def _with_adapters(vault: Path, status: str, data: dict, names: list[str], event: dict) -> tuple[str, dict]:
    if not names or status not in ("ok", "partial", "nothing_due"):
        return status, data
    results = adapters_mod.run_post_commit(vault, names, event)
    data["adapters"] = [{k: v for k, v in r.items() if k != "output"} for r in results]
    if any(r["status"] != "ok" for r in results):
        status = "partial"
    return status, data


def cmd_validate(args: Namespace) -> int:
    return run_verb("validate", lambda: validate(show_paths=args.show_paths, strict=args.strict),
                    as_json=args.json)


def cmd_promote(args: Namespace) -> int:
    def body():
        vault = _ready_vault(args)
        if not args.apply:
            return promote_preview(vault)
        status, data = promote_apply(vault)
        event = {"event": "promote", "promoted": data["promoted"], "sources": data["archived"]}
        return _with_adapters(vault, status, data, args.sync or [], event)
    return run_verb("promote", body, as_json=args.json, vault_hint=lambda: _vault(args))


def cmd_forget(args: Namespace) -> int:
    def body():
        vault = _ready_vault(args)
        data = forget_outcome(vault, apply=args.apply)
        if args.apply:
            status = "ok" if data["moved"] else "nothing_due"
            event = {"event": "forget", "moved": data["moved"], "notes": sorted(data["by_doc"])}
            return _with_adapters(vault, status, data, args.sync or [], event)
        return ("ok" if data["candidates"] else "nothing_due"), data
    return run_verb("forget", body, as_json=args.json, vault_hint=lambda: _vault(args))


def cmd_queue(args: Namespace) -> int:
    return run_verb("queue", lambda: queue_view(_ready_vault(args)), as_json=args.json,
                    vault_hint=lambda: _vault(args))


def retry_registry(vault: Path) -> dict[str, RetryRoute]:
    routes = {"wake:" + job: RetryRoute(producer, job, "wake:" + job, "wake", evidence)
              for job, (producer, evidence) in OWNER_JOBS.items()}
    routes[archive_handoff.KIND] = archive_handoff.retry_route(vault)
    routes['submit:receipt'] = submission_route(vault)
    routes.update(dispatch.retry_routes(vault))
    routes.update(adapters_mod.retry_routes(vault))
    return routes


def run_retries(vault: Path, *, key: str | None = None, now: float | None = None,
                frozen: set[str] | None = None) -> tuple[str, dict]:
    """Use the same stage registry and admission policy for CLI and scheduled work."""
    blocked = set(frozen or ())
    if "queue" in blocked:
        return "frozen", {}
    registry = retry_registry(vault)
    safe = {kind for kind, route in registry.items() if route.boundary in ('read_only', 'recheck', 'candidate') and route.probe}
    for kind, route in registry.items():
        if route.boundary == 'post_commit' and 'sync' in blocked:
            blocked.add(kind)
        if route.boundary == 'wake' and route.owner in blocked:
            blocked.add(kind)
    if "inbox" in blocked:
        blocked.add(archive_handoff.KIND)
    if "index" in blocked:
        blocked.add("embeddings")
    return retry(vault, key=key, all_due=not key, handlers={}, now=now, registry=registry,
                 safe_kinds=safe, blocked=blocked)


def cmd_retry(args: Namespace) -> int:
    if not args.key and not (args.all_due and args.yes):
        print("memory retry: give a queue key, or --all-due --yes to retry every due item",
              file=sys.stderr)
        return EXIT_USAGE

    def body():
        vault = _ready_vault(args)
        status, data = run_retries(vault, key=args.key)
        return ("locked" if status == "deferred" else status), data
    return run_verb("retry", body, as_json=args.json, vault_hint=lambda: _vault(args))


def cmd_maintain(args: Namespace) -> int:
    def body():
        vault = _ready_vault(args)
        job = JOBS[args.job]
        if args.job == "backfill":
            return job(vault, args.apply)
        return job(vault, args.apply, args.limit) if args.limit else job(vault, args.apply)
    return run_verb(f"maintain {args.job}", body, as_json=args.json, vault_hint=lambda: _vault(args))


def cmd_adapters(args: Namespace) -> int:
    def body():
        if args.action == "list":
            return "ok", {"schema_version": adapters_mod.SCHEMA_VERSION, "adapters": adapters_mod.describe()}
        vault = _ready_vault(args)
        spec = adapters_mod.get_spec(args.name)
        if spec is not None and spec.implemented and spec.mode != "read_only":
            return "failed", {"adapter": args.name, "_errors": [{
                "type": "UsageError", "code": "not-read-only",
                "message": "post_commit adapters run only via --apply --sync"}]}
        result = adapters_mod.invoke(vault, args.name, {}, queue_failures=False)
        output = result.pop("output", None) or {}
        if "candidates" in output:
            output = {**output, "candidates": [{k: v for k, v in c.items() if k != "fact"}
                                               for c in output["candidates"]]}
        status = {"ok": "ok", "unavailable": "unavailable"}.get(result["status"], "failed")
        return status, {**result, "output": output}
    return run_verb("adapters", body, as_json=args.json, vault_hint=lambda: _vault(args))
