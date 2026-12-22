# -*- coding: utf-8 -*-
"""Isolated runner for the side duties historically bundled into Hermes cron.

The Hermes cron wrapper did more than promote: TDAI gateway keepalive, OpenClaw
pull/ack/publish, canonical ``--repair-existing`` and Monday forgetting.  This
module keeps each duty independently observable and runnable in an isolated
vault.  Core repair/forget run through the existing core entry points; external
services require an injected transport and otherwise report ``unavailable``
instead of pretending to be taken over.

No production path, credential or task registration is embedded here: every
path is supplied by the caller.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

CORE_DUTIES = ("repair-existing", "forget")
EXTERNAL_DUTIES = ("tdai-sync", "openclaw-pull", "openclaw-ack", "openclaw-publish")
_ENV_KEEP = (
    "SystemRoot", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
    "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "USERNAME", "USERDOMAIN", "LANG", "LC_ALL", "TZ", "PYTHONIOENCODING", "PYTHONUTF8",
    "UNIFIED_MEMORY_JOURNAL_DIR", "UNIFIED_MEMORY_INDEX_DB", "UNIFIED_MEMORY_STATE_DIR",
    "UNIFIED_MEMORY_HOOK_STATE", "UNIFIED_MEMORY_CONFIG", "UNIFIED_MEMORY_VAULT",
)


def _child_env(core: Path, vault: Path, env: dict | None) -> dict:
    source = os.environ if env is None else env
    out = {key: source[key] for key in _ENV_KEEP if key in source}
    out.update({
        "PYTHONPATH": str(core),
        "UNIFIED_MEMORY_VAULT": str(vault),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    return out


def _run_core_duty(duty: str, *, python: str, core: Path, vault: Path,
                   config: Path | None = None, timeout: float = 120,
                   env: dict | None = None) -> dict:
    if duty == "repair-existing":
        argv = [python, "-m", "unified_memory.promoter", "--repair-existing", "--vault", str(vault)]
    elif duty == "forget":
        argv = [python, "-m", "unified_memory.forgetter", "--apply", "--vault", str(vault)]
    else:
        return {"duty": duty, "status": "unavailable", "reason": "unknown core duty"}
    if config is not None:
        argv += ["--config", str(config)]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                              env=_child_env(core, vault, env), cwd=str(vault.parent), timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"duty": duty, "status": "failed", "reason": type(exc).__name__}
    return {"duty": duty, "status": "ok" if proc.returncode == 0 else "failed",
            "exit_code": proc.returncode}


def _external(duty: str, transport=None, payload=None) -> dict:
    if transport is None:
        return {"duty": duty, "status": "unavailable",
                "reason": "external service contract/transport is not implemented or configured"}
    try:
        result = transport(*(() if payload is None else (payload,)))
    except Exception as exc:  # noqa: BLE001 — one external failure stays isolated
        return {"duty": duty, "status": "failed", "reason": type(exc).__name__}
    return {"duty": duty, "status": "ok", "result": result}


def run_side_duties(vault: Path, *, python: str, core: Path, config: Path | None = None,
                    today: dt.date | None = None, timeout: float = 120,
                    env: dict | None = None, tdai_transport=None, openclaw_pull=None,
                    openclaw_ack=None, openclaw_publish=None) -> dict:
    """Run each side duty independently; never let one failure hide another."""
    vault = Path(vault)
    core = Path(core)
    today = today or dt.date.today()
    duties: dict[str, dict] = {}
    duties["tdai-sync"] = _external("tdai-sync", tdai_transport, {})
    pull = _external("openclaw-pull", openclaw_pull)
    duties["openclaw-pull"] = pull
    if pull["status"] == "ok":
        items = (pull.get("result") or {}).get("items") if isinstance(pull.get("result"), dict) else None
        duties["openclaw-ack"] = _external("openclaw-ack", openclaw_ack, items)
    elif openclaw_ack is None:
        duties["openclaw-ack"] = _external("openclaw-ack", None)
    else:
        duties["openclaw-ack"] = {"duty": "openclaw-ack", "status": "skipped",
                                  "reason": "pull unavailable or failed"}
    duties["openclaw-publish"] = _external("openclaw-publish", openclaw_publish)
    duties["repair-existing"] = _run_core_duty(
        "repair-existing", python=python, core=core, vault=vault, config=config,
        timeout=timeout, env=env,
    )
    if today.weekday() == 0:
        duties["forget"] = _run_core_duty(
            "forget", python=python, core=core, vault=vault, config=config,
            timeout=timeout, env=env,
        )
    else:
        duties["forget"] = {"duty": "forget", "status": "skipped", "reason": "not Monday"}
    statuses = {item["status"] for item in duties.values()}
    return {
        "ok": "failed" not in statuses,
        "date": today.isoformat(),
        "duties": duties,
        "unavailable": sorted(name for name, item in duties.items() if item["status"] == "unavailable"),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="isolated Hermes side-duty runner (no production defaults)")
    ap.add_argument("--vault", required=True)
    ap.add_argument("--core", required=True)
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--config", default=None)
    ap.add_argument("--date", default=None, help="YYYY-MM-DD (tests/planning)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        today = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
    except ValueError:
        print("side_duties: --date must be YYYY-MM-DD", file=sys.stderr)
        return 2
    report = run_side_duties(
        Path(args.vault), python=args.python, core=Path(args.core),
        config=Path(args.config) if args.config else None, today=today,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        for name, item in sorted(report["duties"].items()):
            detail = f" ({item.get('reason')})" if item.get("reason") else ""
            print(f"{name}: {item['status']}{detail}")
    if not report["ok"]:
        return 1
    return 6 if report["unavailable"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
