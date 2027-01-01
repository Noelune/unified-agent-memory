"""Collect pending archive, session and hook queue inputs for digest runs."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

from ...domain.markdown import redact
from ...infra import hookstate, sessiondb
from ...infra.store import get_meta, set_meta
from ...infra.vault import atomic_write, canonical_dir


SESSION_DIRS = ("会话归档", "Hermes会话自动归档")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _archive_files(vault: Path) -> list[Path]:
    ctx = canonical_dir(vault)
    files: list[Path] = []
    for name in SESSION_DIRS:
        d = ctx / name
        if not ctx.is_symlink() and not d.is_symlink() and d.is_dir():
            files.extend(
                p for p in d.glob("*.md") if not p.is_symlink() and p.is_file() and DATE_RE.match(p.stem)
            )
    return sorted(files)


def _date_of(path: Path) -> str:
    return path.stem[:10]  # YYYY-MM-DD prefix


def _transcript_of(path: Path) -> str:
    """The archive's full text, redacted. 3C: no tail truncation here — the
    extraction stage chunks the whole session instead, so the head of a long
    session is no longer dropped without a trace."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    return redact(raw)


def backlog_starts(vault: Path) -> list[str]:
    queue, done = hookstate.queue_path(vault), hookstate.done_path(vault)
    if queue.is_symlink() or done.is_symlink():
        raise ValueError('digest queue unavailable')
    if not queue.is_file():
        return []
    entries = {}
    for line in queue.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        parsed = hookstate.queue_entries(vault, line)
        if not parsed:
            raise ValueError('unmapped digest entry')
        marker, entry = next(iter(parsed.items()))
        entries.setdefault(marker, entry)
    if done.exists():
        for marker in done.read_text(encoding='utf-8').splitlines():
            if marker and marker not in entries:
                raise ValueError('unmapped digest completion')
            entries.pop(marker, None)
    return [entry['ts'] for entry in entries.values()]


def _queue_units(vault: Path, limit: int, dry_run: bool, reserved: set[str], *,
                 read_transcript: Callable[[Path], str]) -> tuple[list, dict, dict, set]:
    entries = hookstate.pending_entries(vault)
    units, markers, unread = [], {}, {}
    for marker, entry in entries.items():
        if marker in reserved:
            continue
        if limit > 0 and len(units) >= limit:
            break
        path = Path(entry['path'])
        state_key = 'digest_progress_queue-' + marker
        saved = get_meta(vault, state_key) if not dry_run and 'version' in entry else ''
        state = json.loads(saved) if saved else {}
        if state.get('complete'):
            transcript = ''
        else:
            try:
                version = hookstate.transcript_version(path)
                if version != entry.get('version', version):
                    raise ValueError('changed')
                transcript = read_transcript(path)
                if hookstate.transcript_version(path) != version:
                    raise ValueError('changed')
                if not transcript.strip():
                    unread[marker] = 'no readable conversation'
            except (OSError, RuntimeError):
                unread[marker] = 'source unavailable'
            except ValueError:
                unread[marker] = 'source changed'
            if marker in unread:
                if not dry_run:
                    state.setdefault('offset', 0)
                    state.setdefault('facts', [])
                    state['outcome'] = 'unread'
                    state['reason'] = unread[marker]
                    set_meta(vault, state_key, json.dumps(state, ensure_ascii=False))
                continue
        label = f'claude-code {path.name}'
        if label in markers:
            label += f' #{len(units) + 1}'
        units.append((label, str(entry.get('ts', ''))[:10], transcript, str(path)))
        markers[label] = marker
    return units, markers, unread, entries.keys() - unread.keys()


def _mark_queue_done(vault: Path, marker: str) -> None:
    done_file = hookstate.done_path(vault)
    previous = done_file.read_text(encoding='utf-8') if done_file.exists() else ''
    if marker not in previous.splitlines():
        separator = '\n' if previous and not previous.endswith('\n') else ''
        atomic_write(done_file, previous + separator + marker + '\n')


def _units(vault: Path, source: str, cursor: str) -> list[tuple[str, str, str, str]]:
    """Collect ``(label, date, transcript, origin)`` work items newer than the
    cursor.

    Both sources are projected onto the same quadruple, which is why digest
    never has to know where a transcript came from — except for provenance
    (3A), where the origin IS the answer: the archive path relative to the
    vault, or the state.db day. Archive files are read lazily so a no-op run
    does not touch 82 files; the state source already filters by date inside
    SQL.
    """
    if source == "state":
        return [
            (f"state.db {day}", day, transcript, f"state.db {day}")
            for day, transcript in sessiondb.dated_transcripts(since=cursor)
        ]
    return [
        (p.name, _date_of(p), _transcript_of(p), str(p.relative_to(vault)))
        for p in _archive_files(vault)
        if _date_of(p) > cursor
    ]


def _pending_units(vault: Path, source: str, cursor_key: str) -> tuple[list[tuple[str, str, str, str]], dict | None, dict[str, str]]:
    """Collect the work units for one digest source.

    An unreadable Hermes database is a degraded source, not a crash.
    """
    if source == "state":
        try:
            return _units(vault, source, get_meta(vault, cursor_key)), None, {}
        except sessiondb.SessionDbUnavailable as exc:
            return [], {
                "files": 0, "pending": 0, "written": 0, "facts": 0,
                "skipped": [f"state.db: {exc}"], "source": source,
            }, {}
    return _units(vault, source, get_meta(vault, cursor_key)), None, {}
