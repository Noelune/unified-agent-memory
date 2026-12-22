# -*- coding: utf-8 -*-
"""contract — one status vocabulary and one exit-code table for the core verbs.

Every P3 verb (validate / promote / forget / queue / retry / maintain /
adapters) returns ``(status, data)`` from its body and lets ``run_verb`` turn
that into output and an exit code:

    status        exit  meaning
    ok             0    did what was asked
    nothing_due    0    nothing to do (no candidates, nothing due)
    failed         1    the operation raised; nothing is claimed as done
    (usage)        2    argparse rejected the command line
    untrusted      3    config / vault / queue state cannot be trusted
    partial        4    some work done, some held or failed (see data)
    locked         5    the vault or state lock could not be acquired
    unavailable    6    an optional capability is absent (LLM key, adapter)

``--json`` prints exactly one envelope on stdout:
``{"ok", "command", "status", "exit_code", "data", "errors"}``. The human
form prints the same facts as ``key: value`` lines. Neither form carries fact
text, credentials or absolute paths: error messages pass through ``scrub``.
"""
from __future__ import annotations

import io
import json
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path

from ...domain.markdown import redact
from ...infra.config import ConfigError
from ...infra.taskqueue import QueueCorrupt
from ...infra.vault import VaultMissing

STATUS_EXIT = {
    "ok": 0,
    "nothing_due": 0,
    "failed": 1,
    "untrusted": 3,
    "partial": 4,
    "locked": 5,
    "unavailable": 6,
}
EXIT_USAGE = 2

_ABS_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\|(?<![\w.])/(?:[^\s/]+/)+)[^\s'\"<>|]*")


def scrub(text: str, vault: Path | None = None) -> str:
    """Redact credentials, then replace absolute paths with placeholders."""
    out = redact(str(text))
    if vault is not None:
        for form in {str(vault), str(Path(vault).resolve()), Path(vault).as_posix()}:
            if form and form not in (".", "/"):
                out = out.replace(form, "<vault>")
    home = str(Path.home())
    if home and home not in (".", "/"):
        out = out.replace(home, "~")
    return _ABS_PATH.sub("<path>", out)


def error_info(exc: BaseException, vault: Path | None = None) -> dict:
    info = {"type": type(exc).__name__, "message": scrub(str(exc), vault)}
    code = getattr(exc, "code", None)
    if isinstance(code, str):
        info["code"] = code
    return info


def classify_exception(exc: BaseException) -> str:
    if isinstance(exc, (ConfigError, VaultMissing, QueueCorrupt)):
        return "untrusted"
    if isinstance(exc, TimeoutError):
        return "locked"
    return "failed"


def _render_human(command: str, status: str, data: dict, errors: list[dict]) -> None:
    print(f"memory {command}: {status}")
    for key, value in data.items():
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False, sort_keys=True)
        print(f"  {key}: {value}")
    for err in errors:
        print(f"  error: {err.get('code') or err['type']}: {err['message']}", file=sys.stderr)


def emit(command: str, status: str, data: dict, errors: list[dict], as_json: bool) -> int:
    code = STATUS_EXIT[status]
    if as_json:
        print(json.dumps({
            "ok": code == 0, "command": command, "status": status,
            "exit_code": code, "data": data, "errors": errors,
        }, ensure_ascii=False, sort_keys=True))
    else:
        _render_human(command, status, data, errors)
    return code


def _safe_vault(vault_hint) -> Path | None:
    try:
        return vault_hint() if callable(vault_hint) else vault_hint
    except Exception:  # noqa: BLE001 — the hint only improves scrubbing
        return None


def run_verb(command: str, body, *, as_json: bool, vault_hint=None) -> int:
    """Run ``body() -> (status, data)``; map exceptions; print; return the exit code.

    Anything the body's callees print on stdout is captured and dropped, so
    ``--json`` output is exactly one envelope; stderr warnings pass through.
    """
    sink = io.StringIO()
    try:
        with redirect_stdout(sink):
            status, data = body()
        errors = list(data.pop("_errors", []))
    except Exception as exc:  # noqa: BLE001 — every failure becomes a status
        status, data, errors = classify_exception(exc), {}, [error_info(exc, _safe_vault(vault_hint))]
    if status not in STATUS_EXIT:
        raise ValueError(f"unknown status {status!r}")
    return emit(command, status, data, errors, as_json)
