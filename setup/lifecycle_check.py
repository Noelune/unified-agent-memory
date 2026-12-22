# -*- coding: utf-8 -*-
"""P2 preview: an independent, read-only lifecycle check (registers nothing).

Runs ``python -m unified_memory.catchup --check --json`` in a child process
with an explicit interpreter, vault, working directory and timeout, so the
check works when neither Hermes nor dsh is running.  It never promotes,
forgets, writes the vault or registers a task.

Exit codes (``catchup --check`` itself always exits 0):

* 0  nothing is due
* 10 promote and/or forget is due (report only -- nothing was run)
* 2  the check could not be trusted: child failed, timed out, or printed
     something that is not the expected JSON (``validate_report``: booleans
     must be JSON booleans, dates must be ``YYYY-MM-DD``)

``--hermes-state`` (read-only) adds the Hermes promoter's last state update,
because Hermes does not stamp ``调度状态.json``: a "promote due" verdict while
Hermes already ran today is the double-writer risk P2 has to remove.

``--preview-tasks`` prints the Windows task definitions the existing
``register_cron`` functions would install (``.bat`` body and ``schtasks``
arguments), captured without writing or registering anything.

    python setup/lifecycle_check.py --python <python.exe> --vault <vault> \
        --workdir <dir> [--timeout 60] [--hermes-state <state.json>] [--preview-tasks]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "core"
EXIT_NOTHING_DUE = 0
EXIT_DUE = 10
EXIT_UNTRUSTED = 2


def run_check(python: str, vault: Path, workdir: Path, timeout: float, *,
              core: Path = CORE, env: dict | None = None) -> tuple[int, dict]:
    """``env`` replaces the inherited environment when given (the launcher
    passes its whitelist); ``PYTHONPATH``/vault/encoding are always set."""
    env = {
        **(os.environ if env is None else env),
        "PYTHONPATH": str(core),
        "UNIFIED_MEMORY_VAULT": str(vault),
        "PYTHONIOENCODING": "utf-8",
    }
    argv = [python, "-m", "unified_memory.catchup", "--check", "--json", "--vault", str(vault)]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                              cwd=str(workdir), env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        return EXIT_UNTRUSTED, {"error": f"catchup --check timed out after {timeout}s"}
    except OSError as exc:
        return EXIT_UNTRUSTED, {"error": f"could not start the interpreter: {type(exc).__name__}"}
    if proc.returncode != 0:
        return EXIT_UNTRUSTED, {"error": f"catchup --check exited {proc.returncode}"}
    try:
        report = json.loads(proc.stdout)
    except ValueError:
        return EXIT_UNTRUSTED, {"error": "catchup --check did not print JSON"}
    problems = validate_report(report)
    if problems:
        return EXIT_UNTRUSTED, {"error": "catchup --check JSON does not match the schema: "
                                         + "; ".join(problems)}
    due = report["promote"] or report["forget"]
    return (EXIT_DUE if due else EXIT_NOTHING_DUE), report


def is_iso_date(value) -> bool:
    if not isinstance(value, str) or len(value) != 10:
        return False
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def validate_report(report) -> list[str]:
    """Problems with a ``catchup --check --json`` report.  ``promote``/``forget``
    must be real JSON booleans: ``"false"``, ``0`` or ``null`` are not answers."""
    if not isinstance(report, dict):
        return ["report is not a JSON object"]
    problems = []
    for key in ("promote", "forget"):
        if key not in report:
            problems.append(f"{key} is missing")
        elif not isinstance(report[key], bool):
            problems.append(f"{key} must be true or false, got {type(report[key]).__name__}")
    if not is_iso_date(report.get("anchor")):
        problems.append("anchor must be a YYYY-MM-DD date")
    for key in ("last_promote", "last_forget"):
        if key not in report:
            problems.append(f"{key} is missing")
        elif report[key] is not None and not is_iso_date(report[key]):
            problems.append(f"{key} must be a YYYY-MM-DD date or null")
    return problems


def hermes_last_run(state_path: Path) -> str | None:
    """``updated_at`` of the Hermes promoter state (read-only), if readable."""
    try:
        data = json.loads(Path(state_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("updated_at") if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


def preview_tasks(vault: Path) -> list[dict]:
    """The task definitions ``register_cron`` would install -- captured, not installed."""
    sys.path.insert(0, str(CORE))
    from unified_memory import forgetter
    from unified_memory.app.govern import cli as govern_cli
    from unified_memory.infra import schedule

    captured: list = []
    original = schedule.register_job
    schedule.register_job = lambda spec, _vault: captured.append(spec)
    try:
        govern_cli.register_cron(vault)
        forgetter.register_cron(vault)
    finally:
        schedule.register_job = original
    core = schedule.core_source_dir()
    return [
        {
            "job": spec.job,
            "windows_task": spec.windows_task,
            "bat_path": str(spec.script_dir / spec.script_name),
            "bat_text": schedule._windows_script_text(spec, vault, core).lstrip("\ufeff"),
            "schtasks_argv": ["schtasks", "/Create", "/TN", spec.windows_task,
                              "/TR", f'"{spec.script_dir / spec.script_name}"',
                              *spec.windows_when, "/F"],
            "cron_line": spec.cron_expr,
        }
        for spec in captured
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="read-only lifecycle check (P2 preview)")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--vault", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--hermes-state", default=None)
    ap.add_argument("--preview-tasks", action="store_true")
    args = ap.parse_args(argv)
    vault = Path(args.vault)
    code, report = run_check(args.python, vault, Path(args.workdir), args.timeout)
    out: dict = {"exit_code": code, "check": report}
    if args.hermes_state:
        last = hermes_last_run(Path(args.hermes_state))
        out["hermes_last_state_update"] = last
        today = dt.date.today().isoformat()
        out["double_writer_risk"] = report.get("promote") is True and bool(last and last.startswith(today))
    if args.preview_tasks:
        out["task_preview"] = preview_tasks(vault)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
