"""Write restrictions local to one background patrol, never to readers or other vaults."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path


_restrictions = ContextVar("patrol_restrictions", default=None)


@contextmanager
def restrict(vault: Path, scopes: set[str]):
    previous = _restrictions.set((vault.resolve(), scopes))
    try:
        yield
    finally:
        _restrictions.reset(previous)


def check(vault: Path, *targets: str) -> None:
    active = _restrictions.get()
    if active and active[0] == vault.resolve() and active[1].intersection(targets):
        raise PermissionError("background write frozen by doctor")


def document_frozen(vault: Path, path: Path) -> bool:
    active = _restrictions.get()
    if not active or not active[1] or active[0] != vault.resolve():
        return False
    relative = path.relative_to(vault).as_posix()
    return bool(active[1].intersection(("canonical", path.name, str(path), relative)))


def check_document(vault: Path, path: Path) -> None:
    if document_frozen(vault, path):
        raise PermissionError("document frozen by doctor")
