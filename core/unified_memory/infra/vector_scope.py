"""Eligibility shared by the vector work list and independent coverage checks."""
from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from pathlib import Path

from ..domain.policy import recallable
from ..domain.markdown import claim_id_of, doc_lines
from ..domain.markdown import looks_like_credential, redact
from .conflicts import blocked_facts
from .identity import stable_device
from .store.readonly import recall_exclusions
from .vault import NotePaths

MIN_TEXT_LEN = 2


def _can_embed(text: str) -> bool:
    return (
        len((text or "").strip()) >= MIN_TEXT_LEN
        and not looks_like_credential(text)
        and redact(text) == text
    )


class RecallScope:
    def __init__(self, vault: Path):
        self.vault = vault
        self.day = time.strftime('%Y-%m-%d')
        self.blocked = blocked_facts(vault)
        self.paths = NotePaths(vault)
        self.identity = self._identity()
        self.observed = {}

    def _identity(self) -> str:
        info = self.vault.stat()
        return f'{self.vault.resolve()}:{stable_device(info)}:{info.st_ino}'

    def verify(self) -> None:
        if (self.identity != self._identity() or self.day != time.strftime('%Y-%m-%d')
                or self.blocked != blocked_facts(self.vault)):
            raise ValueError('recall scope changed')
        for path, version in self.observed.items():
            if self._version(path) != version:
                raise ValueError('recall source changed')

    @staticmethod
    def _version(path: Path) -> tuple[int, ...]:
        info = path.stat()
        return stable_device(info), info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def read_note(self, path: Path) -> bytes | None:
        target = self.paths.resolve(path, indexed=True)
        if not target:
            return None
        self.observed[path] = self._version(target)
        return target.read_bytes()

    def accepts(self, line: str, status: str = 'active', raw: str = '') -> bool:
        return recallable(line, self.blocked, self.day, status=status, raw=raw)

    def note_lines(self, path: Path, text: str) -> set[str]:
        rows = doc_lines(text, day=self.day)
        anchors = {anchor for _, _, raw in rows if (anchor := claim_id_of(raw))}
        inactive, retired = recall_exclusions(self.vault, path, anchors, self.day)
        return {line for status, line, raw in rows
                if line not in inactive and self.accepts(line, status, raw) and claim_id_of(raw) not in retired}

    def admitted(self, rows: list[dict]) -> dict[str, dict]:
        notes = {}
        admitted = {}
        for row in rows:
            doc = row['doc']
            if row['status'] != 'active' or row['superseded_by'] or not row['version']:
                continue
            if doc not in notes:
                data = self.read_note(Path(doc))
                if data is None:
                    continue
                digest = hashlib.sha256(data).hexdigest()
                notes[doc] = (digest, self.note_lines(Path(doc), redact(data.decode('utf-8'))))
            digest, lines = notes[doc]
            if digest != row['digest'] or row['line'] not in lines:
                continue
            basis = f"{self.identity}:{digest}:{row['id']}:{row['version']}"
            admitted[row['id']] = {**row, 'revision': hashlib.sha256(basis.encode()).hexdigest()}
        self.verify()
        return admitted


def vector_filter(vault: Path) -> Callable[[str], bool]:
    scope = RecallScope(vault)
    return lambda line: _can_embed(line) and scope.accepts(line)
