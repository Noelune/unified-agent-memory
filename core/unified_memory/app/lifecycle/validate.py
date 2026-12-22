# -*- coding: utf-8 -*-
"""validate — ``memory validate``: is this config + vault + state trustworthy?

Strictly read-only: no index refresh (``status`` does one), no lock, no
journal recovery — it reports what a writer WOULD find. Errors make the
result ``untrusted`` (exit 3); warnings are listed and only fail the run
under ``--strict`` (``partial``, exit 4).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ...domain.policy import CANONICAL_DOCS, SUBMISSION_DIR
from ...infra import journal as journal_mod
from ...infra import taskqueue
from ...infra.config import ConfigError, config_source, read_active_config, resolve_vault
from ...infra.schedule import schedule_state_path
from ...infra.store import index_state
from ...infra.vault import canonical_dir, read_maybe, situation_dir
from ..govern import source_tx
from ..govern.queue import read_conflicts

SECRET_KEY_RE = re.compile(r"(api[_-]?key|token|secret|password|passwd|credential|private[_-]?key)", re.I)


def _problem(problems: list[dict], severity: str, code: str, detail: str = "") -> None:
    problems.append({"severity": severity, "code": code, "detail": detail})


def _check_config(problems: list[dict], show_paths: bool) -> dict:
    path, source = config_source()
    info = {"source": source, "file": str(path) if show_paths else path.name,
            "exists": path.is_file(), "keys": []}
    try:
        cfg = read_active_config()
    except ConfigError as exc:
        _problem(problems, "error", exc.code, f"{source} config: {path.name}")
        return info
    info["keys"] = sorted(cfg)
    secret_keys = sorted(k for k in cfg if SECRET_KEY_RE.search(k))
    if secret_keys:
        _problem(problems, "warn", "secret-in-config",
                 "credential-like keys present (values not shown): " + ", ".join(secret_keys))
    return info


def _check_vault(problems: list[dict], vault: Path, show_paths: bool) -> dict:
    ctx = canonical_dir(vault)
    info = {"path": str(vault) if show_paths else vault.name, "exists": vault.is_dir(),
            "context_dir": ctx.is_dir(), "inbox": (ctx / SUBMISSION_DIR).is_dir(),
            "canonical_notes": sum(1 for name in CANONICAL_DOCS.values() if (ctx / name).is_file())}
    if not info["exists"]:
        _problem(problems, "error", "vault-missing", "the configured vault directory does not exist")
    elif not info["context_dir"]:
        _problem(problems, "error", "vault-not-initialized", "50-Agent-Context is missing")
    elif not info["inbox"]:
        _problem(problems, "error", "inbox-missing", f"{SUBMISSION_DIR} is missing")
    return info


def _check_state(problems: list[dict], vault: Path) -> dict:
    info: dict = {}
    raw = read_maybe(schedule_state_path(vault))
    try:
        state = json.loads(raw) if raw.strip() else {}
        info["schedule"] = {k: v for k, v in state.items() if k.startswith("last_")} if isinstance(state, dict) else {}
        if not isinstance(state, dict):
            raise ValueError("not an object")
    except ValueError:
        info["schedule"] = None
        _problem(problems, "warn", "schedule-state-corrupt", "调度状态.json is not a JSON object")
    pending = journal_mod.pending_intent(vault)
    info["journal_pending_intent"] = pending is not None
    if pending is not None:
        _problem(problems, "warn", "journal-pending-intent",
                 "an uncommitted write will be rolled back by the next writer")
    records = situation_dir(vault) / source_tx.STATE_DIRNAME / "records"
    info["pending_claims"] = len(list(records.glob("*.json"))) if records.is_dir() else 0
    if info["pending_claims"]:
        _problem(problems, "warn", "pending-claims", "interrupted promotions will be recovered by the next apply")
    try:
        items = taskqueue.load(vault)["items"].values()
        info["retry_queue"] = len([i for i in items if i.get("status") != "done"])
    except taskqueue.QueueCorrupt as exc:
        info["retry_queue"] = None
        _problem(problems, "error", "queue-corrupt", str(exc))
    info["index"] = index_state(vault)
    info["conflicts_waiting"] = len(read_conflicts(vault))
    return info


def validate(show_paths: bool = False, strict: bool = False) -> tuple[str, dict]:
    problems: list[dict] = []
    data: dict = {"config": _check_config(problems, show_paths)}
    if any(p["severity"] == "error" for p in problems):
        data["problems"] = problems
        return "untrusted", data
    vault = resolve_vault()
    data["vault"] = _check_vault(problems, vault, show_paths)
    if data["vault"]["context_dir"]:
        data["state"] = _check_state(problems, vault)
    data["problems"] = problems
    if any(p["severity"] == "error" for p in problems):
        return "untrusted", data
    if strict and problems:
        return "partial", data
    return "ok", data
