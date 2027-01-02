# -*- coding: utf-8 -*-
"""infra.hookstate — the hook runtime's state directory (queue + markers).

Single owner of the path rule: env ``UNIFIED_MEMORY_HOOK_STATE`` overrides,
default ``~/.unified-memory/hooks`` — the same namespace as the existing
``~/.unified-memory.yaml``. The hook runtime (integrations/hooks/memory_hook.py)
imports this module for the WRITER side, and ``digest --queue`` (E3) reads the
same queue through it, so the writer and the drain can never drift.

Legacy queue.jsonl and queue.done at the root have no reliable owner. Leave
both untouched. To migrate, back them up, verify each transcript's vault and
replay session-end for pending paths only, with that vault selected. Keep
unverified entries in the backup rather than assigning them to a vault.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

from .identity import stable_device

STATE_ENV = "UNIFIED_MEMORY_HOOK_STATE"

QUEUE_NAME = "queue.jsonl"
DONE_NAME = "queue.done"


def state_dir() -> Path:
    """Hook state dir: env override, else ~/.unified-memory/hooks."""
    override = os.environ.get(STATE_ENV, "")
    return Path(override) if override else Path.home() / ".unified-memory" / "hooks"


def vault_id(vault: Path) -> str:
    canonical = os.path.normcase(str(vault.resolve()))
    return hashlib.sha256(os.fsencode(canonical)).hexdigest()


def entry_matches_vault(vault: Path, entry: dict) -> bool:
    return str(entry.get("vault_id", "") or "").strip() == vault_id(vault)


def vault_dir(vault: Path) -> Path:
    return state_dir() / "vaults" / vault_id(vault)


def queue_path(vault: Path) -> Path:
    return vault_dir(vault) / QUEUE_NAME


def done_path(vault: Path) -> Path:
    return vault_dir(vault) / DONE_NAME


def _check_transcript_component(path: Path) -> os.stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or (
        os.name == 'nt' and info.st_reparse_tag in (
            stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT,
        )
    ):
        raise ValueError('transcript redirected')
    return info


def transcript_version(path: Path, *, root: Path | None = None) -> str:
    if root is None:
        if not path.is_absolute() or '..' in path.parts:
            raise ValueError('transcript redirected')
        for parent in reversed(path.parents):
            _check_transcript_component(parent)
        info = _check_transcript_component(path)
        path_resolved = path.resolve(strict=True)
        if str(path_resolved) != str(path) and not os.path.samestat(info, path_resolved.stat()):
            raise ValueError('transcript redirected')
    else:
        try:
            root_resolved = root.resolve(strict=True)
            path_resolved = path.resolve(strict=True)
            rel = path.relative_to(root)
        except (OSError, ValueError):
            raise ValueError('transcript redirected') from None
        if not root_resolved.is_dir() or not path_resolved.is_relative_to(root_resolved):
            raise ValueError('transcript redirected')
        current = root
        for part in rel.parts:
            current = current / part
            _check_transcript_component(current)
        info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('not a transcript file')
    revision = (stable_device(info), info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return hashlib.sha256(str(revision).encode()).hexdigest()


def capture_id(entry: dict) -> str:
    fields = [entry.get(field, '') for field in ('vault_id', 'source', 'session_id', 'path', 'version')]
    return 'capture-' + hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def queue_entries(vault: Path, text: str) -> dict[str, dict]:
    entries = {}
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict) or not entry_matches_vault(vault, entry):
            continue
        path = entry.get('path')
        if not isinstance(path, str) or not Path(path).is_absolute() or any(char in path for char in '\r\n\0'):
            continue
        if 'version' in entry or 'capture_id' in entry:
            if not entry.get('version') or entry.get('capture_id') != capture_id(entry):
                continue
            marker = entry['capture_id']
        else:
            marker = path
        entries.setdefault(marker, entry)
    return entries


def pending_entries(vault: Path) -> dict[str, dict]:
    queue = queue_path(vault)
    if not queue.is_file():
        return {}
    entries = queue_entries(vault, queue.read_text(encoding='utf-8', errors='replace'))
    done = done_path(vault)
    if done.is_file():
        for marker in done.read_text(encoding='utf-8', errors='replace').splitlines():
            entries.pop(marker, None)
    return entries
