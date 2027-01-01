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
import errno
import io
import json
import os
import sys
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from uuid import uuid4

from . import forgetter, promoter
from .app.govern import adjudication, forget
from .domain.policy import FORGET_HOUR, FORGET_WEEKDAY, forget_run_day, weekly_anchor
from .app.ingest import digest as digest_mod
from .app.lifecycle import maintenance, progress, tasks
from .app.lifecycle.commands import promote_summary, run_retries
from .app.maintain import dispatch
from .app.maintain.backfill import ensure_backfilled
from .app.maintain.drift_verify import verify_drift
from .infra import taskqueue
from .infra.config import ConfigError, read_active_config, resolve_vault, use_config
from .infra.schedule import completed_periods, mark_schedule_run, read_schedule_state
from .infra.store import update_index
from .infra.store.audit import execution_batch
from .infra.vault import canonical_dir, ensure_vault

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


def _parse_day(value: str | None) -> dt.date | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _task_due_at(schedule: dict) -> str | None:
    deadline = schedule.get("next_due_ts")
    if not isinstance(deadline, (int, float)) or isinstance(deadline, bool):
        return None
    try:
        return dt.datetime.fromtimestamp(deadline, dt.timezone.utc).isoformat(timespec="milliseconds")
    except (OSError, OverflowError, ValueError):
        return None


def due(vault: Path, now: dt.datetime | None = None) -> dict:
    """Which lifecycle jobs are overdue right now.

    Promotion follows the daily stamp plus new inbox versions. Forgetting
    is due unless it ran in the current weekly period.
    """
    now = now or dt.datetime.now()
    report = _scheduled(vault, now)
    if not report["promote"]:
        try:
            report["promote"] = progress.plan(vault, now.date().isoformat(), daily=False) is not None
        except (OSError, ValueError):
            report.update(promote=True, promote_error="progress-unavailable")
    report['adjudicate'] = adjudication.adjudication_due(vault, now)
    try:
        schedule = {}
        report["retry"] = tasks.due(vault, now.timestamp(), schedule=schedule)
        report["taskDueAt"] = _task_due_at(schedule)
    except taskqueue.QueueCorrupt:
        report.update(retry=False, retry_error="queue-corrupt")
    return report


def _scheduled(vault: Path, now: dt.datetime) -> dict:
    state = read_schedule_state(vault)
    last_promote = _parse_day(state.get("last_promote"))
    last_forget = _parse_day(state.get("last_forget"))
    anchor = weekly_anchor(now)
    return {
        "promote": now.date().isoformat() not in completed_periods(state, 'promote'),
        "forget": anchor.isoformat() not in completed_periods(state, 'forget'),
        "anchor": anchor.isoformat(),
        "last_promote": last_promote.isoformat() if last_promote else None,
        "last_forget": last_forget.isoformat() if last_forget else None,
    }


def _run_promote_job(vault: Path, plan: dict) -> dict:
    progress.save(vault, plan)
    try:
        outcome = promoter.auto_promote_outcome(vault, day=plan['day'])
        status, data = promote_summary(outcome)
        progress.finish(vault, plan, outcome, status)
    except Exception:
        progress.save(vault, {**plan, "status": "failed"})
        raise
    return {
        "status": "partial" if status == "partial" else "ran",
        "trigger": plan["trigger"],
        "rejected": outcome["rejected"],
        **data,
    }


def _check_due(vault: Path, now: dt.datetime | None = None) -> dict:
    run_id = uuid4().hex
    try:
        if not vault.is_dir() or not canonical_dir(vault).is_dir():
            return {"effectiveMode": "check", "error": "vault-missing",
                    "check": dispatch.finished_check(run_id, "failed", "due")}
        report = due(vault, now)
    except (OSError, ValueError, taskqueue.QueueCorrupt):
        return {"effectiveMode": "check", "error": "due-unavailable",
                "check": dispatch.finished_check(run_id, "failed", "due")}
    partial = report.get("promote_error") or report.get("retry_error")
    report["effectiveMode"] = "check"
    report["check"] = dispatch.finished_check(run_id, "partial" if partial else "complete", "due")
    return report


def _jobs_complete(report: dict) -> bool:
    jobs = report["jobs"]
    queue = report.get("queue", {})
    parts = [jobs.get(name, {}) for name in ("promote", "forget", "retry", "adjudicate")]
    parts.extend((report.get("backfill", {}), report.get("drift", {})))
    return not (report.get("retryFrozen")
               or report.get('archive', {}).get('incomplete')
               or any(part.get("status") not in ("ran", "skipped", "ok", "nothing_due", "ready")
                      or part.get("stamped") is False or part.get("failed") for part in parts)
               or not queue or queue.get("status") not in (None, "skipped", "ok", "ran")
               or any(queue.get(key) for key in ("skipped", "failed", "deferred", "unavailable", "errors")))


def _check_result(report: dict) -> dict | None:
    jobs = report["jobs"]
    doctor = jobs["doctor"]
    check = doctor.get("check")
    if not check:
        return None
    if check["result"] == "failed" or doctor["status"] == "failed":
        return {**check, "result": "failed"}
    partial = (check["result"] != "complete" or doctor.get("issues") != 0 or not _jobs_complete(report)
               or jobs.get("vectors", {}).get("status") != "ready"
               or any(case.get("status") not in ("verified", "not-reproduced") for case in doctor.get("cases", [])))
    return {**check, "result": "partial" if partial else "complete"}


def _failure_detail(error: Exception) -> str:
    if isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EROFS):
        return errno.errorcode[error.errno]
    return type(error).__name__


def _retry_jobs(vault: Path, clock: dt.datetime, frozen: set[str], report: dict) -> None:
    try:
        status, data = run_retries(vault, now=clock.timestamp(), frozen=frozen)
        report["taskDueAt"] = _task_due_at(data)
        if any(item.get("result") == "frozen" for item in data.get("results", [])):
            report["retryFrozen"] = True
        counts = {name: data.get(name, 0) for name in ("ok", "failed", "probes", "reclassified", "busy")}
        report["jobs"]["retry"] = {"status": status, **counts}
    except Exception as exc:
        report["jobs"]["retry"] = {"status": "failed", "detail": _failure_detail(exc)}


@execution_batch
def run(vault: Path, now: dt.datetime | None = None, config: dict[str, str] | None = None) -> dict:
    """Run the overdue jobs, each isolated so one failure costs only itself.

    Inbox events also wake promotion between daily runs. Adjudication runs after
    the producers, regardless of their stamps, on evidence changes or a
    review deadline. An unresolved fact is not a technical job failure.
    """
    config_snapshot = read_active_config() if config is None else config
    mode = catchup_mode(config_snapshot)
    if mode == "check":
        return _check_due(vault, now)
    if mode != "write":
        raise ValueError("invalid catchup mode")
    ensure_vault(vault)
    clock = now or dt.datetime.now()
    report = _scheduled(vault, clock)
    report["effectiveMode"] = mode
    report["jobs"] = {}

    def govern(routes: set[str], frozen: set[str]) -> dict:
        report.update(_scheduled(vault, clock))
        try:
            report.update(maintenance.reconcile_capture(vault, config_snapshot, frozen))
        except Exception as exc:
            report.update(queue={'status': 'failed', 'detail': _failure_detail(exc)},
                          coverage=None, archive={'blocked': True, 'incomplete': True})
        if report['archive']['blocked']:
            frozen = frozen | {'promote'}
        plan = None
        if not frozen & {"promote", "canonical", "inbox"}:
            try:
                plan = progress.plan(vault, clock.date().isoformat(), daily=report["promote"], routed="promote" in routes)
                report["promote"] = plan is not None
            except (OSError, ValueError) as exc:
                report["jobs"]["promote"] = {"status": "failed", "detail": _failure_detail(exc)}
        _retry_jobs(vault, clock, frozen, report)
        _govern(vault, clock, config_snapshot, report, routes, frozen, plan)
        drift = report["drift"]
        return {"promote": report["jobs"]["promote"]["status"],
                "jobsComplete": _jobs_complete(report), "runReason": "catchup",
                "adjudicate": report["jobs"]["adjudicate"]["status"],
                "verify-drift": drift["status"],
                "driftModelCalls": 0 if drift["status"] in ("skipped", "frozen") else drift.get("llmChecked")}

    try:
        report["jobs"]["doctor"] = dispatch.run(vault, clock, govern)
        report["jobs"]["vectors"] = report["jobs"]["doctor"]["embeddings"]
    except Exception as exc:
        for job in ("promote", "forget", "adjudicate"):
            report["jobs"].setdefault(job, {"status": "skipped", "detail": "patrol unavailable"})
        report.setdefault("adjudicate", False)
        report["jobs"]["doctor"] = {"status": "failed", "detail": _failure_detail(exc)}
        if getattr(exc, "check_receipt", None):
            report["jobs"]["doctor"]["check"] = exc.check_receipt
        report["jobs"]["vectors"] = {"status": "degraded", "reason": "patrol-unavailable", "fallback": "unavailable"}
    report["check"] = _check_result(report)
    return report


def _owner_failure(vault: Path, job: str, version: str, stage: str, now: dt.datetime) -> None:
    try:
        tasks.wake_failure(vault, job, tasks.wake_payload(vault, job, version, stage), now.timestamp())
    except (OSError, taskqueue.QueueCorrupt):
        print('recovery queue unavailable; owner progress retained', file=sys.stderr)


def _forget_job(vault: Path, now: dt.datetime) -> None:
    period = weekly_anchor(now).isoformat()
    current = progress.stage(vault, 'forget', period)
    if not current.get('applied'):
        clock = forget.scheduled_clock.set(now)
        try:
            forgetter.demote(vault, dry_run=False)
        except OSError as error:
            if getattr(error, 'forget_applied', False):
                progress.checkpoint(vault, 'forget', period, applied=True)
            raise
        finally:
            forget.scheduled_clock.reset(clock)
        progress.checkpoint(vault, 'forget', period, applied=True)
    mark_schedule_run(vault, 'forget', day=forget_run_day(now))


def _govern(vault: Path, now: dt.datetime, config_snapshot: dict, report: dict,
            routes: set[str], frozen: set[str], plan: dict | None) -> None:
    for job in ("promote", "forget"):
        if job in report["jobs"]:
            continue
        if (job in frozen or "canonical" in frozen or (job == "promote" and "inbox" in frozen)
                or (job == 'forget' and frozen & {'index', 'conflicts', 'adjudicate'})):
            report["jobs"][job] = {"status": "frozen"}
            continue
        try:
            if not report[job]:
                report["jobs"][job] = {"status": "skipped", "detail": "not due"}
            elif job == "promote":
                report["jobs"][job] = _run_promote_job(vault, plan)
            else:
                _forget_job(vault, now)
                report["jobs"][job] = {"status": "ran"}
            if job == 'forget':
                review = forget.review_dormant(vault, now)
                if review.get('checked'):
                    report['jobs'][job] = {'status': 'ran', **review}
            if job == 'promote' and plan and report['jobs'][job].get('stamped') is False:
                _owner_failure(vault, job, progress.plan_version(plan), 'progress', now)
            else:
                tasks.settle_wakes(vault, job, now=now.timestamp())
        except Exception as exc:  # noqa: BLE001 — the other job must still run
            if job == 'forget' or plan:
                version = weekly_anchor(now).isoformat() if job == 'forget' else progress.plan_version(plan)
                _owner_failure(vault, job, version, 'progress', now)
            report["jobs"][job] = {"status": "failed", "detail": str(exc)}
    _run_auxiliary(vault, now, config_snapshot, report, routes, frozen)
    if frozen & {"adjudicate", "conflicts", "canonical"}:
        report["adjudicate"] = False
        report["jobs"]["adjudicate"] = {"status": "frozen"}
        return
    try:
        outcome = adjudication.consume_conflicts(vault, now)
        report['jobs']['adjudicate'] = outcome
        report['adjudicate'] = bool(outcome['checked'])
    except Exception as exc:
        report['adjudicate'] = True
        report['jobs']['adjudicate'] = {'status': 'failed', 'detail': str(exc)}


def _run_auxiliary(vault: Path, now: dt.datetime | None, config_snapshot: dict, report: dict,
                   routes: set[str], frozen: set[str]) -> None:
    try:
        if frozen & {"canonical", "backfill", "index"}:
            report["backfill"] = {"status": "frozen"}
        else:
            projection = progress.stage(vault, 'backfill', 'ids').get('projection')
            backfill_report = None if projection else ensure_backfilled(vault)
            if projection or (backfill_report and backfill_report["lines"]):
                progress.checkpoint(vault, 'backfill', 'ids', projection=True)
                update_index(vault, force=True)
                progress.checkpoint(vault, 'backfill', 'ids', projection=False)
            tasks.settle_wakes(vault, 'backfill', now=now.timestamp())
            report["backfill"] = (
                {"status": "ran", "lines": backfill_report["lines"]} if backfill_report is not None
                else {"status": "skipped", "detail": "already done"}
            )
    except Exception as exc:  # noqa: BLE001 — must never fail the catchup
        _owner_failure(vault, 'backfill', 'ids', 'projection' if projection else 'progress', now)
        report["backfill"] = {"status": "failed", "detail": str(exc)}
    # Daily drift verification (3B): stamp-gated, LLM cost bounded — see
    # _run_drift_job for the retry-on-transport-failure semantics.
    try:
        if frozen & {"drift", "conflicts"}:
            report["drift"] = {"status": "frozen"}
        else:
            _run_drift_job(vault, report, now, requested="verify-drift" in routes)
            if report['drift']['status'] == 'partial':
                _owner_failure(vault, 'drift', now.date().isoformat(), 'verify', now)
            else:
                tasks.settle_wakes(vault, 'drift', now=now.timestamp())
    except Exception as exc:  # noqa: BLE001 — must never fail the catchup
        _owner_failure(vault, 'drift', now.date().isoformat(), 'verify', now)
        report["drift"] = {"status": "failed", "detail": str(exc)}


def _run_drift_job(vault: Path, report: dict, now, *, requested: bool = False) -> None:
    """Verify provenance facts against their sources once a day (3B), bounded
    at DRIFT_DAILY_LIMIT facts/day — the LLM cost ceiling. An LLM-transport
    failure does NOT consume the day (the next catchup retries), while a
    genuine run does."""
    today = (now or dt.datetime.now()).strftime("%Y-%m-%d")
    if not requested and today in completed_periods(read_schedule_state(vault), 'drift'):
        report["drift"] = {"status": "skipped", "detail": "already run today"}
        return
    drift_report = verify_drift(vault, apply=True, limit=DRIFT_DAILY_LIMIT, period=today)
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
    if report.get("error"):
        print(f"catchup: {report['error']}")
    for job in ("promote", "forget", "adjudicate", "retry", "doctor", "vectors"):
        if job not in report and job not in report.get("jobs", {}):
            continue
        outcome = report["jobs"][job] if "jobs" in report else {"status": "due" if report[job] else "not due"}
        detail = f" — {outcome['detail']}" if outcome.get("detail") else ""
        if job == "vectors" and outcome.get("reason"):
            detail = f" — {outcome['reason']}; fallback={outcome['fallback']}"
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
    if mode == "check" or args.check:
        report = _check_due(vault)
        if not args.check:
            report["mode"] = "read_only"
    else:
        with redirect_stdout(io.StringIO()) if args.json else nullcontext():
            report = run(vault, config=config_snapshot)
    _print_report(report, args.json)
    retry = any(job["status"] == "failed" or job.get("stamped") is False
                for job in report.get("jobs", {}).values())
    return 1 if retry or (report.get("check") or {}).get("result") == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
