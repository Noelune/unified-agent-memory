# -*- coding: utf-8 -*-
"""health — diagnostics and reversible housekeeping.

Two commands live here:

  doctor   one diagnostic pass over the vault, the derived index and the
           lifecycle queues. It never writes canonical notes, but it refreshes
           the derived SQLite index and ledger. It returns a machine-readable
           report plus a list of issues with a severity, so a cron job or an
           agent can decide what to do without scraping prose.
  gc       previews eligible stale retrieval and cache rows. Confirmed changes
           keep recovery snapshots; unrelated indexes are report-only.

Nothing here promotes, adjudicates, edits canonical notes or deletes user
data. Both entry points are safe to call from a scheduler.
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timedelta
from pathlib import Path

from ...infra.providers import embed as embed_mod
from ...domain.markdown import bare_fact_line, redact
from ...domain.policy import (
    CONFLICT_FILE,
    NON_SUBMISSION_FILES,
    SITUATION_DIR,
    is_conflict_copy,
)
from ...infra.store import (
    index_db_for as store_index_db_for,
    update_index as store_update_index,
    get_meta,
    index_counts,
    orphan_index_report,
    vacuum_index,
)
from ...infra.store.ledger import occurrence_doc, refresh_ledger
from ...infra.store.maintain import StorageError, cleanup_rows, inspect_index
from ...infra.store.readonly import index_read_issue
from ...infra.vault import canonical_dir, ensure_vault, indexed_files as vault_indexed_files, unindexed_notes
from ...infra.conflicts import blocked_facts, read_conflicts
from .duplicates import removal_plan

ACCESS_RETENTION_DAYS = 180
QUERY_CACHE_RETENTION_DAYS = 30
ORPHAN_INDEX_DAYS = 30
BLOAT_BYTES = 100 * 1024 * 1024
STALE_INBOX_DAYS = 7
UNCLASSIFIED_FILE = "未归类事实.md"


def _days_ago(timestamp: float, now: float | None = None) -> float:
    return max(0.0, ((now or time.time()) - timestamp) / 86400)


def _issue(severity: str, code: str, message: str, hint: str = "") -> dict:
    return {"severity": severity, "code": code, "message": message, "hint": hint}


# _orphan_indexes lives in infra.store.maintain now (it opens OTHER databases
# read-only, which only the store is allowed to do).
_orphan_indexes = orphan_index_report

# ---- doctor: section builders -------------------------------------------
#
# doctor() only orchestrates. Each _check_* fills one section of the report;
# they run in exactly this order because the report dict's JSON key order is
# byte-compared by the CLI snapshot.


def _check_index(vault: Path, report: dict) -> list[Path]:
    """Fill the ``index`` and ``digest`` sections."""
    db_path = store_index_db_for(vault)
    store_update_index(vault)
    canonical_files = vault_indexed_files(vault)
    # The ledger is a derived projection like the memories table: a refresh
    # here keeps it honest after out-of-band vault edits (audit 2026-11-01:
    # 51 stale `---` claims survived because refresh_ledger only ever ran in
    # the one-time backfill, so the projection never followed the files).
    refresh_ledger(vault, indexed_paths=canonical_files)
    counts = index_counts(vault)
    report["index"] = {
        "path": str(db_path),
        "bytes": db_path.stat().st_size if db_path.exists() else 0,
        **counts,
    }
    report["digest"] = {"cursor": get_meta(vault, "digest_cursor")}
    return canonical_files


def _check_inbox(ctx: Path, report: dict) -> None:
    """Fill the ``inbox`` section."""
    inbox_files = (
        sorted((ctx / "Agent提交区").glob("*.md"))
        if (ctx / "Agent提交区").is_dir()
        else []
    )
    inbox_files = [p for p in inbox_files if p.name not in NON_SUBMISSION_FILES]
    oldest = min((p.stat().st_mtime for p in inbox_files), default=None)
    report["inbox"] = {
        "count": len(inbox_files),
        "oldestDays": round(_days_ago(oldest), 1) if oldest is not None else None,
        "files": [p.name for p in inbox_files],
    }
    if "documents" in report:
        report["inbox"]["versions"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in inbox_files}


def _check_canonical(
    ctx: Path,
    vault: Path,
    report: dict,
    *,
    indexed_paths: list[Path] | None = None,
) -> None:
    """Fill the ``canonical`` section."""
    canonical_files = vault_indexed_files(vault) if indexed_paths is None else indexed_paths
    copies = sorted(p.name for p in ctx.glob("*.md") if is_conflict_copy(p.name))
    duplicates: list[dict] = []
    try:
        disputed = blocked_facts(vault)
    except (OSError, ValueError, RuntimeError):
        disputed = None
    for path in canonical_files:
        content = path.read_bytes()
        if "documents" in report:
            report["documents"][str(path)] = hashlib.sha256(content).hexdigest()
        if disputed is None:
            continue
        lines = content.decode("utf-8", errors="replace").splitlines(keepends=True)
        for position in removal_plan(lines, disputed):
            duplicates.append({"doc": occurrence_doc(vault, path), "line": redact(bare_fact_line(lines[position]))})
            if "documents" in report:
                duplicates[-1]["path"] = str(path)
    unclassified = ctx / SITUATION_DIR / UNCLASSIFIED_FILE
    report["canonical"] = {
        "files": len(canonical_files),
        "conflictCopies": copies,
        "duplicateLines": duplicates if disputed is not None else None,
        "unindexedNotes": unindexed_notes(vault, indexed_paths=canonical_files),
        # Count bullets the same way the duplicate scan above does. A bare
        # `startswith("-")` also matches a markdown `---` rule, so the note
        # reported one phantom "fact" per horizontal rule and the "N fact(s)
        # landed in 未归类事实" finding overstated the backlog. The file is
        # written by this module, so both readers must agree on what a fact
        # line is.
        "unclassifiedLines": (
            sum(
                1
                for line in unclassified.read_text(encoding="utf-8", errors="replace").splitlines()
                if line.strip().startswith(("- ", "• ", "* "))
            )
            if unclassified.is_file()
            else 0
        ),
    }


def _check_conflicts(vault: Path, report: dict) -> None:
    """Fill the ``conflicts`` section, including queue age."""
    conflicts = read_conflicts(vault)
    if "documents" in report:
        report["conflictVersion"] = hashlib.sha256(json.dumps(conflicts, sort_keys=True).encode()).hexdigest()
    now = time.time()
    ages: list[float] = []
    for entry in conflicts:
        at = str(entry.get("at", "")).strip()
        try:
            stamp = time.mktime(time.strptime(at, "%Y-%m-%d %H:%M"))
        except (ValueError, OverflowError):
            continue
        ages.append(_days_ago(stamp, now))
    report["conflicts"] = {
        "count": len(conflicts),
        "oldestDays": round(max(ages), 1) if ages else 0,
        # STALE_INBOX_DAYS is the project's existing aging constant; reusing it
        # keeps this threshold sourced rather than a new invented number.
        "staleCount": sum(1 for days in ages if days > STALE_INBOX_DAYS),
    }


def _check_embeddings(vault: Path, report: dict) -> None:
    """Fill the ``embeddings`` section."""
    index = report["index"]
    total = index.get('eligibleVectors')
    missing = index.get('missingVectors')
    measurable = (bool(index.get('activeVersion')) and type(total) is int and type(missing) is int
                  and 0 <= missing <= total and not index.get('stale') and not index.get('unreadable'))
    configured = None
    opened = None
    try:
        configured = embed_mod.configured()
        if configured:
            opened = embed_mod.circuit_open()
    except Exception:  # noqa: BLE001 — diagnostics must never crash
        pass
    reason = ""
    if index.get('unreadable'):
        reason = 'index-unreadable'
    elif index.get("stale"):
        reason = "index-stale"
    elif not measurable:
        reason = 'projection-unavailable'
    elif configured is None or (configured and opened is None):
        reason = 'provider-unavailable'
    elif not configured:
        reason = "not-configured"
    elif opened:
        reason = "circuit-open"
    elif missing:
        reason = "missing-vectors"
    report["embeddings"] = {
        'configured': configured, 'eligible': total if measurable else None,
        'missing': missing if measurable and total else None, 'covered': total - missing if measurable else None,
        'coverage': (total - missing) / total if measurable and total else None,
        'activeVersion': index.get('activeVersion') if measurable else None,
        'committedBatches': index.get('committedBatches') if measurable else None,
        'committedRows': index.get('committedRows') if measurable else None,
        "status": "degraded" if reason else "ready", "reason": reason,
        "fallback": "unavailable" if not measurable else ("lexical" if reason else ""),
    }


def _check_orphans(vault: Path, report: dict) -> None:
    """Fill the ``orphanIndexes`` section (the one key added after the skeleton)."""
    orphaned = _orphan_indexes(vault)
    sizes = [item['bytes'] for item in orphaned]
    ages = [item['ageDays'] for item in orphaned]
    report['orphanIndexes'] = {
        'count': len(orphaned), 'bytes': sum(sizes) if None not in sizes else None,
        'files': [item['path'] for item in orphaned], 'prunable': 0, 'retained': len(orphaned),
        'newestAgeDays': min(ages, default=None) if None not in ages else None,
    }


# ---- doctor: issue builders ----------------------------------------------
#
# The append order below is the render order the CLI snapshot pins byte for
# byte; every helper returns a list (0 or 1 items) and _issues concatenates
# them in this exact sequence.


def _flag_sync(report: dict) -> list[dict]:
    copies = report["canonical"]["conflictCopies"]
    if not copies:
        return []
    return [
        _issue(
            "error",
            "sync-conflict-copies",
            f"{len(copies)} sync conflict copy file(s) in 50-Agent-Context",
            "Open both copies, merge the winner, delete the other; these files are excluded from the index.",
        )
    ]


def _flag_conflicts(report: dict) -> list[dict]:
    conflicts = report["conflicts"]["count"]
    issues: list[dict] = []
    if conflicts:
        issues.append(
            _issue(
                "warn",
                "conflicts-pending",
                f"{conflicts} fact conflict(s) awaiting adjudication",
                f"Run `python -m unified_memory.promoter --adjudicate` (queue: {SITUATION_DIR}/{CONFLICT_FILE}).",
            )
        )
    stale = int(report["conflicts"].get("staleCount") or 0)
    if stale:
        issues.append(
            _issue(
                "warn",
                "conflicts-stale",
                f"{stale} conflict(s) older than {STALE_INBOX_DAYS} days",
                f"Adjudicate the oldest entries first (queue: {SITUATION_DIR}/{CONFLICT_FILE}).",
            )
        )
    return issues


def _flag_inbox(report: dict) -> list[dict]:
    report_inbox = report["inbox"]
    if report_inbox["count"] and (report_inbox["oldestDays"] or 0) > STALE_INBOX_DAYS:
        return [
            _issue(
                "warn",
                "inbox-stale",
                f"{report_inbox['count']} inbox file(s), oldest {report_inbox['oldestDays']} day(s)",
                "Run `python -m unified_memory.promoter --review` then `--apply`.",
            )
        ]
    return []


def _flag_duplicates(report: dict) -> list[dict]:
    duplicates = report["canonical"]["duplicateLines"]
    if duplicates is None:
        return [{**_issue("error", "dedup-unavailable", "Eligibility unavailable; canonical cleanup frozen."),
                 'scope': 'canonical'}]
    if not duplicates:
        return []
    return [
        _issue(
            "warn",
            "duplicate-facts",
            f"{len(duplicates)} exact duplicate fact line(s) in canonical notes",
            "Run `python -m unified_memory.promoter --repair-existing` (backed up first).",
        )
    ]


def _flag_coverage(report: dict) -> list[dict]:
    embeddings = report["embeddings"]
    missing = embeddings.get('missing')
    if embeddings['configured'] and missing and embeddings['reason'] in ('missing-vectors', 'circuit-open'):
        return [
            _issue(
                "warn",
                "embedding-coverage",
                f"{missing} eligible memories lack vectors",
                "Run `memory embed` to fill the measured gaps.",
            )
        ]
    return []


def _flag_bloat(report: dict) -> list[dict]:
    index = report["index"]
    if index.get("bytes", 0) > BLOAT_BYTES:
        return [
            _issue(
                "warn",
                "index-bloat",
                f"index database is {index['bytes'] / 1e6:.0f} MB",
                "Run `memory gc --apply --vacuum-only` to checkpoint and vacuum.",
            )
        ]
    return []


def _flag_orphans(report: dict) -> list[dict]:
    if not report["orphanIndexes"]["count"]:
        return []
    total = report["orphanIndexes"]["count"]
    size = report['orphanIndexes']['bytes']
    size_text = 'unknown size' if size is None else f'{size / 1e6:.1f} MB'
    return [_issue("info", "orphan-indexes", f'{total} unconfirmed index database(s), {size_text}',
                   'Report only. Preserve the database and related files for recovery regardless of age.')]


def _flag_unclassified(report: dict) -> list[dict]:
    lines = report["canonical"]["unclassifiedLines"]
    if not lines:
        return []
    return [
        _issue(
            "info",
            "unclassified-facts",
            f"{lines} fact(s) landed in {SITUATION_DIR}/{UNCLASSIFIED_FILE}",
            "Classify and move them into a canonical note, or extend CATEGORY_RULES.",
        )
    ]


def _flag_unindexed(report: dict) -> list[dict]:
    notes = report["canonical"].get("unindexedNotes") or {}
    if not notes.get("count"):
        return []
    examples = "、".join(notes.get("files", [])[:3])
    return [
        _issue(
            "warn",
            "unindexed-notes",
            f"{notes['count']} vault note(s) inside the memory territory are outside the index",
            "Add the path to KNOWLEDGE_SUBDIRS in infra/vault.py (or move the note into an indexed area), then run `memory sync`. Examples: " + examples,
        )
    ]


def _issues(report: dict) -> list[dict]:
    issues: list[dict] = []
    issues += _flag_sync(report)
    issues += _flag_conflicts(report)
    issues += _flag_inbox(report)
    issues += _flag_duplicates(report)
    issues += _flag_coverage(report)
    issues += _flag_bloat(report)
    issues += _flag_orphans(report)
    issues += _flag_unclassified(report)
    issues += _flag_unindexed(report)
    return issues


def doctor(vault: Path, *, refresh: bool = True) -> dict:
    """Return a complete health report.

    The interactive command refreshes projections. Background diagnosis must
    measure gaps before any writes and independently remeasure after dispatch.
    """
    ensure_vault(vault)
    ctx = canonical_dir(vault)
    report: dict = {
        "vault": str(vault),
        "ok": True,
        "index": {},
        "inbox": {},
        "canonical": {},
        "conflicts": {},
        "embeddings": {},
        "digest": {},
        "issues": [],
    }
    reason = index_read_issue(vault)
    if reason:
        refresh = False
    if refresh:
        indexed_paths = _check_index(vault, report)
    else:
        indexed_paths = vault_indexed_files(vault)
        report["documents"] = {}
    _check_inbox(ctx, report)
    _check_canonical(ctx, vault, report, indexed_paths=indexed_paths)
    _check_conflicts(vault, report)
    if not refresh:
        report["index"] = inspect_index(vault, report["documents"])
        if reason:
            report['index'].update(unreadable=True, reason=reason)
    _check_embeddings(vault, report)
    _check_orphans(vault, report)
    report["issues"] = _issues(report)
    if report["index"].get("unreadable"):
        report["issues"].append(_issue("error", "index-unreadable", "Index could not be checked"))
    elif report["index"].get("stale"):
        report["issues"].append(_issue("warn", "index-stale", "Index differs from canonical notes"))
    report["ok"] = not any(issue["severity"] == "error" for issue in report["issues"])
    return report


def gc(vault: Path, *, apply: bool = False, older_than_days: int = ORPHAN_INDEX_DAYS,
       vacuum: bool = True, prune_orphans: bool = True, plan: str | None = None,
       vacuum_only: bool = False) -> dict:
    ensure_vault(vault)
    orphans = _orphan_indexes(vault) if prune_orphans else []
    retention = {} if vacuum_only else {'access': ACCESS_RETENTION_DAYS, 'cache': QUERY_CACHE_RETENTION_DAYS}
    try:
        rows = cleanup_rows(vault, retention, apply=apply, expected=plan)
    except (OSError, ValueError, RuntimeError, StorageError):
        rows = {'status': 'unavailable', 'planned': None, 'changed': {}, 'retained': None,
                'failed': ['index-unavailable'], 'restored': False}
    report = {**rows, 'apply': apply, 'orphanIndexes': orphans, 'skipped': {'orphanIndexes': len(orphans)},
              'accessPruned': rows['changed'].get('access'), 'queryCachePruned': rows['changed'].get('cache'),
              'vacuumed': False, 'vacuumPlanned': vacuum}
    if apply and vacuum and not report['failed']:
        try:
            report['vacuumed'] = vacuum_index(vault)
        except (OSError, RuntimeError, StorageError):
            report['vacuumed'] = False
        if not report['vacuumed']:
            report['failed'].append('vacuum')
            report['status'] = 'partial' if report.get('operation') else 'failed'
        else:
            report['status'] = 'verified'
    return report
