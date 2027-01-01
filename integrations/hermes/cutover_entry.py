#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Hermes cron-compatible entry that no longer calls legacy canonical writers.

Run it with the same Hermes cron job/prompt path as the old
``dream_memory_promoter_cron.py``. It keeps the external duties that can be
kept separate (TDAI keepalive, OpenClaw pull/ack/publish) and hands every
canonical lifecycle write to core through the existing core CLI.

No task registration, no daemon, no production defaults. Paths are supplied by
the caller; this file only orchestrates one cron pass.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CORE_DUTY_ARGV = {
    "promote": ("-m", "unified_memory.memory", "promote", "--apply", "--json"),
    "forget": ("-m", "unified_memory.memory", "forget", "--apply", "--json"),
    "repair": ("-m", "unified_memory.promoter", "--repair-existing"),
    **{job: ("-m", "unified_memory.memory", "maintain", job, "--apply", "--json")
       for job in ("archive-handoff", "archive-digest", "queue-digest", "backfill", "drift")},
}
ARCHIVE_HANDOFF_LIMIT = 40
_KEEP = (
    "SystemRoot", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
    "ProgramData", "ProgramFiles", "ProgramFiles(x86)", "CommonProgramFiles", "CommonProgramFiles(x86)",
    "SystemDrive", "ALLUSERSPROFILE", "PSModulePath", "USERDOMAIN_ROAMINGPROFILE",
    "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "USERNAME", "USERDOMAIN", "LANG", "LC_ALL", "TZ", "PYTHONIOENCODING", "PYTHONUTF8",
    "UNIFIED_MEMORY_VAULT", "UNIFIED_MEMORY_JOURNAL_DIR", "UNIFIED_MEMORY_INDEX_DB",
    "UNIFIED_MEMORY_STATE_DIR", "UNIFIED_MEMORY_HOOK_STATE", "UNIFIED_MEMORY_CONFIG",
    "SILICONFLOW_API_KEY",
    "PATH", "SSH_AUTH_SOCK", "HERMES_HOME", "OBSIDIAN_VAULT_PATH",
)


def _env(extra: dict | None) -> dict:
    out = {key: os.environ[key] for key in _KEEP if key in os.environ}
    out.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    out.update(extra or {})
    return out


def _run(argv: list[str], env: dict, timeout: float = 300, *, plain: bool = False) -> dict:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                              env=env, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": type(exc).__name__}
    payload = None
    for line in reversed((proc.stdout or "").splitlines()):
        if line.strip().startswith("{"):
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    payload = value
                break
            except ValueError:
                continue
    if plain:
        return {"ok": proc.returncode == 0, "exit_code": proc.returncode}
    status = (payload or {}).get("status")
    return {"ok": proc.returncode == 0 and payload is not None and payload.get("ok") is True
                  and status in (None, "ok", "nothing_due"),
            "exit_code": proc.returncode, "report": payload}


def _core_job(python: str, core: Path, vault: Path, config: Path | None,
              job: str, *, timeout: float = 300) -> dict:
    argv = [python, "-B", "-s", *CORE_DUTY_ARGV[job], "--vault", str(vault)]
    if job == "archive-handoff":
        argv += ["--limit", str(ARCHIVE_HANDOFF_LIMIT)]
    if config is not None:
        argv += ["--config", str(config)]
    runtime_code = core / "releases" / json.loads((core / "runtime.json").read_text(encoding="utf-8"))["current"] / "code" \
        if (core / "runtime.json").is_file() else core
    env_extra = {"PYTHONPATH": str(runtime_code), "UNIFIED_MEMORY_VAULT": str(vault)}
    if job in ('archive-handoff', 'archive-digest'):
        env_extra['UNIFIED_MEMORY_CUTOVER_CAPTURE'] = '1'
    return _run(argv, _env(env_extra), timeout, plain=job == "repair")


def _external(script: Path | None, args: list[str], python: str, timeout: float) -> dict:
    if script is None or not script.is_file():
        return {"ok": False, "error": "script-unavailable"}
    result = _run([python, "-B", str(script), *args], _env(None), timeout)
    for _ in range(2):
        if result.get("ok"):
            break
        time.sleep(2)
        result = _run([python, "-B", str(script), *args], _env(None), timeout)
    return result


def _summary(result: dict) -> dict:
    """Never deliver child stdout, fact text, filesystem paths or tokens."""
    public = {key: result[key] for key in ("ok", "exit_code", "error", "skipped") if key in result}
    report = result.get("report") or {}
    data = report.get("data") if isinstance(report.get("data"), dict) else report
    if report.get("status") in ("ok", "nothing_due", "partial", "failed", "unavailable", "locked", "untrusted"):
        public["status"] = report["status"]
    for key in ("promoted", "created", "archived", "moved", "lines", "checked", "written", "remote_files", "files", "held_conflict", "archive_failed", "backoff", "capped", "deferred", "chunks"):
        value = data.get(key)
        if type(value) is int:
            public[key] = value
        elif isinstance(value, list) and key in ("archived", "held_conflict", "archive_failed"):
            public[key] = len(value)
    return public


def _safe_to_ack(vault: Path, promotion: dict, pulled: list) -> bool:
    if not _promotion_completed(promotion):
        return False
    data = (promotion.get("report") or {}).get("data", {})
    archived = data.get("archived", [])
    inbox = vault / "50-Agent-Context" / "Agent提交区"
    return isinstance(archived, list) and all(
        isinstance(entry, dict) and isinstance(entry.get("local"), str)
        and entry["local"] in archived and not (inbox / entry["local"]).exists()
        for entry in pulled
    )


def _promotion_completed(promotion: dict) -> bool:
    """Human conflicts are expected; changed/failed sources still stop publishing."""
    if promotion["ok"]:
        return True
    report = promotion.get("report") or {}
    data = report.get("data") or {}
    return (promotion.get("exit_code") == 4 and report.get("status") == "partial"
            and data.get("stamped") is True and bool(data.get("held_conflict"))
            and all(data.get(key) == [] for key in ("archive_failed", "changed", "new_version_held"))
            and all(row.get("action") not in ("partial", "failed") for row in data.get("recovered", [])))


def _schedule_snapshot(vault: Path) -> dict:
    schedule_path = vault / "50-Agent-Context" / "调度状态.json"
    try:
        raw = schedule_path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    schedule = json.loads(raw)
    if not isinstance(schedule, dict):
        raise ValueError("schedule state must be an object")
    for key in ("last_promote", "last_forget", "last_drift"):
        if key in schedule and dt.date.fromisoformat(schedule[key]).isoformat() != schedule[key]:
            raise ValueError("schedule date must be YYYY-MM-DD")
    return schedule


def bound_run(binding: dict, probe: bool) -> dict:
    vault, core, config = (Path(binding[k]) for k in ("vault", "core", "config"))
    bundle = config.parent.parent
    expected_names = {"legacy_promoter", "legacy_cron", "openclaw_pull", "openclaw_publish", "archive_writer"}
    pins = binding["external_sha256"]
    if set(pins) != expected_names or any(
        hashlib.sha256(Path(binding[key]).read_bytes()).hexdigest() != pins[key] for key in expected_names
    ):
        return {"ok": False, "error": "external-script-fingerprint-changed"}
    sys.path.insert(0, str(core))
    sys.path.insert(0, str(bundle / "launcher"))
    from unified_memory.infra.config import load_config_strict
    from unified_memory.infra.vault import ensure_vault, submission_dir
    from lifecycle_runner import InstanceLock, LockTimeout, LOCK_NAME

    selected = load_config_strict(config)
    ensure_vault(vault)
    if (selected.get("catchup.mode") != "check" or not selected.get("vault")
            or Path(selected["vault"]).resolve() != vault.resolve() or not submission_dir(vault).is_dir()):
        return {"ok": False, "error": "vault-or-config-binding-invalid"}
    if probe:
        try:
            _schedule_snapshot(vault)
        except (OSError, ValueError, TypeError):
            return {"ok": False, "error": "schedule-state-untrusted"}
        return {"ok": True, "mode": "read-only-probe", "external_scripts_verified": len(pins)}
    lock = InstanceLock(bundle / "state" / LOCK_NAME, 0)
    try:
        lock.acquire()
    except LockTimeout:
        return {"ok": False, "error": "another-lifecycle-run"}
    try:
        return run_cutover_pass(vault, python=binding["python"], core=core, config=config,
                                external_python=binding["external_python"],
                                openclaw_pull=Path(binding["openclaw_pull"]),
                                openclaw_publish=Path(binding["openclaw_publish"]),
                                tdai_script=Path(__file__).with_name("tdai_bridge.py"),
                                tdai_args=[json.dumps(binding, ensure_ascii=False), binding["tdai_since"]])
    finally:
        lock.release()


def run_cutover_pass(vault: Path, *, python: str, core: Path, config: Path | None = None,
                     tdai_script: Path | None = None, openclaw_pull: Path | None = None,
                     openclaw_publish: Path | None = None,
                     today: dt.date | None = None, external_python: str | None = None,
                     tdai_args: list[str] | None = None) -> dict:
    """One cron pass: external duties retained, canonical writes delegated to core."""
    today = today or dt.date.today()
    # Check before OpenClaw pulls, or any core command can replace this state.
    try:
        schedule = _schedule_snapshot(vault)
    except (OSError, ValueError, TypeError):
        return {"ok": False, "error": "schedule-state-untrusted"}
    ext = external_python or python
    duties = {"openclaw_pull": _external(openclaw_pull, ["--pull"], ext, 180)}
    handoff = _core_job(python, core, vault, config, 'archive-handoff')
    core_results = {'archive-handoff': handoff}
    combined = (handoff.get('report') or {}).get('data', {}).get('reconciled') is True
    for job in ('archive-digest', 'queue-digest'):
        if combined or not handoff.get('ok'):
            core_results[job] = {'ok': bool(handoff.get('ok')), 'skipped': True}
        else:
            core_results[job] = _core_job(python, core, vault, config, job)
    ready = all(result.get('ok') for result in core_results.values())
    core_results['promote'] = _core_job(python, core, vault, config, 'promote') if ready else {
        'ok': False, 'error': 'capture-receipt-pending'}
    for job in ('repair', 'backfill'):
        core_results[job] = _core_job(python, core, vault, config, job)
    # Keep weekly forgetting even when Monday's gateway was offline. The cron
    # used to run at 03:00 Monday, so Monday itself is the anchor here.
    anchor = (today - dt.timedelta(days=today.weekday())).isoformat()
    if (schedule.get("last_forget") or "") < anchor:
        core_results["forget"] = _core_job(python, core, vault, config, "forget")
    if schedule.get("last_drift") != today.isoformat():
        core_results["drift"] = _core_job(python, core, vault, config, "drift")
    pull = duties["openclaw_pull"]
    raw = pull.get("report") or {}
    pulled = raw.get("pulled")
    if pull["ok"] and isinstance(pulled, list):
        if not pulled:
            duties["openclaw_ack"] = {"ok": True, "skipped": True}
        elif _safe_to_ack(vault, core_results["promote"], pulled):
            with tempfile.TemporaryDirectory(prefix="p5-openclaw-") as temp:
                ack = Path(temp) / "pull.json"
                ack.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
                duties["openclaw_ack"] = _external(openclaw_pull, ["--ack", str(ack)], ext, 120)
        else:
            duties["openclaw_ack"] = {"ok": False, "error": "local-sources-not-closed"}
    else:
        duties["openclaw_ack"] = {"ok": False, "error": "pull-untrusted"}
    duties["openclaw_publish"] = _external(openclaw_publish, [], ext, 240) if _promotion_completed(core_results["promote"]) else {
        "ok": False, "error": "promotion-not-complete"}
    duties["tdai"] = _external(tdai_script, tdai_args or [], ext, 300)
    failed = [name for name, item in core_results.items()
              if not (_promotion_completed(item) if name == "promote" else item.get("ok"))]
    failed_duties = [name for name, item in duties.items() if not item.get("ok")]
    return {"ok": not (failed or failed_duties), "date": today.isoformat(), "failed_canonical": failed,
            "failed_duties": failed_duties, "duties": {k: _summary(v) for k, v in duties.items()},
            "canonical": {k: _summary(v) for k, v in core_results.items()}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="P5 Hermes cron entry: core owns canonical writes")
    ap.add_argument("--vault")
    ap.add_argument("--core")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--config", default=None)
    ap.add_argument("--tdai-script", default=None)
    ap.add_argument("--openclaw-pull", default=None)
    ap.add_argument("--openclaw-publish", default=None)
    ap.add_argument("--date", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--binding")
    ap.add_argument("--probe", action="store_true")
    args = ap.parse_args(argv)
    if args.binding:
        try:
            report = bound_run(json.loads(args.binding), args.probe)
        except Exception as exc:
            report = {"ok": False, "error": type(exc).__name__}
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0 if report["ok"] else 1
    if not args.vault or not args.core or args.probe:
        ap.error("explicit --vault and --core or --binding required")
    today = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
    report = run_cutover_pass(
        Path(args.vault), python=args.python, core=Path(args.core),
        config=Path(args.config) if args.config else None,
        tdai_script=Path(args.tdai_script) if args.tdai_script else None,
        openclaw_pull=Path(args.openclaw_pull) if args.openclaw_pull else None,
        openclaw_publish=Path(args.openclaw_publish) if args.openclaw_publish else None,
        today=today,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        print(f"canonical: {report.get('error') or report['failed_canonical'] or 'ok'}")
        for name, item in report.get("canonical", {}).items():
            print(f"  {name}: {'ok' if item.get('ok') else 'failed'}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
