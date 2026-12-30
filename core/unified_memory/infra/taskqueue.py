# -*- coding: utf-8 -*-
"""taskqueue — storage for core's retry queue (P3).

One JSON document per vault, OUTSIDE the vault for the same reason the
journal is (a synced queue would race its own retries):

    $UNIFIED_MEMORY_STATE_DIR/queue-<vault-tag>.json
    (default ~/.unified-memory/state/)

    {"version": 1, "items": {"<idempotency key>": {...item...}}, "circuits": {...}}

This module only stores: load (fail-closed on anything it cannot parse),
atomic save through ``infra.vault.atomic_write`` and a lock on the state
directory. Item semantics (states, attempts, backoff) live in
``app/lifecycle/tasks.py``. A corrupt queue is never "repaired" by writing an
empty one — ``QueueCorrupt`` is raised and the operator decides.
"""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .lock import file_lock
from .vault import atomic_write

STATE_ENV = "UNIFIED_MEMORY_STATE_DIR"
STATE_BASE = Path.home() / ".unified-memory" / "state"
QUEUE_VERSION = 1


class QueueCorrupt(RuntimeError):
    """The queue file exists but is not a version-1 queue document."""


def state_dir() -> Path:
    override = os.environ.get(STATE_ENV, "").strip()
    return Path(override) if override else STATE_BASE


def vault_tag(vault: Path) -> str:
    """Same sha256[:16] tag the journal and the index database use."""
    return hashlib.sha256(str(Path(vault).resolve()).encode("utf-8")).hexdigest()[:16]


def queue_path(vault: Path) -> Path:
    return state_dir() / f"queue-{vault_tag(vault)}.json"


def empty_queue() -> dict:
    return {"version": QUEUE_VERSION, "items": {}}


def load(vault: Path) -> dict:
    """The queue document; an absent file is an empty queue (nothing written)."""
    path = queue_path(vault)
    if not path.exists():
        return empty_queue()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise QueueCorrupt(f"retry queue unreadable: {path.name} ({type(exc).__name__})") from None
    if (not isinstance(data, dict) or data.get("version") != QUEUE_VERSION
            or not isinstance(data.get("items"), dict)
            or not all(isinstance(item, dict) for item in data["items"].values())
            or not isinstance(data.get("circuits", {}), dict)
            or not all(isinstance(state, dict) for state in data.get("circuits", {}).values())):
        raise QueueCorrupt(f"retry queue has an unexpected shape: {path.name}")
    return data


def save(vault: Path, data: dict) -> None:
    atomic_write(queue_path(vault), json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


@contextmanager
def locked(timeout_s: float = 30.0):
    """Serialise read-modify-write cycles on the state directory."""
    base = state_dir()
    base.mkdir(parents=True, exist_ok=True)
    with file_lock(base, timeout_s=timeout_s):
        yield


@contextmanager
def executing(vault: Path, dependency: str, *, wait: bool = False):
    """Claim a dependency across processes without holding the queue lock during I/O."""
    name = hashlib.sha256(dependency.encode()).hexdigest()[:24]
    directory = state_dir() / f"retry-{vault_tag(vault)}" / name
    directory.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        try:
            stack.enter_context(file_lock(directory, timeout_s=30.0 if wait else 0.0))
        except TimeoutError:
            yield False
        else:
            yield True
