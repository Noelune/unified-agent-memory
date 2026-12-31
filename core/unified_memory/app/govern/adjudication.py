"""Event-driven adjudication with two bounded reviews of unresolved evidence."""
from __future__ import annotations

from ...infra.store.audit import execution_batch

import datetime as dt
import hashlib
import json
from pathlib import Path

from ...domain.adjudication import Verdict
from ...domain.conflict import entry_key
from ...infra.lock import file_lock
from ...infra.store import record_audit
from ...infra.vault import atomic_write, read_maybe
from ..lifecycle import progress
from . import decide, decision_tx, evidence, queue, source_tx
from .evidence import Case, Snapshot, inspect_case, still_current
from .promote import _refresh_index, promote
from .review import _Sink, _adjudicated_facts, _verdict
from .queue import quarantine_path, read_conflicts
from ..lifecycle import tasks


_REVIEWS = (24 * 3600, 7 * 24 * 3600)


def _wake(state: dict, version: str, now: float) -> tuple[str, int]:
    if not state:
        return '新冲突', 0
    elapsed = now - state['first']
    stage = max(state['stage'], sum(elapsed >= deadline for deadline in _REVIEWS))
    if state['version'] != version:
        return '新证据', stage
    if stage > state['stage']:
        return ('24h复审' if stage == 1 else '7d复审'), stage
    return '', stage


def _transactions(vault: Path):
    folder = decision_tx.record_path(vault, '').parent
    for path in sorted(folder.glob('*.json')):
        tx = decision_tx.load_decision(vault, path.stem)
        if tx and decision_tx.recovery_version(tx):
            yield tx


def _candidates(vault: Path, now: dt.datetime):
    entries = read_conflicts(vault)
    if not entries:
        return
    snapshot = Snapshot(vault, entries)
    for entry in entries:
        key = entry_key(entry)
        if decision_tx.load_decision(vault, key):
            continue
        state = json.loads(read_maybe(quarantine_path(vault, key)) or '{}')
        case = inspect_case(vault, entry, snapshot, now.date())
        trigger, stage = _wake(state, case.version, now.timestamp())
        if trigger:
            yield entry, case, trigger, {'first': state.get('first', now.timestamp()),
                                        'stage': stage, 'version': case.version}


def _fact_candidates(vault: Path, day: dt.date):
    pending = list(queue.pending_facts(vault))
    if not pending:
        return
    records = evidence._originals(vault)
    disputed = {queue.fact_key(fact) for fact in queue.disputed_facts(vault)}
    for state in pending:
        if state['key'] in disputed:
            continue
        witness = evidence.fact_witness(vault, state, records, day)
        if witness and state['version'] != witness[0]:
            yield state, witness


def _review_fact(vault: Path, state: dict, witness: tuple, day: dt.date) -> dict:
    version, reason, fact, source = witness
    key = state['key']
    if not reason:
        kind, entry = _verdict(vault, fact, source, _adjudicated_facts(vault), {},
                               sink=_Sink(vault, dry_run=True, automatic=True))
        if kind not in ('pending', 'duplicate', 'settled'):
            reason = '与现有事实不一致，需核对双方证据'
        elif kind == 'pending':
            if not record_audit(vault, 'adjudicator', 'fact:verified', key, '原件及独立实测通过',
                                operation='fact:' + key, object_key=key, event_key='verify:' + key + ':' + version,
                                outcome='verified', reason_code='decision'):
                raise OSError('fact verification audit was not persisted')
            if evidence.fact_witness(vault, state, evidence._originals(vault), day) != witness:
                raise RuntimeError('fact evidence changed before commit')
            if not promote(vault, [entry], locked=True, verified_fact=key):
                raise OSError('verified fact was not committed')
    status = 'held' if reason else 'settled'
    queue.save_fact(vault, {**state, 'version': version, 'reason': reason or '复核完成', 'status': status}, 'review')
    return progress.task(vault, 'fact-review', key, version, status)


def adjudication_due(vault: Path, now: dt.datetime) -> bool:
    """Read-only, including on a brand new vault. Never runs recovery or marks a review."""
    return (any(_transactions(vault)) or next(_candidates(vault, now), None) is not None
            or next(_fact_candidates(vault, now.date()), None) is not None)


def _defer(vault: Path, key: str, state: dict, verdict: Verdict, detail: str) -> None:
    state.update(reason=verdict.reason, new_score=verdict.new_score, old_score=verdict.old_score,
                 next_review=(state['first'] + _REVIEWS[state['stage']]
                              if state['stage'] < len(_REVIEWS) else None))
    confirmed = record_audit(vault, 'adjudicator', 'decide:暂缓', key, detail, operation='decide:' + key,
                             event_key='defer:' + key + ':' + detail, outcome='deferred', reason_code='postponed')
    if not confirmed or not decision_tx.audit_logged(vault, '暂缓', detail):
        raise OSError('quarantine audit was not persisted')
    atomic_write(quarantine_path(vault, key), json.dumps(state, ensure_ascii=False) + '\n')


def _commit(vault: Path, entry: dict, choice: str, why: str, verification: dict) -> None:
    result = decide.decide_locked(vault, entry, choice, why, verification)
    if not result['ok']:
        raise RuntimeError(result['reason'])


def _review(vault: Path, now: dt.datetime, entry: dict, case: Case, trigger: str, state: dict) -> str:
    key = entry_key(entry)
    verdict = case.assess(now.date())
    detail = (f'{trigger}，{verdict.reason}；置信度新={verdict.new_score}，旧={verdict.old_score}；'
              f'结果={verdict.choice}；{key[:32]}@{case.version[:16]}')
    if verdict.choice == '暂缓':
        # Unattended autonomy policy: after the final scheduled review the
        # conflict must not wait for a human forever. A future-effective new
        # value still waits for its effective date; otherwise keep the old
        # value for a contested correction and coexist for an ambiguous one,
        # recording the automatic ruling in the decision log.
        if state.get('stage', 0) >= len(_REVIEWS) and not (case.new.statement
                and case.new.statement.start and case.new.statement.start > now.date()):
            choice = '并存' if any(token in verdict.reason
                for token in ('范围', '主语', '有效期', '不明确')) else '保留旧'
            detail = detail.replace(f'结果={verdict.choice}', f'结果={choice}（7天复审后自动）')
            # The still_current() guard compares the verdict it saw; a fallback
            # ruling deliberately overrides that verdict. The case was inspected
            # under this same lock, so no separate verification receipt is needed.
            verification = None
            _commit(vault, entry, choice, detail, verification)
            return choice
        _defer(vault, key, state, verdict, detail)
    else:
        verification = {'version': case.version, 'receipts': case.receipts, 'day': now.date().isoformat(),
                        'old_from': case.old.statement.start.isoformat(),
                        'new_from': case.new.statement.start.isoformat()}
        _commit(vault, entry, verdict.choice, detail, verification)
    return verdict.choice


def _resume(vault: Path, tx: dict, day: dt.date) -> bool:
    """After a write, finish its projections even when no queue row remains."""
    if tx['stage'] == 'prepared':
        if tx['kind'] == 'record-only':
            committed = decision_tx.adjudication_logged(
                vault, tx['entry'], tx['choice'], transaction_id=tx['transaction_id'])
        else:
            text = read_maybe(vault / tx['note_rel'])
            committed = hashlib.sha256(text.encode()).hexdigest() == tx['after_sha']
        if not committed and not still_current(vault, tx, day):
            decision_tx.preserve_stale(vault, tx)
            return False
    if tx['stage'] not in ('dequeued', 'archived'):
        if not evidence.receipt_current(vault, tx):
            raise RuntimeError('decision source or receipts changed during recovery')
        if tx['kind'] != 'record-only' and tx['stage'] != 'prepared':
            actual = hashlib.sha256(read_maybe(vault / tx['note_rel']).encode()).hexdigest()
            if actual != tx['after_sha']:
                raise RuntimeError('decision note changed during recovery')
    _commit(vault, tx['entry'], tx['choice'], tx['why'], tx['verification'])
    return True


@execution_batch
def consume_conflicts(vault: Path, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now()
    counts = dict.fromkeys(('用新', '并存', '保留旧', '暂缓'), 0)
    receipts = []
    fact_reviews = []

    def record(entry: dict, version: str, choice: str) -> None:
        status = 'held' if choice == '暂缓' else 'settled'
        receipt = progress.task(vault, 'adjudicate', entry_key(entry), version, status)
        receipts.append({**receipt, 'choice': choice})
        counts[choice] += 1

    with file_lock(vault):
        pending = list(_transactions(vault))
        if pending or read_conflicts(vault):
            if any(item.get('action') == 'failed' for item in source_tx.recover_pending(vault)):
                raise RuntimeError('conflict source recovery failed')
            for tx in pending:
                version = decision_tx.recovery_version(tx)
                try:
                    completed = _resume(vault, tx, now.date())
                except Exception:
                    payload = tasks.wake_payload(vault, tx['key'], version, tx['stage'])
                    tasks.wake_failure(vault, 'adjudicate', payload, now.timestamp())
                    raise
                tasks.settle_wakes(vault, 'adjudicate', now=now.timestamp(), target=tx['key'], version=version, stale=not completed)
                if completed:
                    record(tx['entry'], tx['verification']['version'], tx['choice'])
            for entry, case, trigger, state in _candidates(vault, now):
                key = entry_key(entry)
                try:
                    choice = _review(vault, now, entry, case, trigger, state)
                except Exception:
                    tasks.wake_failure(vault, 'adjudicate', tasks.wake_payload(vault, key, case.version, 'review'), now.timestamp())
                    raise
                tasks.retire_sources(vault, 'adjudicate', {key}, version=case.version)
                tasks.settle_wakes(vault, 'adjudicate', now=now.timestamp(), target=key, version=case.version)
                record(entry, case.version, choice)
        for state, witness in _fact_candidates(vault, now.date()):
            fact_reviews.append(_review_fact(vault, state, witness, now.date()))
    if counts['用新'] or counts['并存'] or any(item['status'] == 'settled' for item in fact_reviews):
        _refresh_index(vault)
    checked = len(receipts) + len(fact_reviews)
    return {'status': 'ran' if checked else 'skipped', 'checked': checked, 'tasks': receipts,
            'fact_reviews': fact_reviews, **counts}
