# -*- coding: utf-8 -*-
"""maintenance — archive handoff plus the three side jobs ``catchup.run`` bundles.

``memory maintain archive-handoff|backfill|queue-digest|drift [--apply] [--json]``.
Each job has its own read-only check (the default), its own apply, and its own
status, so one failing never hides or blocks another. Nothing here schedules
itself.

  backfill      check: count fact lines without a block id (pure read)
                apply: assign ids through infra.vault.apply, set the marker
  queue-digest  check: count hook-queue entries not yet digested (pure read)
                apply: ``digest(source="queue")`` — needs the LLM key
  drift         check/apply: ``verify_drift`` — needs the LLM key; apply
                queues suspects for a human and stamps ``last_drift``

Without an LLM key queue-digest and drift return ``unavailable`` (exit 6)
before touching anything: drift's similarity pre-filter would otherwise queue
suspects with no model check behind them, and that must not look like success.
"""
from __future__ import annotations

import time
from pathlib import Path

from ...infra.config import default_path
from ...infra.providers import embed
from ...infra.schedule import mark_schedule_run
from ...infra.store import set_meta
from ..ingest.digest import archive_digest_batch, digest, digest_enabled
from ..maintain.backfill import BACKFILL_MARKER_KEY, plan_backfill, run_backfill
from ..maintain.drift_verify import _provenance_facts, verify_drift
from .archive_handoff import handoff_archive_candidates
from .tasks import hook_queue_pending

DRIFT_DEFAULT_LIMIT = 10  # same daily ceiling catchup uses


def backfill_job(vault: Path, apply: bool) -> tuple[str, dict]:
    _changeset, introduced = plan_backfill(vault)
    data = {"apply": apply, "lines": len(introduced),
            "notes": len({str(path) for path, _id, _bare in introduced})}
    if not apply:
        return ("ok" if introduced else "nothing_due"), data
    report = run_backfill(vault)
    set_meta(vault, BACKFILL_MARKER_KEY, time.strftime("%Y-%m-%dT%H:%M:%S"))
    data.update(lines=report["lines"], notes=report["docs"])
    return ("ok" if report["lines"] else "nothing_due"), data


def queue_digest_job(vault: Path, apply: bool, limit: int = 0) -> tuple[str, dict]:
    data = {"apply": apply, "pending": hook_queue_pending(vault),
            "enabled": digest_enabled(default_path()), "llm_configured": embed.configured()}
    if not data["enabled"]:
        return "nothing_due", {**data, "reason": "digest disabled in config"}
    if not data["pending"]:
        return "nothing_due", data
    if not data["llm_configured"]:
        return "unavailable", {**data, "reason": "no LLM key; nothing consumed"}
    if not apply:
        return "ok", data
    report = digest(vault, source="queue", limit=limit)
    data.update(written=report["written"], facts=report["facts"], skipped=len(report["skipped"]))
    return ("partial" if report["skipped"] else "ok"), data


def archive_digest_job(vault: Path, apply: bool, limit: int = 2) -> tuple[str, dict]:
    if not apply:
        return "nothing_due", {"apply": False, "reason": "archive extraction requires --apply"}
    if not digest_enabled(default_path()):
        return "nothing_due", {"apply": True, "reason": "digest disabled in config"}
    data = {"apply": True, **archive_digest_batch(vault, budget=max(1, min(2, limit)))}
    if data.get("unavailable"):
        return "unavailable", data
    return ("partial" if data["skipped"] else "ok" if data["pending"] else "nothing_due"), data


def drift_job(vault: Path, apply: bool, limit: int = DRIFT_DEFAULT_LIMIT) -> tuple[str, dict]:
    facts = _provenance_facts(vault)
    data = {"apply": apply, "provenance_facts": len(facts), "llm_configured": embed.configured()}
    if not facts:
        return "nothing_due", data
    if not data["llm_configured"]:
        return "unavailable", {**data, "reason": "no LLM key; nothing checked or queued"}
    report = verify_drift(vault, apply=apply, limit=limit)
    keys = ("checked", "prefiltered", "llmChecked", "llmErrors", "supported",
            "unsupported", "undecidable", "enqueued")
    data.update({key: report[key] for key in keys})
    if report["llmErrors"]:
        return "partial", {**data, "reason": "some LLM calls failed; last_drift not stamped"}
    if apply:
        mark_schedule_run(vault, "drift")
    return "ok", data


def archive_handoff_job(vault: Path, apply: bool, limit: int = 0) -> tuple[str, dict]:
    return handoff_archive_candidates(vault, dry_run=not apply, limit=limit)


JOBS = {"archive-handoff": archive_handoff_job, "archive-digest": archive_digest_job, "backfill": backfill_job,
        "queue-digest": queue_digest_job, "drift": drift_job}
