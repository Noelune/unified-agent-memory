# -*- coding: utf-8 -*-
"""snapshot — the source fingerprints a pending-list snapshot carries.

`review` reads every submission once. `write_pending_list` records the sha256
of exactly those bytes, plus the sources that had a queued conflict, in a
backward-compatible Markdown comment (``<!-- review-meta: {...} -->``); the
visible lines and their old ``来源:`` fields stay untouched. `apply_pending`,
`accept` and `auto_promote` re-check the inbox bytes under the vault lock, so a
source edited, deleted or replaced by a same-name file after review can never
be promoted from the old snapshot or archived with its new content.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from ...domain.policy import PENDING_FILE, SUBMISSION_DIR
from ...infra.vault import canonical_dir, read_maybe, situation_dir

META_PREFIX = "<!-- review-meta: "
META_SUFFIX = " -->"
_ENTRY_RE = re.compile(r"^- \[ \]\s*\d+\.\s+(分类:.*)$")


def fingerprint_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def source_path(vault: Path, name: str) -> Path | None:
    """The inbox path for one bare source name, or None for a path-shaped one."""
    if not name or Path(name).name != name:
        return None
    return canonical_dir(vault) / SUBMISSION_DIR / name


def source_fingerprint(vault: Path, name: str) -> str:
    """sha256 of one inbox source's current bytes, "" when missing/invalid."""
    path = source_path(vault, name)
    if path is None:
        return ""
    try:
        return fingerprint_bytes(path.read_bytes())
    except OSError:
        return ""


def encode_meta(fingerprints: dict, conflicted) -> str:
    payload = {
        "version": 1,
        "fingerprints": {str(k): str(v) for k, v in sorted(fingerprints.items())},
        "conflicted": sorted(str(v) for v in (conflicted or ())),
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return META_PREFIX + body.replace("-->", "--\\u003e") + META_SUFFIX


def parse_meta(text: str) -> tuple[bool, dict | None]:
    """(has_meta, meta). meta is None when the comment exists but is corrupt."""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not (line.startswith(META_PREFIX) and line.endswith(META_SUFFIX)):
            continue
        body = line[len(META_PREFIX):-len(META_SUFFIX)]
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, TypeError):
            return True, None
        if not isinstance(data, dict):
            return True, None
        fps = data.get("fingerprints")
        conflicted = data.get("conflicted", [])
        if not isinstance(fps, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and v for k, v in fps.items()
        ):
            return True, None
        if not isinstance(conflicted, list) or not all(isinstance(v, str) for v in conflicted):
            return True, None
        return True, {"version": data.get("version", 1), "fingerprints": dict(fps),
                      "conflicted": set(conflicted)}
    return False, None


def parse_entries(text: str) -> list[dict]:
    entries = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        m = _ENTRY_RE.match(line)
        if not m:
            continue
        fields: dict[str, str] = {}
        payload = m.group(1)
        markers = [(key, payload.find(key + ":")) for key in ("分类", "目标", "来源", "取代", "溯源", "内容")]
        markers = [(key, pos) for key, pos in markers if pos >= 0]
        for key, pos in markers:
            end = min((other for _, other in markers if other > pos), default=len(payload))
            fields[key] = payload[pos + len(key) + 1:end].rstrip("｜ ")
        entries.append(fields)
    return entries


def parse_sources(text: str, entries: list[dict]) -> set[str]:
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not (line.startswith("<!-- sources: ") and line.endswith(" -->")):
            continue
        try:
            values = json.loads(line[len("<!-- sources: "):-len(" -->")])
        except json.JSONDecodeError:
            break
        if isinstance(values, list) and all(isinstance(value, str) for value in values):
            return set(values)
        break
    return {entry.get("来源", "") for entry in entries}


def read_pending_snapshot(vault: Path) -> dict:
    """Read the pending-list file once: entries, sources and metadata."""
    path = situation_dir(vault) / PENDING_FILE
    exists = path.is_file()
    text = read_maybe(path)
    entries = parse_entries(text)
    sources = parse_sources(text, entries)
    has_meta, meta = parse_meta(text)
    return {"exists": exists, "text": text, "entries": entries,
            "sources": sources, "has_meta": has_meta, "meta": meta}
