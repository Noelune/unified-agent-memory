"""Read the two sides and the vault's non-indexed, trusted evidence feed.

Each source has one Markdown file in 情境信息/裁决证据. Only exact bullet
receipts count: 原件：<fact>, 实测：<fact>, 撤回：<fact>, or 更正：<old> → <new>.
Inbox prose, queue extras and advice cannot declare their own confidence.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from ...domain.adjudication import Evidence, Verdict, candidate_fact, parse_statement, rule
from ...domain.markdown import fact_lines, parse_stamp, redact
from ...domain.policy import NON_SUBMISSION_FILES
from ...infra.vault import indexed_files, read_maybe, situation_dir
from ..maintain.conflict_scan import SCAN_SOURCE
from . import decision_tx, source_tx
from .oldfact import locate_facts, normalize_fact, resolve_note_clue, resolve_target
from .queue import fact_key, find_conflict


def _originals(vault: Path) -> dict[tuple[str, str], set[str]]:
    folder = situation_dir(vault) / '裁决证据'
    records = defaultdict(set)
    if folder.is_symlink() or not folder.resolve().is_relative_to(vault.resolve()):
        return records
    for path in sorted(folder.glob('*.md')):
        if path.is_symlink() or not path.is_file():
            continue
        lines = {line.strip()[2:].strip() for line in read_maybe(path).splitlines()
                 if line.strip().startswith('- ')}
        sources = {line.split('：', 1)[1].strip() for line in lines if line.startswith(('来源：', '证据来源：'))}
        versions = {line.partition('：')[2].strip() for line in lines if line.startswith('来源版本：')}
        if len(sources) > 1 or len(versions) > 1 or '' in sources or '' in versions:
            continue
        source = next(iter(sources), path.stem).removesuffix('.md').casefold()
        identity = hashlib.sha256(source.encode()).hexdigest()
        version = next(iter(versions), '')
        for line in lines:
            if line.startswith(('原件：', '实测：', '撤回：', '更正：')):
                records[line, version].add(identity)
    return records


class Snapshot:
    """One read pass for wake checks. A write always gets a fresh single-case snapshot."""

    def __init__(self, vault: Path, entries: list[dict]):
        paths = indexed_files(vault)
        self.supported = {path.resolve() for path in paths}
        texts = {normalize_fact(entry.get(side, '')) for entry in entries for side in ('新', '旧')}
        self.locations = locate_facts(paths, texts)
        self.records = _originals(vault)


def _source(vault: Path, name: str, new: str) -> tuple[bool, str]:
    if not name.endswith('.md') or name != Path(name).name or name in NON_SUBMISSION_FILES:
        return False, ''
    path = source_tx.inbox_path(vault, name)
    if path.is_symlink() or not path.resolve().is_relative_to(vault.resolve()) or not path.is_file():
        return False, ''
    raw = path.read_bytes()
    lines = fact_lines(raw.decode('utf-8'))
    return any(candidate_fact(line)[0] == new for line in lines) and redact(new) == new, hashlib.sha256(raw).hexdigest()


def _receipts(records: dict, line: str, version: str) -> frozenset[str]:
    return frozenset(records.get((line, ''), ())).union(records.get((line, version), ()))


def _side(records: dict, text: str, located: bool, version: str, revisions=()) -> Evidence:
    return Evidence(
        parse_statement(text), located,
        _receipts(records, '原件：' + text, version).union(revisions),
        _receipts(records, '实测：' + text, version),
        _receipts(records, '撤回：' + text, version),
    )


def single_evidence(records: dict, fact: str, version: str, day: dt.date) -> tuple[str, str]:
    side = _side(records, fact, True, version)
    current = bool(side.statement and side.statement.current(day))
    inputs = (fact, version, current, sorted(side.originals), sorted(side.observations), sorted(side.withdrawals))
    revision = hashlib.sha256(repr(inputs).encode()).hexdigest()
    if side.withdrawals:
        return revision, '存在撤回回执'
    if not current:
        return revision, '缺明确范围或当前有效期'
    if not side.originals:
        return revision, '缺原件'
    if side.score(day) != 100:
        return revision, '缺独立实测'
    return revision, ''


def fact_witness(vault: Path, state: dict, records: dict, day: dt.date):
    witnesses = []
    for source, version in sorted(state['sources'].items()):
        if not source.endswith('.md') or source != Path(source).name or source in NON_SUBMISSION_FILES:
            continue
        path = source_tx.inbox_path(vault, source)
        if path.is_symlink() or not path.resolve().is_relative_to(vault.resolve()) or not path.is_file():
            continue
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != version:
            continue
        for line in fact_lines(raw.decode('utf-8')):
            fact = candidate_fact(line)[0]
            if fact_key(fact) != state['key'] or redact(fact) != fact:
                continue
            revision, reason = single_evidence(records, fact, version, day)
            witnesses.append((revision, reason, fact, source))
            break
    if not witnesses:
        return None
    revision = hashlib.sha256(repr(witnesses).encode()).hexdigest()
    _, reason, fact, source = min(witnesses, key=lambda item: (item[1] != '存在撤回回执', bool(item[1])))
    return revision, reason, fact, source


@dataclass(frozen=True)
class Case:
    new: Evidence
    old: Evidence
    correction: bool
    blocked: str
    version: str
    receipts: str

    def assess(self, day: dt.date) -> Verdict:
        return rule(self.new, self.old, day, correction=self.correction, blocked=self.blocked)


def _valid_location(vault: Path, entry: dict, old: dict, new: dict, day: dt.date, supported: set[Path]) -> str:
    if old['status'] != 'unique':
        return '活动旧行缺失、已退役或不唯一'
    target = resolve_target(vault, entry).resolve()
    clue = entry.get('跨文档')
    expected = resolve_note_clue(vault, clue) if clue else target
    if old['path'].resolve() != expected or target not in supported:
        return '旧行移位或目标不可核'
    for side, location in (('旧', old), ('新', new)):
        until = parse_stamp(location['line'])[2]
        if until and until <= day.isoformat():
            return f'{side}行已经过期'
    if new['status'] in ('ambiguous', 'retired'):
        return '新行多处匹配或已退役'
    if new['status'] == 'unique' and new['path'].resolve() != target:
        return '新行不在指定目标'
    if entry.get('来源') == SCAN_SOURCE and new['status'] != 'unique':
        return '扫描的新行已经移位'
    return ''


def _receipt_version(records: dict, new: str, old: str, digest: str) -> str:
    lines = [kind + fact for fact in (new, old) for kind in ('原件：', '实测：', '撤回：')]
    lines.append(f'更正：{old} → {new}')
    inputs = [(line, sorted(_receipts(records, line, digest))) for line in lines]
    return hashlib.sha256(repr((digest, inputs)).encode()).hexdigest()


def receipt_current(vault: Path, tx: dict) -> bool:
    entry = tx['entry']
    new, old = (normalize_fact(entry.get(side, '')) for side in ('新', '旧'))
    _, digest = _source(vault, entry.get('来源', ''), new)
    if digest != (tx.get('source_sha') or ''):
        return False
    expected = tx['verification'].get('receipts')
    return not expected or _receipt_version(_originals(vault), new, old, digest) == expected


def inspect_case(vault: Path, entry: dict, snapshot: Snapshot, day: dt.date) -> Case:
    new, old = (normalize_fact(entry.get(side, '')) for side in ('新', '旧'))
    incoming, prior = snapshot.locations[new], snapshot.locations[old]
    records = snapshot.records
    blocked = _valid_location(vault, entry, prior, incoming, day, snapshot.supported)
    source = entry.get('来源', '')
    found, digest = _source(vault, source, new)
    if source == SCAN_SOURCE:
        found = incoming['status'] == 'unique'
    if new != entry.get('新') or new == old:
        blocked = '新值格式不明确或值相同'
    revisions = _receipts(records, f'更正：{old} → {new}', digest)
    left = _side(records, new, found, digest, revisions)
    right = _side(records, old, prior['status'] == 'unique', digest)
    if incoming['status'] == 'unique' and left.withdrawals:
        blocked = '撤回的新值已在正文，不能只记保旧'
    inputs = [decision_tx.entry_snapshot(entry), digest, blocked, sorted(revisions)]
    for side, location in ((left, incoming), (right, prior)):
        path = location['path']
        inputs.extend([location['status'], path.relative_to(vault).as_posix() if path else '', location['line'],
                       bool(side.statement and side.statement.current(day)),
                       sorted(side.originals), sorted(side.observations), sorted(side.withdrawals)])
    version = hashlib.sha256(repr(inputs).encode()).hexdigest()
    return Case(left, right, bool(revisions), blocked, version, _receipt_version(records, new, old, digest))


def still_current(vault: Path, tx: dict, day: dt.date) -> bool:
    entry = find_conflict(vault, tx['key'])
    if not entry:
        return False
    case = inspect_case(vault, entry, Snapshot(vault, [entry]), day)
    verification = tx['verification']
    if case.version != verification['version']:
        return False
    return case.assess(day).choice == tx['choice'] or (
        verification.get('fallback') is True and tx['choice'] == '保留旧'
    )
