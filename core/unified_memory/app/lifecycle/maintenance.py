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

import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from ...infra import hookstate
from ...infra.config import default_path, read_active_config
from ...infra.providers import embed
from ...infra.schedule import mark_schedule_run
from ...infra.store import record_audit, set_meta
from ...infra.vault import canonical_dir, processed_dir, submission_dir
from . import archive_handoff, tasks
from ..ingest import digest as digest_mod
from ..ingest.digest import archive_digest_batch, digest, digest_enabled
from ..maintain.backfill import BACKFILL_MARKER_KEY, plan_backfill, run_backfill
from ..maintain.drift_verify import _provenance_facts, verify_drift
from .archive_handoff import handoff_archive_candidates
from .tasks import hook_queue_pending

DRIFT_DEFAULT_LIMIT = 10  # same daily ceiling catchup uses
CAPTURE_COVERAGE = 'capture_coverage_v1'


def _manifest(vault: Path, config: dict) -> dict:
    raw = json.loads(config['archive.manifest'])
    if (not isinstance(raw, dict) or raw.get('vaultId') != hookstate.vault_id(vault)
            or not isinstance(raw.get('archives'), list) or type(raw.get('complete')) is not bool):
        raise ValueError('invalid manifest scope')
    start, end = (datetime.fromisoformat(raw[field]) for field in ('from', 'to'))
    if not start.tzinfo or not end.tzinfo or not start < end <= datetime.now(timezone.utc):
        raise ValueError('invalid interval')
    archives = {}
    for item in raw['archives']:
        if not isinstance(item, dict) or not isinstance(item.get('path'), str):
            raise ValueError('invalid archive')
        version = item.get('version')
        if not isinstance(version, str) or len(version) != 64 or not all(char in '0123456789abcdef' for char in version):
            raise ValueError('invalid revision')
        path = archive_handoff.archive_path(vault, item['path'])
        if not digest_mod.DATE_RE.match(path.stem):
            raise ValueError('not a dated archive')
        marker = item.get('captureId')
        if marker is not None and (not isinstance(marker, str) or not marker.startswith('capture-')):
            raise ValueError('invalid capture reference')
        if (path, version) in archives and archives[path, version] != marker:
            raise ValueError('conflicting capture references')
        archives[path, version] = marker
    return {'from': start, 'to': end, 'complete': raw['complete'], 'archives': archives}


def _queue_inventory(vault: Path) -> tuple[dict, set, bool]:
    queue, done = hookstate.queue_path(vault), hookstate.done_path(vault)
    text = queue.read_text(encoding='utf-8') if queue.exists() else ''
    entries = hookstate.queue_entries(vault, text)
    markers = set(done.read_text(encoding='utf-8').splitlines()) if done.exists() else set()
    valid = all(hookstate.queue_entries(vault, line) for line in text.splitlines() if line.strip())
    return entries, markers, valid


def _coverage(vault: Path, manifest: dict | None, reasons: set, expected=None, closed=None) -> dict:
    receipt = {'version': 1, 'producer': 'capture-reconcile',
               'scopeId': hashlib.sha256(str(vault.resolve()).encode()).hexdigest()[:16],
               'observedAt': datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
               'from': manifest['from'].isoformat() if manifest else None,
               'to': manifest['to'].isoformat() if manifest else None,
               'expected': expected, 'closed': closed, 'unresolved': sorted(reasons),
               'complete': bool(manifest and manifest['complete'] and not reasons and expected == closed)}
    set_meta(vault, CAPTURE_COVERAGE, json.dumps(receipt))
    return receipt


def _reconcile_archives(vault: Path, manifest: dict, entries: dict, done: set, enabled: bool,
                        reasons: set, summary: dict) -> tuple[set, set, int]:
    reserved, confirmed = set(), set()
    closed = 0
    for (path, version), linked in manifest['archives'].items():
        matches = {marker for marker, entry in entries.items()
                   if entry['path'] == str(path) and entry.get('version') == version}
        if linked is not None:
            if linked not in entries or linked in reserved:
                reasons.add('unverified_link')
            else:
                matches.add(linked)
        reserved.update(matches)
        try:
            if hookstate.transcript_version(path, root=canonical_dir(vault)) != version:
                reasons.add('source_changed')
                continue
            if matches & done:
                confirmed.update(matches)
                closed += 1
                continue
            _, handoff = handoff_archive_candidates(vault, dry_run=False, paths=[path])
            summary['created'] += handoff['created']
            if any(handoff[field] for field in ('failed', 'backoff', 'capped', 'deferred', 'unsafe')):
                reasons.add('handoff_pending')
                summary['blocked'] = True
                continue
            if not enabled:
                reasons.add('digest_not_enabled')
                continue
            result = archive_digest_batch(vault, budget=2 - summary['chunks'], paths=[path])
            for field in ('written', 'chunks', 'deferred'):
                summary[field] += result[field]
            if result.get('unavailable') or result['skipped']:
                reasons.add('digest_incomplete')
                summary['blocked'] = True
            elif result['deferred']:
                reasons.add('budget')
            elif hookstate.transcript_version(path, root=canonical_dir(vault)) != version:
                reasons.add('source_changed')
            else:
                confirmed.update(matches)
                closed += 1
        except (OSError, ValueError, RuntimeError):
            reasons.add('source_unavailable')
            summary['blocked'] = True
    return reserved, confirmed, closed


def reconcile_capture(vault: Path, config: dict, frozen: set[str]) -> dict:
    summary = dict(created=0, written=0, chunks=0, deferred=0, blocked=False)
    reasons = set()
    if frozen & {'inbox', 'queue', 'archive-handoff', 'archive-digest'}:
        return {'queue': {'status': 'frozen'}, 'coverage': None, 'archive': summary}
    if not digest_mod.digest_enabled_from_config(config):
        return {'queue': {'status': 'skipped', 'detail': 'digest disabled in config'}, 'archive': summary,
                'coverage': _coverage(vault, None, {'disabled'})}
    try:
        manifest = _manifest(vault, config)
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        manifest = None
        reasons.add('manifest_unavailable')
    if manifest is None:
        coverage = _coverage(vault, None, reasons)
        queue = digest_mod.digest(vault, source='queue', budget=2)
    else:
        _coverage(vault, manifest, {'in_progress'})
        entries, done, valid = _queue_inventory(vault)
        if not manifest['complete']:
            reasons.add('partial_scope')
        if not valid:
            reasons.add('queue_gap')
        reserved, confirmed, closed = _reconcile_archives(
            vault, manifest, entries, done, config.get('digest.enabled', '').strip().lower() == 'true', reasons, summary)
        queue = digest_mod.digest(vault, source='queue', budget=2 - summary['chunks'],
                                  reserved=reserved, confirmed=confirmed - done)
        current, acknowledged, intact = _queue_inventory(vault)
        if current != entries or not intact or not confirmed <= acknowledged:
            reasons.add('queue_gap')
        expected = len(manifest['archives'])
        for marker, entry in entries.items():
            if marker in reserved:
                continue
            try:
                stamp = datetime.fromisoformat(entry['ts']).astimezone(timezone.utc)
            except (KeyError, TypeError, ValueError, OverflowError):
                reasons.add('interval_gap')
                continue
            if manifest['from'] <= stamp < manifest['to']:
                expected += 1
                if marker in acknowledged and 'version' in entry:
                    closed += 1
                else:
                    reasons.add('queue_pending')
        if reasons & {'queue_gap', 'interval_gap', 'partial_scope', 'unverified_link'}:
            expected = closed = None
        coverage = _coverage(vault, manifest, reasons, expected, closed)
    summary['blocked'] |= bool(queue.get('failed'))
    summary['incomplete'] = bool(manifest and reasons)
    return {'queue': queue, 'archive': summary, 'coverage': coverage}


def submission_route(vault: Path) -> tasks.RetryRoute:
    def existing(payload):
        name = payload.get('name')
        if (not isinstance(name, str) or Path(name).name != name or not name.endswith('.md')
                or payload.get('stage') != 'receipt'):
            return None
        for directory in (submission_dir(vault), processed_dir(vault)):
            path = directory / name
            if not path.is_symlink() and path.is_file() and path.resolve().is_relative_to(directory.resolve()):
                content = path.read_bytes()
                if hashlib.sha256(content).hexdigest() == payload.get('version'):
                    return content.decode().rstrip('\n')
        return None

    def retry(payload):
        body = existing(payload)
        if body is None:
            raise tasks.UnsafeReplay('submission missing or changed')
        if not record_audit(vault, payload['name'].rsplit('-', 3)[0], 'submit', payload['name'],
                            operation='submit:' + body, event_key=tasks.idempotency_key('submit:receipt', payload),
                            reason_code='submitted'):
            raise OSError('submission receipt unavailable')

    return tasks.RetryRoute('cmd_submit', 'submission_receipt', 'submit:receipt', 'receipt',
                            'persisted submission event', retry, lambda payload: existing(payload) is not None)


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
    if os.environ.get('UNIFIED_MEMORY_CUTOVER_CAPTURE') == '1' and read_active_config().get('digest.enabled') != 'true':
        return 'nothing_due', {'apply': True, 'reason': 'archive extraction not enabled'}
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
    if apply and os.environ.get('UNIFIED_MEMORY_CUTOVER_CAPTURE') == '1':
        config = read_active_config()
        if 'archive.manifest' in config:
            result = reconcile_capture(vault, config, set())
            data = {**result['archive'], 'reconciled': True}
            return ('partial' if data['blocked'] else 'ok'), data
    return handoff_archive_candidates(vault, dry_run=not apply, limit=limit)


JOBS = {"archive-handoff": archive_handoff_job, "archive-digest": archive_digest_job, "backfill": backfill_job,
        "queue-digest": queue_digest_job, "drift": drift_job}
