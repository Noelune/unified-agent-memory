# -*- coding: utf-8 -*-
"""queue — the vault half of conflict handling (B5.4 split).

The pending queue (``情境信息/事实冲突待裁决.md``) is written by TWO runtimes in
two different shapes, and this module reads both:

  core     ``- [ ] 冲突 {"新":"…","旧":"…","来源":"…","目标":"…"}``
           One line per conflict; written by `append_conflict`, trivially
           machine-readable.

  Hermes   ``## 2026-10-19 03:01 冲突 #20261019030125-1``
           ``- 状态：[待裁决]``
           ``- 新提交：…``
           ``- 来源：…``
           ``- 既有：…``
           ``- 所在：…``
           A human-readable block. This is the shape a *person* writes and the
           shape the user's own vault actually contained.

`read_conflicts` used to accept only the first. On a real vault holding one
pending conflict in the block shape it returned `[]`, so `adjudicate` printed
"no pending conflicts" and the panel reported an empty queue while the conflict
sat in plain sight. An empty parse is not an empty queue: it is a reader that
matched nothing, and it must never be reported as "there is nothing to decide".

What a conflict *is* (similarity, subjects, rendering) lives in
``domain/conflict.py``; this module only moves that decision in and out of the
vault, which is why it is the only place that knows the file names.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from ...domain.conflict import (
    ADVICE_CHOICE,
    ADVICE_WHY,
    _ADVICE_LINE,
    _parse_inline_conflict,
    _signature,
    entry_key,
)
from ...domain.markdown import collapse_whitespace
from ...domain.facts import _comparable
from ...domain.policy import ADJUDICATED_FILE, CONFLICT_FILE, fact_key
from ...infra.conflicts import inventory_receipts
from ...infra import write_guard
from ...infra.conflicts import disputed_facts, fact_path, fact_state, pending_facts, quarantine_path, read_conflicts
from ...infra.lock import file_lock
from ...infra.store import record_audit
from ...infra.vault import atomic_write, read_maybe, situation_dir


def _conflict_fields(
    new_fact: str,
    existing_line: str,
    source: str,
    target_file: str,
    cross_doc: str,
    extra: dict | None,
) -> dict:
    """One queue entry's field dict (the JSON shape the readers accept)."""
    fields = {
        "新": new_fact,
        "旧": existing_line,
        "来源": source,
        "at": time.strftime("%Y-%m-%d %H:%M"),
    }
    if target_file:
        fields["目标"] = target_file
    if cross_doc:
        fields["跨文档"] = cross_doc
    if extra:
        fields.update(extra)
    return fields


def _write_conflict_entry(vault: Path, fields: dict) -> None:
    """Append one deduplicated entry; caller holds the vault file_lock."""
    write_guard.check(vault, "conflicts")
    path = situation_dir(vault) / CONFLICT_FILE
    if not path.exists():
        atomic_write(
            path,
            "# 事实冲突待裁决\n\n"
            "> 新提交事实与 canonical 既有行高度相似但值不同。裁决命令：\n"
            "> \"python -m unified_memory.promoter adjudicate\"（交互式）。\n\n",
        )
    wanted = _signature(fields)
    for existing in read_conflicts(vault):
        if _signature(existing) != wanted:
            continue
        updates = {name: fields[name] for name in ('证据', '溯源')
                   if fields.get(name) and str(fields[name]) != existing.get(name)}
        if updates and existing['format'] != 'block':
            _update_inline(path, read_maybe(path).splitlines(), wanted, updates)
        return
    entry = "- [ ] 冲突 " + json.dumps(fields, ensure_ascii=False, separators=(",", ":")) + "\n"
    current = read_maybe(path)
    if not current.endswith("\n"):
        current += "\n"
    atomic_write(path, current + entry)


def append_conflict(
    vault: Path,
    new_fact: str,
    existing_line: str,
    source: str,
    target_file: str = "",
    cross_doc: str = "",
    extra: dict | None = None,
    locked: bool = False,
) -> None:
    """Queue one conflict; never touches canonical notes.

    Always writes the single-line JSON shape: it is unambiguous for a machine
    to read back, and both shapes are read, so there is nothing to gain from
    emitting the human one. Duplicate suppression compares `_signature`, not
    dict equality — dict equality would stop matching the moment a reader adds
    bookkeeping keys, and the queue would grow a copy per pass.

    ``cross_doc`` names the note that already holds the contradicting value
    when the hit came from a document other than the fact's classification
    target (batch A): the old line was invisible to the target-note-only
    comparison, so without the field the queue showed a conflict whose "旧"
    side could not be located by a reader.

    ``extra`` merges verbatim into the JSON entry (P1-3 propagation carries
    its marker + supersession record this way). Unknown keys are inert: both
    queue readers keep them, both renderers ignore them. ``locked=True`` is
    for callers already holding the vault file_lock (the lock is not
    reentrant) — the same pattern record_advice/remove_conflict use.
    """
    if not locked:
        with file_lock(vault):
            append_conflict(
                vault, new_fact, existing_line, source,
                target_file=target_file, cross_doc=cross_doc,
                extra=extra, locked=True,
            )
        return
    _write_conflict_entry(vault, _conflict_fields(
        new_fact, existing_line, source, target_file, cross_doc, extra,
    ))


def record_advice(
    vault: Path, entry: dict, choice: str, why: str, *, locked: bool = False
) -> bool:
    """Attach an agent's recommendation to a still-pending conflict.

    Exists for the case the whole feature is built around: an agent reads both
    sides, cannot honestly tell which one is true, and stops. Leaving the person
    with the same two undifferentiated lines is what made the queue unreadable,
    so the recommendation and its reason travel WITH the entry — the panel can
    then show "Agent 建议共存，因为…" above the buttons instead of asking a
    question the reader has no way to answer.

    Rewrites the entry in place; returns False when the entry is gone (someone
    else ruled while the advice was being composed, which is not an error).
    """
    if not locked:
        with file_lock(vault):
            return record_advice(vault, entry, choice, why, locked=True)
    path = situation_dir(vault) / CONFLICT_FILE
    lines = read_maybe(path).splitlines()
    note = collapse_whitespace(why)
    wanted = _signature(entry)

    if entry.get("format") == "block":
        heading = str(entry.get("heading", "")).strip()
        if not heading:
            return False
        start = next((n for n, line in enumerate(lines) if line.strip() == heading), None)
        if start is None:
            return False
        end = len(lines)
        for n in range(start + 1, len(lines)):
            if lines[n].strip().startswith("## "):
                end = n
                break
        body = [line for line in lines[start + 1: end] if not _ADVICE_LINE.match(line.strip())]
        while body and not body[-1].strip():
            body.pop()
        body.extend([f"- 建议：{choice}", f"- 解释：{note}"])
        atomic_write(path, "\n".join(lines[: start + 1] + body + lines[end:]) + "\n")
        return True

    return _update_inline(path, lines, wanted, {ADVICE_CHOICE: choice, ADVICE_WHY: note})


def _update_inline(path: Path, lines: list[str], wanted: tuple, updates: dict) -> bool:
    for n, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("- [ ] 冲突"):
            continue
        parsed = _parse_inline_conflict(stripped)
        if not parsed or _signature(parsed) != wanted:
            continue
        fields = {k: v for k, v in parsed.items() if k != "format"}
        fields.update(updates)
        # Rewritten as the JSON shape whichever shape it arrived in: the reader
        # accepts both, and string surgery on the legacy `｜k：v｜` form would
        # have to guess where one value ends.
        lines[n] = "- [ ] 冲突 " + json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
        atomic_write(path, "\n".join(lines) + "\n")
        return True
    return False


def find_conflict(vault: Path, key: str) -> dict | None:
    """Look one entry up by `entry_key`. Returns None when it is gone."""
    wanted = str(key or "").strip()
    if not wanted:
        return None
    for entry in read_conflicts(vault):
        if entry_key(entry) == wanted:
            return entry
    return None


def inventory_groups(vault: Path) -> tuple[set[str] | None, set[str] | None]:
    if not situation_dir(vault).is_dir():
        return None, None
    isolated, quarantines = inventory_receipts(vault)
    disputed = set()
    matched = set()
    try:
        if not (situation_dir(vault) / CONFLICT_FILE).is_file():
            raise ValueError('conflict queue unavailable')
        for entry in read_conflicts(vault, strict=True):
            sides = [entry.get(side) for side in ('新', '旧')]
            if any(not isinstance(side, str) or not _comparable(side) for side in sides):
                raise ValueError('unmapped conflict side')
            identities = {fact_key(_comparable(side)) for side in sides}
            receipt = quarantine_path(vault, entry_key(entry))
            if receipt in quarantines:
                isolated.update(identities)
                matched.add(receipt)
            else:
                disputed.update(identities)
    except (OSError, ValueError, TypeError, KeyError):
        return (None if quarantines else isolated), None
    if matched != quarantines:
        return None, None
    return isolated, disputed - isolated


def save_fact(vault: Path, state: dict, event: str) -> None:
    key = state['key']
    held = state['status'] == 'held'
    if not record_audit(vault, 'adjudicator', 'fact:' + event, key, state['reason'],
                        operation='fact:' + key, object_key=key,
                        event_key=f"fact:{key}:{event}:{state['version']}",
                        outcome='deferred' if held else 'verified', reason_code='postponed' if held else 'decision'):
        raise OSError('pending fact audit was not persisted')
    atomic_write(fact_path(vault, key), json.dumps(state, ensure_ascii=False, sort_keys=True) + '\n')


def hold_fact(vault: Path, fact: str, source: str, fingerprint: str, *, locked: bool = False) -> None:
    if not locked:
        with file_lock(vault):
            hold_fact(vault, fact, source, fingerprint, locked=True)
        return
    key = fact_key(fact)
    state = fact_state(vault, key)
    sources = state.get('sources', {})
    if sources.get(source) == fingerprint:
        return
    sources[source] = fingerprint
    save_fact(vault, {'kind': 'pending-fact', 'key': key, 'status': 'held', 'sources': sources,
                      'version': fingerprint, 'reason': '待证：缺原件或独立实测'}, 'hold')


def settle_linked_fact(vault: Path, tx: dict) -> None:
    if not tx.get('verification'):
        return
    entry = tx['entry']
    state = fact_state(vault, fact_key(entry['新']))
    if state.get('status') == 'held' and state['sources'].get(entry.get('来源')) == tx.get('source_sha'):
        save_fact(vault, {**state, 'status': 'settled', 'reason': '关联案件已裁决',
                          'version': tx['verification']['version']}, 'linked')


def _drop_block(lines: list[str], heading: str) -> list[str]:
    """Remove one `## … 冲突 #…` block, and the `---` rule that set it apart."""
    if not heading:
        return lines
    out: list[str] = []
    skipping = False
    for line in lines:
        if not skipping and line.strip() == heading:
            skipping = True
            # The block was introduced by a horizontal rule. Leaving the rule
            # behind turns a file of resolved conflicts into a run of empty
            # separators, which reads as corruption rather than as a clean file.
            if out and out[-1].strip() == "":
                out.pop()
            if out and out[-1].strip() == "---":
                out.pop()
            continue
        if skipping:
            if line.strip().startswith("## "):
                skipping = False
                out.append(line)
            continue
        out.append(line)
    return out


def remove_conflict(vault: Path, entry: dict, *, locked: bool = False) -> None:
    if not locked:
        with file_lock(vault):
            remove_conflict(vault, entry, locked=True)
        return
    path = situation_dir(vault) / CONFLICT_FILE
    lines = read_maybe(path).splitlines()

    if entry.get("format") == "block":
        kept = _drop_block(lines, str(entry.get("heading", "")))
        atomic_write(path, "\n".join(kept) + ("\n" if kept else ""))
        quarantine_path(vault, entry_key(entry)).unlink(missing_ok=True)
        return

    kept = []
    removed = False
    wanted = _signature(entry)
    for line in lines:
        if not removed and line.strip().startswith("- [ ] 冲突"):
            body = line.strip()[len("- [ ] 冲突"):].strip()
            try:
                parsed = json.loads(body) if body.startswith("{") else None
            except (json.JSONDecodeError, TypeError):
                parsed = None
            # Compare by signature, not by dict: an entry read back from disk
            # carries `format`, so dict equality against the raw JSON fields
            # never matched and the dequeue silently did nothing — the conflict
            # stayed queued after being ruled on.
            if isinstance(parsed, dict) and _signature(parsed) == wanted:
                removed = True
                continue
            if parsed is None and entry.get("新", "") and f"｜新：{entry['新']}｜" in line:
                removed = True
                continue
        kept.append(line)
    atomic_write(path, "\n".join(kept) + ("\n" if kept else ""))
    if removed:
        quarantine_path(vault, entry_key(entry)).unlink(missing_ok=True)


def record_adjudication(
    vault: Path, entry: dict, decision: str, why: str = "", *,
    transaction_id: str = "", locked: bool = False,
) -> None:
    """Append one settlement to the history log, with its reason when given.

    The log has two readers: `promoter._adjudicated_facts` (which needs the new
    fact on one parseable line) and a person asking "why was this decided?". So
    the verdict stays a single `｜新：…｜旧：…` line, and the reason — free text,
    possibly long — goes underneath as an indented continuation. Read back, the
    continuation carries no `｜新：` and is skipped, which is exactly right: it
    is justification, not another fact to honour.
    """
    if not locked:
        with file_lock(vault):
            record_adjudication(
                vault, entry, decision, why,
                transaction_id=transaction_id, locked=True,
            )
        return
    path = situation_dir(vault) / ADJUDICATED_FILE
    if not path.exists():
        atomic_write(
            path,
            "# 事实冲突已裁决\n\n"
            "> 裁决记录（decision ∈ 用新 / 保留旧 / 并存 / 跳过）。\n\n",
        )
    stamp = time.strftime("%Y-%m-%d %H:%M")
    written = f"- {stamp}｜裁决：{decision}｜新：{entry.get('新', '')}｜旧：{entry.get('旧', '')}\n"
    if transaction_id:
        written += f"  <!-- decision-tx:{transaction_id} -->\n"
    note = collapse_whitespace(why)
    if note:
        written += f"  理由：{note}\n"
    # Append through the vault's atomic writer: same bytes, but the write can
    # no longer leave a half-written log behind a crash, and app code stops
    # owning raw file handles (the architecture rule reserves those for
    # infra/vault.py). The lock is already held, so read-then-write is safe.
    current = read_maybe(path)
    if current and not current.endswith("\n"):
        current += "\n"
    atomic_write(path, current + written)
