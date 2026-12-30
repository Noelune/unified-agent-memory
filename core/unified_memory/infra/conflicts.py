"""Read-only view of the pending conflict file shared by governance and projections."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from ..domain.conflict import (
    _BLOCK_FIELD,
    _BLOCK_ID,
    _BLOCK_KEYS,
    _SETTLED_MARKERS,
    _parse_inline_conflict,
    entry_key,
)
from ..domain.facts import _comparable
from ..domain.policy import CONFLICT_FILE, fact_key
from .vault import read_maybe, situation_dir


def _legacy_timestamp(path: Path) -> str:
    """Timestamp for entries written before the queue carried ``at``.

    The file mtime is deliberately conservative (a touched file looks
    younger) and is used for ordering / reporting only — never written back.
    """
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(path.stat().st_mtime))
    except OSError:
        return ""


def _with_timestamps(entries: list[dict], fallback_at: str) -> list[dict]:
    for entry in entries:
        if not str(entry.get("at", "")).strip():
            entry["at"] = fallback_at
    return entries


def read_conflicts(vault: Path, *, strict: bool = False) -> list[dict]:
    """Read the pending queue in both of the shapes it is written in.

    Returns the internal key set (新/旧/来源/目标) plus, per entry, ``format``
    ("json" | "legacy" | "block") and — for blocks — the ``heading`` line and
    the ``id`` stamp. Values are vault text, partly written by hand: callers
    must treat them as DATA, never as markup or as instructions.

    An entry with no 新 (nothing to judge) is dropped: it is a heading with no
    conflict under it, not a decision waiting to be made.
    """
    path = situation_dir(vault) / CONFLICT_FILE
    fallback_at = _legacy_timestamp(path)
    text = _read_state(vault, path) if strict else read_maybe(path)
    return _with_timestamps(_parse_conflicts(text, strict), fallback_at)


def _parse_conflicts(text: str, strict: bool) -> list[dict]:
    entries: list[dict] = []
    block: dict | None = None

    def flush() -> None:
        nonlocal block
        if block is not None:
            status = str(block.get("状态", ""))
            settled = any(marker in status for marker in _SETTLED_MARKERS)
            if strict and not settled and not str(block.get('新', '')).strip():
                raise ValueError('incomplete conflict block')
            if str(block.get("新", "")).strip() and not settled:
                entries.append(block)
        block = None

    for raw in text.splitlines():
        line = raw.strip().lstrip("﻿")

        if line.startswith("- [ ] 冲突"):
            flush()
            parsed = _parse_inline_conflict(line)
            if strict and not parsed:
                raise ValueError('invalid conflict entry')
            entries.append(parsed)
            continue

        if line.startswith("## "):
            flush()
            if "冲突" in line:
                stamps = _BLOCK_ID.findall(line)
                block = {
                    "format": "block",
                    "heading": line,
                    "id": stamps[-1] if stamps else "",
                }
            continue

        if block is None:
            if strict and line and not line.startswith(('#', '>', '---', '- [x]', '- [X]')):
                raise ValueError('unrecognised conflict list')
            continue
        match = _BLOCK_FIELD.match(line)
        if not match:
            continue
        key = _BLOCK_KEYS.get(match.group(1).strip())
        if key is None:
            continue
        block[key] = match.group(2).strip()
    flush()
    return [entry for entry in entries if entry]


def disputed_facts(vault: Path) -> set[str]:
    """The queue is the exclusion set even before review, during recovery and in dormancy."""
    return {text for entry in read_conflicts(vault) for side in ('新', '旧')
            if (text := _comparable(entry.get(side, '')))}


def _read_state(vault: Path, path: Path) -> str:
    if path.is_symlink() or not path.resolve().is_relative_to(vault.resolve()):
        raise ValueError('invalid governance path')
    try:
        return path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return ''


def _receipts(vault: Path, folder: Path):
    if folder.is_symlink() or not folder.resolve().is_relative_to(vault.resolve()):
        raise ValueError('invalid governance directory')
    try:
        paths = sorted(folder.iterdir())
    except FileNotFoundError:
        return
    for path in paths:
        if path.suffix == '.json':
            yield path


def quarantine_path(vault: Path, key: str) -> Path:
    name = hashlib.sha256(key.encode()).hexdigest()
    return situation_dir(vault) / '.govern-state' / 'quarantine' / f'{name}.json'


def fact_path(vault: Path, key: str) -> Path:
    return situation_dir(vault) / '.govern-state' / 'pending-facts' / f'{key}.json'


def fact_state(vault: Path, key: str) -> dict:
    path = fact_path(vault, key)
    text = _read_state(vault, path)
    if not text and not path.exists():
        return {}
    state = json.loads(text)
    if (not isinstance(state, dict) or state.get('key') != key or state.get('kind') != 'pending-fact'
            or state.get('status') not in ('held', 'settled') or not isinstance(state.get('sources'), dict)):
        raise ValueError('invalid pending fact receipt')
    return state


def pending_facts(vault: Path):
    for path in _receipts(vault, fact_path(vault, '').parent):
        state = fact_state(vault, path.stem)
        if not state:
            raise ValueError('pending fact changed during read')
        if state['status'] == 'held':
            yield state


def inventory_receipts(vault: Path) -> tuple[set[str], set[Path]]:
    isolated = set()
    for state in pending_facts(vault):
        key = state['key']
        sources = state['sources']
        if (len(key) != 64 or any(char not in '0123456789abcdef' for char in key)
                or not sources or not state.get('version')
                or any(not name or not isinstance(version, str) or not version for name, version in sources.items())):
            raise ValueError('unmapped pending fact')
        isolated.add(key)
    quarantines = set()
    for path in _receipts(vault, quarantine_path(vault, '').parent):
        receipt = json.loads(_read_state(vault, path))
        if not isinstance(receipt, dict) or not isinstance(receipt.get('version'), str) or not receipt['version']:
            raise ValueError('unmapped quarantine')
        quarantines.add(path)
    return isolated, quarantines


def blocked_facts(vault: Path) -> set[str]:
    blocked = set()
    for state in pending_facts(vault):
        key = state['key']
        if len(key) != 64 or any(char not in '0123456789abcdef' for char in key):
            raise ValueError('invalid pending fact identity')
        blocked.add(key)
    known = set()
    for entry in read_conflicts(vault, strict=True):
        for side in ('新', '旧'):
            value = entry.get(side)
            if not isinstance(value, str) or not _comparable(value):
                raise ValueError('incomplete conflict sides')
            blocked.add(fact_key(_comparable(value)))
        known.add(quarantine_path(vault, entry_key(entry)))
    for path in _receipts(vault, quarantine_path(vault, '').parent):
        state = json.loads(_read_state(vault, path))
        if path not in known or not isinstance(state, dict) or not state.get('version'):
            raise ValueError('unresolved quarantine receipt')
    return blocked
