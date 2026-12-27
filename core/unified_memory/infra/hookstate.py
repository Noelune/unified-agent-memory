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
import os
from pathlib import Path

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
