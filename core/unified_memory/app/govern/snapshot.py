# -*- coding: utf-8 -*-
"""snapshot — the source fingerprints a pending-list snapshot carries.

`review` reads every submission once. `write_pending_list` records the sha256
of exactly those bytes, plus the sources that had a queued conflict, in a
Markdown comment (``review-meta`` or ``review-meta-v2``); the
visible entries carry the facts and their ``来源:`` fields. `apply_pending`,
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
_META_V2_PREFIX = "<!-- review-meta-v2: "
META_SUFFIX = " -->"
_ENTRY_RE = re.compile(r"^- \[ \]\s*\d+\.\s+(v2 )?(分类:.*)$")
_FIELD_RE = re.compile(r"｜(目标|来源|取代|溯源|内容):")
_FIELD_ORDER = ("分类", "目标", "来源", "取代", "溯源", "内容")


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


def encode_meta(fingerprints: dict, conflicted, *, escaped: bool = False) -> str:
    payload = {
        "version": 2 if escaped else 1,
        "fingerprints": {str(k): str(v) for k, v in sorted(fingerprints.items())},
        "conflicted": sorted(str(v) for v in (conflicted or ())),
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # Older readers skip v2 rows but would still archive their sources.
    prefix = _META_V2_PREFIX if escaped else META_PREFIX
    return prefix + body.replace("-->", "--\\u003e") + META_SUFFIX


def parse_meta(text: str) -> tuple[bool, dict | None]:
    """(has_meta, meta). meta is None when the comment exists but is corrupt."""
    for raw in (text or "").splitlines():
        line = raw.strip()
        prefix = _META_V2_PREFIX if line.startswith(_META_V2_PREFIX) else META_PREFIX
        if not (line.startswith(prefix) and line.endswith(META_SUFFIX)):
            continue
        body = line[len(prefix):-len(META_SUFFIX)]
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


def encode_entry(entry: dict) -> str:
    """Keep 内容 verbatim. Only preceding fields need delimiter escaping."""
    fields = {"分类": entry["doc"], "目标": entry["target"], "来源": entry["source"]}
    if entry.get("supersede"):
        fields["取代"] = entry["supersede"]
    if entry.get("溯源"):
        fields["溯源"] = entry["溯源"]
    prefix = ""
    if any("｜" in str(value) for value in fields.values()):
        # Tag escaped rows so literal entities in older lists stay literal.
        prefix = "v2 "
        fields = {key: str(value).replace("&", "&amp;").replace("｜", "&#65372;")
                  for key, value in fields.items()}
    fields["内容"] = entry["fact"]
    return prefix + "｜".join(f"{key}:{value}" for key, value in fields.items())


def parse_entries(text: str) -> list[dict]:
    entries = []
    for raw in (text or "").splitlines():
        m = _ENTRY_RE.match(raw.lstrip())
        if not m:
            continue
        escaped, payload = m.groups()
        fields: dict[str, str] = {}
        key, start = "分类", len("分类:")
        for marker in _FIELD_RE.finditer(payload):
            following = marker.group(1)
            if _FIELD_ORDER.index(following) <= _FIELD_ORDER.index(key):
                continue
            value = payload[start:marker.start()]
            if escaped:
                value = value.replace("&#65372;", "｜").replace("&amp;", "&")
            fields[key] = value
            key, start = following, marker.end()
            if key == "内容":
                break
        fields[key] = payload[start:]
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
