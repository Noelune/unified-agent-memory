"""Conservative rules for two independently sourced statements.

Only explicit, current qualifiers are proof. A similar sentence, a write
stamp, a recommendation or the order of submissions is never such proof.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

_PENDING_PREFIX = re.compile(
    r'^(?:[【\[（(](?:待证|待核实|待确认|低置信度?|置信度[：:]低|证据不足|未核实|推测|low(?:[ -]confidence)?|confidence\s*[:=]\s*low)[】\]）)]'
    r'|(?:待证|低置信度?|证据不足|未核实|推测|猜测|不确定|low confidence)\s*[:：])\s*', re.I)
_UNCERTAIN = re.compile(r'^(?:可能|疑似|据说|也许|尚未确认|未经证实|不确定|猜测|推测|perhaps\b|maybe\b)'
                        r'|可能是|尚未核实|有待核实|证据不足|[（(](?:待确认|待证|未核实|低置信度?|推测)[）)]$', re.I)


def candidate_fact(text: str) -> tuple[str, bool]:
    value = text.strip()
    clean = _PENDING_PREFIX.sub('', value).strip()
    return clean or value, clean != value or bool(_UNCERTAIN.search(value))


_STATEMENT = re.compile(
    r'【(?P<scope>全局|(?:项目|环境)[：:][\w.-]+)】\s*'
    r'(?P<subject>[\w .-]+?)(?:（(?P<mode>单值|多值)）)?\s*'
    r'(?:改为|更正为|为|[：:])\s*(?P<value>[^\s，；（）]+)\s*'
    r'（自(?P<start>\d{4}-\d{2}-\d{2})起(?:至(?P<end>\d{4}-\d{2}-\d{2})止)?）'
)


@dataclass(frozen=True)
class Statement:
    subject: str
    scope: str
    mode: str
    value: str
    start: dt.date
    end: dt.date

    def current(self, day: dt.date) -> bool:
        return self.start <= day <= self.end

    def disjoint_scope(self, other: Statement) -> bool:
        return self.scope != other.scope and self.scope.partition('：')[0] == other.scope.partition('：')[0]


def parse_statement(text: str) -> Statement | None:
    match = _STATEMENT.fullmatch(text)
    if not match:
        return None
    try:
        start = dt.date.fromisoformat(match['start'])
        end = dt.date.fromisoformat(match['end']) if match['end'] else dt.date.max
    except ValueError:
        return None
    subject = match['subject'].strip()
    if not subject or end < start:
        return None
    mode = match['mode'] or ''
    if not mode and subject.endswith(('端口', '默认模型', '默认语言', '默认路径')):
        mode = '单值'
    return Statement(subject, match['scope'].replace(':', '：'), mode, match['value'], start, end)


@dataclass(frozen=True)
class Evidence:
    statement: Statement | None
    located: bool
    originals: frozenset[str]
    observations: frozenset[str]
    withdrawals: frozenset[str]

    def score(self, day: dt.date) -> int:
        source = 40 if self.originals else 25 if self.located else 0
        scope = 20 if self.statement else 0
        validity = 20 if self.statement and self.statement.current(day) else 0
        verified = 20 if self.originals and self.observations - self.originals else 10 if self.originals else 0
        return source + scope + validity + verified


@dataclass(frozen=True)
class Verdict:
    choice: str
    reason: str
    new_score: int
    old_score: int


def _relationship(new: Statement, old: Statement) -> str:
    if new.subject != old.subject:
        return '不同主语或属性'
    if new.scope != old.scope:
        if new.disjoint_scope(old):
            return '范围不同'
        return '范围可能重叠'
    if new.mode == old.mode == '多值':
        return '允许多值'
    if new.mode == old.mode == '单值' and new.value != old.value:
        return '互斥'
    return '无法证明单值互斥'


def rule(new: Evidence, old: Evidence, day: dt.date, *, correction: bool,
         blocked: str = '') -> Verdict:
    """Require both statements to apply now; never turn successive eras into coexistence."""
    incoming, prior = new.statement, old.statement
    new_score, old_score = new.score(day), old.score(day)

    def result(reason: str, choice: str = '暂缓') -> Verdict:
        return Verdict(choice, reason, new_score, old_score)

    if blocked or not new.located or not old.located:
        return result(blocked or '原稿或活动旧行无法唯一核回')
    if not incoming or not prior:
        return result('主语、范围或有效期不明确')
    if not incoming.current(day) or not prior.current(day):
        return result('有效期不同时覆盖当前日期')
    relation = _relationship(incoming, prior)
    if relation in ('范围不同', '允许多值', '不同主语或属性'):
        if min(new_score, old_score) >= 90 and not (old.withdrawals or new.withdrawals):
            return result(relation + '，双方原件可核', '并存')
        return result(relation + '，双侧证据不足')
    if relation != '互斥':
        return result(relation)
    if new.withdrawals:
        if old_score >= 90 and not (old.withdrawals or new.observations or correction):
            return result('同主语同范围同时效，新稿已明确撤回，旧值仍有效', '保留旧')
        return result('撤回证据有争议')
    if incoming.start <= prior.start or old.observations:
        return result('生效顺序不明或存在同级反证')
    independent = new.observations - new.originals - old.originals - old.withdrawals
    if new_score == 100 and old_score >= 90 and independent and (correction or old.withdrawals):
        basis = '明确更正' if correction else '旧值撤回'
        return result(f'同主语同范围同时效，单值互斥，{basis}且独立实测通过', '用新')
    missing = []
    if not new.originals:
        missing.append('新方原件')
    if not old.originals:
        missing.append('旧方原件')
    if not independent:
        missing.append('独立实测')
    if not correction and not old.withdrawals:
        missing.append('明确更正或旧值撤回')
    return result('单值互斥，缺' + '、'.join(missing))
