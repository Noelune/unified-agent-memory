# -*- coding: utf-8 -*-
"""catchup — missed-run recovery for the two lifecycle schedules.

The OS schedules registered by `setup.py cron` are:

  * daily promotion  — 03:00 every day  (`promoter --auto`)
  * weekly forgetting — 04:00 every Monday  (`forgetter --apply`)

A machine that is off, asleep or simply has no agent running at those moments
misses the fire. This module makes "run it when the agent next comes online"
concrete: every successful lifecycle run (from any entry point) stamps its
date into `50-Agent-Context/调度状态.json`; a later `catchup` invocation
compares the stamps against the schedule anchors and re-runs exactly what the
missed cron would have run. Because the state file lives inside the vault, a
synced fleet shares it — one machine's successful run suppresses the others.

The dsh plugin calls this at startup and hourly; the CLI works anywhere:

    python -m unified_memory.catchup --check    # what is overdue? (read-only)
    python -m unified_memory.catchup            # run the overdue jobs
    python -m unified_memory.catchup --json     # machine-readable report

With no state at all (fresh vault) both jobs count as due, which bootstraps
the lifecycle on first launch. Both entry points are idempotent: nothing due
means nothing runs and nothing is written.
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import os
import sys
from contextlib import nullcontext, redirect_stdout
from pathlib import Path

from . import forgetter, promoter
from .app.ingest import digest as digest_mod
from .app.lifecycle.commands import promote_summary
from .app.maintain.backfill import ensure_backfilled
from .app.maintain.drift_verify import verify_drift
from .infra.config import ConfigError, read_active_config, resolve_vault, use_config
from .infra.schedule import mark_schedule_run, read_schedule_state
from .infra.vault import ensure_vault

DRIFT_DAILY_LIMIT = 10  # provenance facts re-checked per day (LLM cost ceiling)
CATCHUP_MODE_ENV = "UNIFIED_MEMORY_CATCHUP_MODE"
CATCHUP_MODE_KEY = "catchup.mode"
CATCHUP_MODES = ("write", "check")


def catchup_mode(config: dict[str, str] | None = None) -> str:
    """Either valid source can impose check mode; neither can override it.

    ``check`` is a production cutover guard: even a caller that invokes the
    legacy write-mode command gets a read-only due report and cannot stamp or
    promote. Unknown values fail closed at the CLI boundary.
    """
    snapshot = read_active_config() if config is None else config
    configured = snapshot.get(CATCHUP_MODE_KEY, "write").strip()
    env = os.environ.get(CATCHUP_MODE_ENV, configured).strip()
    if configured not in CATCHUP_MODES or env not in CATCHUP_MODES:
        return "invalid"
    return "check" if "check" in (configured, env) else "write"
PROMOTE_HOUR = 3   # daily promotion fires at 03:00 local
FORGET_HOUR = 4    # weekly forgetting fires Monday 04:00 local
FORGET_WEEKDAY = 0  # Monday


def weekly_anchor(now: dt.datetime | None = None) -> dt.date:
    """The Monday whose 04:00 forget run is the one currently owed.

    On a Monday before 04:00 this week's run is not due yet, so the anchor is
    still the previous Monday.
    """
    now = now or dt.datetime.now()
    anchor = (now - dt.timedelta(days=now.weekday())).date()
    if now.weekday() == FORGET_WEEKDAY and now.hour < FORGET_HOUR:
        anchor -= dt.timedelta(days=7)
    return anchor


def _parse_day(value: str | None) -> dt.date | None:
    if not value:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def due(vault: Path, now: dt.datetime | None = None) -> dict:
    """Which lifecycle jobs are overdue right now.

    Promotion is due unless it already ran today (the daily job has no
    "time of day" requirement for the catch-up: after 03:00 any moment is a
    valid substitute). Forgetting is due unless it ran on/after the current
    weekly anchor.
    """
    now = now or dt.datetime.now()
    state = read_schedule_state(vault)
    last_promote = _parse_day(state.get("last_promote"))
    last_forget = _parse_day(state.get("last_forget"))
    anchor = weekly_anchor(now)
    return {
        "promote": last_promote != now.date(),
        "forget": last_forget is None or last_forget < anchor,
        "anchor": anchor.isoformat(),
        "last_promote": last_promote.isoformat() if last_promote else None,
        "last_forget": last_forget.isoformat() if last_forget else None,
    }


def _run_promote_job(vault: Path, now: dt.datetime | None) -> dict:
    outcome = promoter.auto_promote_outcome(vault)
    status, data = promote_summary(outcome)
    if outcome["ran"] and now is not None:
        mark_schedule_run(vault, "promote", day=now.date().isoformat())
    return {
        "status": "partial" if status == "partial" else "ran",
        "rejected": outcome["rejected"],
        **data,
    }


def run(vault: Path, now: dt.datetime | None = None, config: dict[str, str] | None = None) -> dict:
    """Run the overdue jobs, each isolated so one failure costs only itself.

    The jobs are exactly what the missed cron would have executed:
    `promoter --auto` then `forgetter --apply` (both stamp the schedule state
    themselves on success). The report keeps the failure detail verbatim so a
    caller (the dsh plugin, a bare cron, an agent) can surface it.

    Batch D7 (default-enabled participation layer) adds two always-on steps,
    each isolated the same way: the one-time Claim Ledger backfill and the
    hook-queue drain (session transcripts → digest → inbox), so the
    participation layer works without any manual opt-in.
    """
    ensure_vault(vault)
    config_snapshot = read_active_config() if config is None else config
    report = due(vault, now=now)
    report["jobs"] = {}
    for job in ("promote", "forget"):
        if not report[job]:
            report["jobs"][job] = {"status": "skipped", "detail": "not due"}
            continue
        try:
            if job == "promote":
                report["jobs"][job] = _run_promote_job(vault, now)
            else:
                forgetter.demote(vault, dry_run=False)
                mark_schedule_run(vault, job, day=(now or dt.datetime.now()).strftime("%Y-%m-%d"))
                report["jobs"][job] = {"status": "ran"}
        except Exception as exc:  # noqa: BLE001 — the other job must still run
            report["jobs"][job] = {"status": "failed", "detail": str(exc)}
    # One-time block-id backfill (marker-guarded; a no-op after the first run).
    try:
        backfill_report = ensure_backfilled(vault)
        report["backfill"] = (
            {"status": "ran", "lines": backfill_report["lines"]} if backfill_report is not None
            else {"status": "skipped", "detail": "already done"}
        )
    except Exception as exc:  # noqa: BLE001 — must never fail the catchup
        report["backfill"] = {"status": "failed", "detail": str(exc)}
    # Hook-queue drain: session transcripts → transcript adapter → digest.
    try:
        if digest_mod.digest_enabled_from_config(config_snapshot):
            report["queue"] = digest_mod.digest(vault, source="queue")
        else:
            report["queue"] = {"status": "skipped", "detail": "digest disabled in config"}
    except Exception as exc:  # noqa: BLE001 — must never fail the catchup
        report["queue"] = {"status": "failed", "detail": str(exc)}
    # Daily drift verification (3B): stamp-gated, LLM cost bounded — see
    # _run_drift_job for the retry-on-transport-failure semantics.
    try:
        _run_drift_job(vault, report, now)
    except Exception as exc:  # noqa: BLE001 — must never fail the catchup
        report["drift"] = {"status": "failed", "detail": str(exc)}
    return report


def _run_drift_job(vault: Path, report: dict, now) -> None:
    """Verify provenance facts against their sources once a day (3B), bounded
    at DRIFT_DAILY_LIMIT facts/day — the LLM cost ceiling. An LLM-transport
    failure does NOT consume the day (the next catchup retries), while a
    genuine run does."""
    today = (now or dt.datetime.now()).strftime("%Y-%m-%d")
    if read_schedule_state(vault).get("last_drift") == today:
        report["drift"] = {"status": "skipped", "detail": "already run today"}
        return
    drift_report = verify_drift(vault, apply=True, limit=DRIFT_DAILY_LIMIT)
    report["drift"] = {"status": "ran", **{
        key: drift_report[key]
        for key in ("checked", "prefiltered", "llmChecked", "llmErrors",
                    "unsupported", "enqueued")
    }}
    if drift_report["llmErrors"] == 0 or drift_report["llmChecked"] == 0:
        mark_schedule_run(vault, "drift", day=today)
    else:
        report["drift"]["status"] = "partial"
        report["drift"]["detail"] = (
            f"{drift_report['llmErrors']}/{drift_report['llmChecked']} LLM calls "
            "unreachable — will retry next catchup")


def _print_report(report: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False))
        return
    for job in ("promote", "forget"):
        outcome = report["jobs"][job] if "jobs" in report else {"status": "due" if report[job] else "not due"}
        detail = f" — {outcome['detail']}" if outcome.get("detail") else ""
        if "promoted" in outcome:
            detail = (f" — {outcome['promoted']} promoted, {outcome['duplicates']} duplicates, "
                      f"{outcome['conflicts']} conflicts")
            if outcome["rejected"]:
                detail += "; all sources rejected"
            for key in ("changed", "held_conflict", "new_version_held", "archive_failed"):
                if outcome[key]:
                    detail += f"; {key}: {', '.join(outcome[key])}"
            if not outcome["stamped"]:
                detail += "; will retry"
        print(f"{job}: {outcome['status']}{detail}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="catchup", description="missed-run recovery for the lifecycle schedules")
    parser.add_argument("--vault", default=None)
    parser.add_argument("--check", action="store_true", help="only report what is due; run nothing")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--config", default=None, help="config file (overrides UNIFIED_MEMORY_CONFIG and ~/.unified-memory.yaml)")
    args = parser.parse_args(argv)
    try:
        if args.config:
            use_config(args.config)
        config_snapshot = read_active_config()
        vault = Path(args.vault) if args.vault else resolve_vault(config_snapshot)
        mode = catchup_mode(config_snapshot)
        if mode not in CATCHUP_MODES:
            detail = f"{CATCHUP_MODE_KEY} must be one of {CATCHUP_MODES}"
            print(json.dumps({"error": "catchup-mode-invalid", "detail": detail}, ensure_ascii=False)
                  if args.json else f"catchup: catchup-mode-invalid: {detail}", file=sys.stderr)
            return 3
    except ConfigError as exc:
        print(json.dumps({"error": exc.code, "detail": str(exc)}, ensure_ascii=False) if args.json
              else f"catchup: {exc.code}: {exc}", file=sys.stderr)
        return 3
    if mode == "check":
        report = due(vault)
        if not args.check:
            report["mode"] = "read_only"
    elif args.check:
        report = due(vault)
    else:
        with redirect_stdout(io.StringIO()) if args.json else nullcontext():
            report = run(vault, config=config_snapshot)
    _print_report(report, args.json)
    retry = any(job["status"] == "failed" or job.get("stamped") is False
                for job in report.get("jobs", {}).values())
    return 1 if retry else 0


if __name__ == "__main__":
    raise SystemExit(main())
