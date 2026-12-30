# -*- coding: utf-8 -*-
"""forget — memory decay (optional, conservative, fully reversible).

Moved from the top-level ``forgetter`` module (P3) so the app-layer CLI can
call it; ``unified_memory.forgetter`` re-exports every name below and keeps
the cron registration and its own argparse entry.

Upgraded from a pure "90 days unused" rule to a salience × decay +
citation-reinforcement score (borrowed from rohitg00/agentmemory's retention
scoring, with the batch-A correction that only CITED facts reinforce):

    score = min(1, importance × exp(-λ · age_days) + reinforcement)

  - importance comes from the memory type (architecture 0.9 … fact 0.5) stored
    in the memory database (index.py), falling back to a keyword classification.
  - λ controls decay speed; reinforcement grows slowly with the number of
    ``used`` events (the model cited the fact in a later turn). Retrievals do
    NOT count — rewarding them pinned stale facts forever.
  - A line is demoted only when score < FORGET_THRESHOLD, it is old enough, and
    it is not a durable/protected topic.

All rollback-friendly: demotion moves a line (with its stamp) into 记忆遗忘区/
and never deletes anything. The raw session archives are untouched.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import time
from collections import Counter
from contextvars import ContextVar
from pathlib import Path
from uuid import uuid4

from ...domain.adjudication import parse_statement
from ...domain.markdown import bare_fact_line, claim_id_of, doc_lines, is_versioned, parse_stamp
from ...domain.model import Change, ChangeSet
from ...domain.policy import (CANONICAL_DOCS, PROTECTED_TOPICS, classify_type, fact_key, forget_run_day,
                              recallable, salience_for, weekly_anchor)
from ...infra import journal, vault as vault_mod
from ...infra import write_guard
from ...infra.conflicts import blocked_facts
from ...infra.schedule import mark_schedule_run
from ...infra.store import ReadonlyForgetStats, forget_stats, index_state, record_audit
from ...infra.store.audit import execution_batch
from ...infra.store.readonly import recall_exclusions
from ...infra.vault import canonical_dir, ensure_vault, forget_dir, read_maybe
from ..maintain import recovery
from . import evidence

scheduled_clock = ContextVar('forget_clock', default=None)


def _now() -> dt.datetime:
    return scheduled_clock.get() or dt.datetime.fromtimestamp(time.time())

# Scoring knobs.
FORGET_THRESHOLD = 0.25   # demote when score drops below this
MIN_AGE_DAYS = 30         # never demote fresh facts
DECAY_LAMBDA = 0.02       # per-day decay rate above the durable floor
DURABLE_FLOOR = 0.45      # importance never fully decays; the floor keeps
                          # high-importance knowledge (prefs/architecture/rules)
                          # alive indefinitely while ordinary facts fade.
MAX_REINFORCEMENT = 0.2   # access-reinforcement cap

# Durable topics are never demoted. The whitelist itself lives in
# domain/policy.PROTECTED_TOPICS (batch C2): the old broad regex matched 75.5%
# of the live vault's facts and made forgetting a no-op — see the constant's
# comment there. The regex below is only the matcher over that explicit list.
PROTECTED_RE = re.compile("|".join(re.escape(topic) for topic in PROTECTED_TOPICS), re.I)
USAGE_RE = re.compile(r"｜使用 (\d+) 次(·最近 (\d{4}-\d{2}-\d{2}))?")


def parse_line(line: str) -> dict:
    # bare_fact_line strips the bullet too: the memories table stores the fact
    # without "- ", so a bullet-prefixed key never matched _index_stats and
    # importance/access reinforcement was silently ignored for every line.
    bare = bare_fact_line(line)
    written, _source, valid_until = parse_stamp(line)
    used = None
    last_used = None
    u = USAGE_RE.search(line)
    if u:
        used = int(u.group(1))
        last_used = u.group(3)
    return {
        "line": line,
        "bare": bare,
        "written": written,
        "valid_until": valid_until,
        "used": used,
        "last_used": last_used,
    }


def memory_score(importance: float, used_count: int, age_days: float) -> float:
    """Salience × (durable floor + decay) + citation reinforcement, clipped [0,1].

    ``importance`` is the long-term anchor: above the floor it keeps a memory
    alive indefinitely (preferences, architecture, rules); at or below it the
    exponential decay eventually drops the score under FORGET_THRESHOLD.
    Reinforcement counts ``used`` events only — facts the model actually
    cited — not retrievals (batch A).
    """
    decay = (1.0 - DURABLE_FLOOR) * math.exp(-DECAY_LAMBDA * age_days) + DURABLE_FLOOR
    reinforcement = min(MAX_REINFORCEMENT, 0.08 * math.log1p(max(0, used_count)))
    return min(1.0, importance * decay + reinforcement)


_index_stats = forget_stats


def _days_since(value: str, now: float) -> float | None:
    """Days between a stored ``YYYY-MM-DD…`` timestamp and ``now``."""
    text = (value or "")[:10]
    if len(text) != 10:
        return None
    try:
        return max(0.0, (now - time.mktime(time.strptime(text, "%Y-%m-%d"))) / 86400)
    except (ValueError, OverflowError):
        return None


def _line_score(vault: Path, path: Path, parsed: dict, age_days: float, today: float, stats_fn) -> float | None:
    stats = stats_fn(vault, str(path), parsed["bare"])
    if stats is None and parsed['used'] is None:
        return None
    importance, used, last_used = stats or (salience_for(classify_type(parsed['bare'])), parsed['used'], '')
    if parsed['used'] is not None:
        used = max(used, parsed['used'])
        last_used = max(last_used, parsed['last_used'] or '')
    touched_age = _days_since(last_used, today)
    effective_age = min(age_days, touched_age) if touched_age is not None else age_days
    return memory_score(importance, used, effective_age)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _exact(path: Path) -> str:
    try:
        return path.read_bytes().decode('utf-8')
    except FileNotFoundError:
        return ''


def dormancy_state(vault: Path, doc: Path) -> dict:
    path = recovery.dormancy_path(vault, doc)
    text = _exact(path)
    if not text:
        return {'status': '状态未知', 'items': {}}
    state = json.loads(text)
    if recovery.committed_target(vault, state['operation'], path).after_text != text:
        raise ValueError('dormancy record changed')
    return state


def dormant_facts(vault: Path) -> dict[str, str]:
    """Map committed B17 receipts, never parse or enumerate archive contents."""
    identities = {}
    if not forget_dir(vault).is_dir() or forget_dir(vault).resolve() != vault.resolve() / forget_dir(vault).relative_to(vault):
        raise ValueError('forget scope unavailable')
    for doc_id, name in CANONICAL_DOCS.items():
        if doc_id == 'index':
            continue
        doc = canonical_dir(vault) / name
        archive = forget_dir(vault) / name
        path = recovery.dormancy_path(vault, doc)
        if archive.is_symlink() or (archive.exists() and not archive.is_file()):
            raise ValueError('invalid forget target')
        if not path.is_file() or not path.stat().st_size:
            if archive.exists() and archive.stat().st_size:
                raise ValueError('unmapped legacy dormancy')
            continue
        state = dormancy_state(vault, doc)
        if state['status'] != 'tracked' or not archive.is_file() or not archive.stat().st_size:
            raise ValueError('incomplete dormancy mapping')
        for identity, item in state['items'].items():
            if item['status'] == 'active':
                continue
            if (item['status'] != 'dormant' or not re.fullmatch('[0-9a-f]{64}', item['fact'])
                    or not re.fullmatch('[0-9a-f]{64}', item['version'])
                    or not re.fullmatch('[0-9a-f]{16}|[0-9a-f]{64}', identity)):
                raise ValueError('invalid dormant identity')
            if identity in identities and identities[identity] != item['fact']:
                raise ValueError('ambiguous dormant version')
            identities[identity] = item['fact']
    return identities


def _identity(doc: Path, line: str) -> str:
    return claim_id_of(line) or _digest(doc.name + '\x1f' + bare_fact_line(line))


def _forget_candidates(vault: Path, stats_fn=None) -> list[tuple[Path, str]]:
    """Scan canonical notes for decay candidates (read-only on the vault).

    ``stats_fn`` defaults to the index-backed ``_index_stats`` (whose
    connection creates/migrates the index database); dry runs pass a
    ``ReadonlyForgetStats`` so the preview writes nothing at all.
    """
    ensure_vault(vault)
    stats_fn = stats_fn or _index_stats
    ctx = canonical_dir(vault)
    now = _now()
    day = now.date().isoformat()
    today = now.timestamp()
    candidates: list[tuple[Path, str]] = []
    blocked = blocked_facts(vault)
    for doc_id, name in CANONICAL_DOCS.items():
        if doc_id == "index":
            continue  # the index is a table of contents, not a fact store
        path = ctx / name
        if write_guard.document_frozen(vault, path) or path.resolve() != vault.resolve() / path.relative_to(vault):
            continue
        rows = doc_lines(read_maybe(path), day=day)
        if not rows:
            continue
        states = dormancy_state(vault, path)['items']
        anchors = {claim_id_of(line) for _, _, line in rows if claim_id_of(line)}
        inactive, retired = recall_exclusions(vault, path, anchors, day)
        identities = Counter(_identity(path, line) for _, _, line in rows)
        occurrences = Counter(bare for _, bare, _ in rows)
        for status, bare, line in rows:
            identity = _identity(path, line)
            previous = states.get(identity, {})
            if (not line.startswith('- ') or identities[identity] != 1 or occurrences[bare] != 1
                    or bare in inactive or identity in retired
                    or not recallable(bare, blocked, day, status=status, raw=line)
                    or previous.get('status') == 'dormant'
                    or (previous.get('version') == _digest(line) and previous.get('protectUntil', '') > day)):
                continue
            parsed = parse_line(line)
            # ｜有效至 marks a historical version, not current truth. It is
            # already excluded from search; decaying it is meaningless.
            if parsed["valid_until"] or is_versioned(line):
                continue
            if PROTECTED_RE.search(parsed["bare"]) or not parsed["written"]:
                continue
            age_days = _days_since(parsed['written'], today)
            if age_days is None or age_days < MIN_AGE_DAYS:
                continue
            score = _line_score(vault, path, parsed, age_days, today, stats_fn)
            if score is None or score >= FORGET_THRESHOLD:
                continue
            candidates.append((path, line))
    return candidates


def _readonly_candidates(vault: Path) -> list[tuple[Path, str]]:
    stats = ReadonlyForgetStats(vault)
    try:
        return _forget_candidates(vault, stats_fn=stats)
    finally:
        stats.close()


def _state_change(vault: Path, doc: Path, state: dict, operation: str) -> Change:
    path = recovery.dormancy_path(vault, doc)
    text = json.dumps({**state, 'operation': operation}, ensure_ascii=False, sort_keys=True) + '\n'
    return Change('rewrite_doc', path, _exact(path), text)


def plan_forget(vault: Path, candidates: list[tuple[Path, str]], *, operation: str = '', now=None) -> ChangeSet:
    now = now or _now()
    operation = operation or 'forget-' + uuid4().hex
    anchor = weekly_anchor(now)
    records = evidence._originals(vault) if candidates else {}
    out_dir = forget_dir(vault)
    changes: list[Change] = []
    by_doc: dict[Path, list[str]] = {}
    for path, line in candidates:
        by_doc.setdefault(path, []).append(line)
    for path, lines in by_doc.items():
        current = _exact(path)
        state = dormancy_state(vault, path)
        target = out_dir / path.name
        if target.resolve() != vault.resolve() / target.relative_to(vault):
            raise ValueError('invalid forget target')
        old = _exact(target)
        if not state['items']:
            state['status'] = '状态未知' if old else 'tracked'
        remaining = []
        moved = []
        for position, raw in enumerate(current.splitlines(keepends=True)):
            line = raw.strip()
            if line not in lines:
                remaining.append(raw)
                continue
            moved.append(line)
            version = _digest(line)
            bare = bare_fact_line(line)
            revision, _reason = evidence.single_evidence(records, bare, version, anchor)
            statement = parse_statement(bare)
            state['items'][_identity(path, line)] = {
                'status': 'dormant', 'reason': 'decay', 'version': version, 'fact': fact_key(bare),
                'subject': _digest(statement.subject) if statement else None,
                'origin': operation, 'position': position, 'anchor': anchor.isoformat(), 'evidence': revision,
                'nextReview': (anchor + dt.timedelta(days=7)).isoformat(),
            }
        if sorted(moved) != sorted(lines):
            raise RuntimeError('ambiguous or stale demotion')
        changes.append(
            Change(
                op="rewrite_doc", doc=path,
                before_text=current,
                after_text=''.join(remaining),
                meta={"kind": "source", "moved": len(lines), "lines": list(lines)},
            )
        )
        separator = '\n' if old and not old.endswith(('\n', '\r')) else ''
        changes.append(
            Change(
                op="rewrite_doc", doc=target,
                before_text=old,
                after_text=old + separator + "\n".join(lines) + "\n",
                meta={"kind": "forget", "moved": len(lines)},
            )
        )
        changes.append(_state_change(vault, path, state, operation))
    return ChangeSet(actor='forgetter', reason='demote', changes=tuple(changes))


def _review_plan(vault: Path, now: dt.datetime, operation: str) -> tuple[tuple[Change, ...], int, int]:
    anchor = weekly_anchor(now)
    day = now.date().isoformat()
    changes = []
    checked = awakened = 0
    records = evidence._originals(vault)
    blocked = blocked_facts(vault)
    states = {canonical_dir(vault) / name: dormancy_state(vault, canonical_dir(vault) / name)
              for doc_id, name in CANONICAL_DOCS.items() if doc_id != 'index'}
    subjects = Counter(item['subject'] for state in states.values() for item in state['items'].values()
                       if item['status'] == 'dormant' and item['subject'])
    for doc, state in states.items():
        if write_guard.document_frozen(vault, doc):
            continue
        groups = {}
        for identity, item in state['items'].items():
            if item['status'] == 'dormant':
                groups.setdefault(item['origin'], {})[identity] = item
        if not groups:
            continue
        if doc.resolve() != vault.resolve() / doc.relative_to(vault) or not doc.is_file():
            raise ValueError('dormancy source unavailable')
        current = after = _exact(doc)
        before_count = checked
        for origin, items in groups.items():
            source = recovery.committed_target(vault, origin, doc)
            lines = source.before_text.splitlines(keepends=True)
            sleeping = {item['position'] for item in items.values()}
            expected = ''.join(raw for number, raw in enumerate(lines) if number not in sleeping)
            if after != expected:
                continue
            inactive, retired = recall_exclusions(vault, doc, set(items), day)
            for identity, item in items.items():
                line = lines[item['position']].strip()
                bare = bare_fact_line(line)
                if _digest(line) != item['version'] or _identity(doc, line) != identity or fact_key(bare) != item['fact']:
                    raise ValueError('dormancy version mismatch')
                revision, _reason = evidence.single_evidence(records, bare, item['version'],
                                                             dt.date.fromisoformat(item['anchor']))
                if revision == item['evidence'] and anchor.isoformat() < item['nextReview']:
                    continue
                _, reason = evidence.single_evidence(records, bare, item['version'], now.date())
                checked += 1
                item.update(evidence=revision, reviewed=day, nextReview=(anchor + dt.timedelta(days=7)).isoformat())
                if (not recallable(bare, blocked, day, raw=line) or bare in inactive or identity in retired
                        or PROTECTED_RE.search(bare)):
                    reason = '未通过时效或争议复核'
                if not reason and (subjects[item['subject']] > 1 or _overlaps(vault, bare, identity, day)):
                    reason = '已有同范围事实'
                item['reviewReason'] = reason
                if not reason:
                    item.update(status='active', protectUntil=(now.date() + dt.timedelta(days=MIN_AGE_DAYS)).isoformat())
                    sleeping.remove(item['position'])
                    awakened += 1
            after = ''.join(raw for number, raw in enumerate(lines) if number not in sleeping)
        if current != after:
            changes.append(Change('rewrite_doc', doc, current, after))
        if checked != before_count:
            changes.append(_state_change(vault, doc, state, operation))
    return tuple(changes), checked, awakened


def _overlaps(vault: Path, bare: str, identity: str, day: str) -> bool:
    statement = parse_statement(bare)
    if not statement:
        return True
    for doc_id, name in CANONICAL_DOCS.items():
        if doc_id == 'index':
            continue
        path = canonical_dir(vault) / name
        if path.resolve() != vault.resolve() / path.relative_to(vault):
            return True
        for status, other, line in doc_lines(_exact(path), day=day):
            if _identity(path, line) == identity or fact_key(other) == fact_key(bare):
                return True
            parsed = parse_statement(other)
            if status == 'active' and parsed and parsed.subject == statement.subject and not parsed.disjoint_scope(statement):
                return True
    return False


def review_dormant(vault: Path, now: dt.datetime) -> dict:
    if not any(recovery.dormancy_path(vault, canonical_dir(vault) / name).is_file()
               for name in CANONICAL_DOCS.values()):
        return {'status': '状态未知'}
    operation = 'forget-' + uuid4().hex
    with vault_mod.file_lock(vault):
        journal.recover(vault)
        changes, checked, awakened = _review_plan(vault, now, operation)
        if changes:
            recovery.apply_dormancy(vault, operation, changes,
                                     lambda: _review_plan(vault, now, operation)[0] == changes)
            record_audit(vault, 'forgetter', 'restore' if awakened else 'forget', 'review', str(awakened),
                         operation=operation, outcome='executed' if awakened else 'unchanged', reason_code='review')
    return {'checked': checked, 'awakened': awakened}


@execution_batch
def _apply_forget(vault: Path, candidates: list[tuple[Path, str]]) -> dict:
    """Lock + journal + atomic writes (``infra.vault.apply``), audit, stamp."""
    try:
        operation = 'forget-' + uuid4().hex
        now = _now()
        with vault_mod.file_lock(vault):
            journal.recover(vault)
            applied = plan_forget(vault, candidates, operation=operation, now=now)
            if applied.changes:
                def valid():
                    return (set(candidates) <= set(_readonly_candidates(vault))
                            and plan_forget(vault, candidates, operation=operation, now=now).changes == applied.changes)
                recovery.apply_dormancy(vault, operation, applied.changes, valid)
    except Exception:
        for name in {path.name for path, _ in candidates}:
            record_audit(vault, "forgetter", "demote", name, operation="demote:" + name,
                         outcome="failed", reason_code="write_failed")
        raise
    moved = 0
    by_doc: dict[str, int] = {}
    for change in applied.changes:
        meta = change.meta or {}
        if meta.get("kind") == "source" and change.before_text != change.after_text:
            moved += int(meta["moved"])
            by_doc[change.doc.name] = int(meta["moved"])
            record_audit(vault, "forgetter", "demote", change.doc.name, str(meta["moved"]),
                         operation=operation, object_key=change.doc.name, reason_code="decay")
    if not moved:
        record_audit(vault, "forgetter", "demote", "", operation="demote:review",
                     outcome="unchanged", reason_code="no_change")
    # A completed apply counts as this week's forgetting run for catch-up
    # purposes, no matter which entry point fired it (CLI, OS cron, dsh plugin).
    try:
        mark_schedule_run(vault, "forget", day=forget_run_day(now))
    except OSError as error:
        error.forget_applied = True
        raise
    return {"moved": moved, "by_doc": by_doc, **({'operation': operation} if moved else {})}


def demote(vault: Path, dry_run: bool = True) -> list[str]:
    ensure_vault(vault)
    # Demotion rewrites canonical notes (it moves lines into 记忆遗忘区), so it
    # is one of the three write paths — but the lock now lives in the ONE
    # executor (infra.vault.apply, batch B): plan here, apply there, and
    # core/tests/test_write_lock.py keeps that shape honest. A dry run writes
    # nothing, takes no lock and reads the index read-only (P3).
    if dry_run:
        candidates = _readonly_candidates(vault)
        print(f"dry-run: {len(candidates)} candidate line(s) would be demoted to 记忆遗忘区/")
        for path, count in Counter(path for path, _line in candidates).items():
            print(f"  {path.name}: {count}")
        return [line for _, line in candidates]
    candidates = _forget_candidates(vault)
    result = _apply_forget(vault, candidates)
    print(f"demoted {result['moved']} line(s) to {forget_dir(vault)} (reversible — nothing was deleted)")
    return [line for _, line in candidates]


def forget_outcome(vault: Path, apply: bool) -> dict:
    """Structured forget result for the core CLI (no fact text, no paths).

    Dry run: candidate counts per note, read-only index access. Apply: the
    same write path as ``demote(dry_run=False)``. ``moved`` 0 on apply means
    nothing was due; the weekly stamp is still written, as demote always did.
    """
    ensure_vault(vault)
    if not apply:
        candidates = _readonly_candidates(vault)
        by_doc: dict[str, int] = {}
        for path, _line in candidates:
            by_doc[path.name] = by_doc.get(path.name, 0) + 1
        return {"dry_run": True, "candidates": len(candidates), "by_doc": by_doc,
                "index": index_state(vault)}
    candidates = _forget_candidates(vault)
    result = _apply_forget(vault, candidates)
    return {"dry_run": False, "candidates": len(candidates), **result}
