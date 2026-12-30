"""Vault-local targets permitted for maintenance snapshots and dormancy records."""
from __future__ import annotations

import re
from pathlib import Path

from ...domain.policy import CANONICAL_DOCS
from ...infra import vault as files


def check_direct(vault: Path, path: Path) -> None:
    relative = path.relative_to(vault)
    if '..' in relative.parts or path.resolve() != vault.resolve() / relative:
        raise ValueError('invalid maintenance path')


def backup_root(vault: Path, operation: str) -> Path:
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}', operation):
        raise ValueError('invalid operation')
    root = files.situation_dir(vault) / ('_repair_backup_' + operation)
    check_direct(vault, root)
    return root


def dormancy_path(vault: Path, doc: Path) -> Path:
    if doc.parent != files.canonical_dir(vault) or doc.name not in CANONICAL_DOCS.values():
        raise ValueError('invalid dormancy source')
    path = files.situation_dir(vault) / '.govern-state' / 'dormancy' / (doc.name + '.json')
    check_direct(vault, path)
    return path


def is_dormancy_target(vault: Path, path: Path) -> bool:
    name = path.name.removesuffix('.json')
    if name not in CANONICAL_DOCS.values() or name == CANONICAL_DOCS['index']:
        return False
    return path in (files.forget_dir(vault) / name, dormancy_path(vault, files.canonical_dir(vault) / name))
