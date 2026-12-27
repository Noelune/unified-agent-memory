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
_PENDING_ROW_RE = re.compile(r"^- \[ \]\s*\d+\.\s+(.+)$")
_FIELD_RE = re.compile(r"｜(目标|来源|取代|溯源|内容):")
_FIELD_MARKER_RE = re.compile(r"｜(分类|目标|来源|取代|溯源|内容):")
_REQUIRED_FIELDS = frozenset(("分类", "目标", "来源", "内容"))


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
    # Older readers do not recognize v2 metadata and must reject before archive.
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
    """Keep 内容 verbatim and tag rows unsafe for v1 readers as v2."""
    fields = {"分类": entry["doc"], "目标": entry["target"], "来源": entry["source"]}
    if entry.get("supersede"):
        fields["取代"] = entry["supersede"]
    if entry.get("溯源"):
        fields["溯源"] = entry["溯源"]
    prefix = ""
    fact = str(entry["fact"])
    if any("｜" in str(value) for value in fields.values()) or _FIELD_MARKER_RE.search(fact):
        # Tag escaped rows so literal entities in older lists stay literal.
        prefix = "v2 "
        fields = {key: str(value).replace("&", "&amp;").replace("｜", "&#65372;")
                  for key, value in fields.items()}
    fields["内容"] = fact
    return prefix + "｜".join(f"{key}:{value}" for key, value in fields.items())


def _parse_entry_payload(payload: str, escaped: bool) -> tuple[dict, list[str]]:
    fields: dict[str, str] = {}
    errors: list[str] = []
    current_key, start = "分类", len("分类:")
    markers = list(_FIELD_RE.finditer(payload))
    for marker in markers:
        following = marker.group(1)
        value = payload[start:marker.start()]
        if escaped:
            value = value.replace("&#65372;", "｜").replace("&amp;", "&")
        if current_key in fields:
            errors.append(f"duplicate field: {current_key}")
        fields[current_key] = value
        if following in fields:
            errors.append(f"duplicate field: {following}")
        current_key, start = following, marker.end()
        if following == "内容":
            fields["内容"] = payload[start:]
            if not escaped and _FIELD_RE.search(payload[start:]):
                errors.append("ambiguous v1 field marker after 内容")
            break
    else:
        value = payload[start:]
        if escaped:
            value = value.replace("&#65372;", "｜").replace("&amp;", "&")
        if current_key in fields:
            errors.append(f"duplicate field: {current_key}")
        fields[current_key] = value

    missing = sorted(_REQUIRED_FIELDS - fields.keys())
    if missing:
        errors.append("missing fields: " + ", ".join(missing))
    return fields, errors


def _parse_entries_with_errors(text: str) -> tuple[list[dict], list[str]]:
    entries = []
    errors: list[str] = []
    for line_number, raw in enumerate((text or "").splitlines(), 1):
        line = raw.lstrip()
        if not _PENDING_ROW_RE.match(line):
            continue
        m = _ENTRY_RE.match(line)
        if not m:
            errors.append(f"pending row {line_number}: unparseable row: {line}")
            continue
        escaped, payload = m.groups()
        fields, row_errors = _parse_entry_payload(payload, bool(escaped))
        entries.append(fields)
        errors.extend(f"pending row {line_number}: {error}" for error in row_errors)
    return entries, errors


def parse_entries(text: str) -> list[dict]:
    entries, _errors = _parse_entries_with_errors(text)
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
    entries, parse_errors = _parse_entries_with_errors(text)
    sources = parse_sources(text, entries)
    has_meta, meta = parse_meta(text)
    row_versions = {
        2 if match.group(1) else 1
        for raw in text.splitlines()
        if (match := _ENTRY_RE.match(raw.lstrip()))
    }
    meta_versions = {
        2 if raw.strip().startswith(_META_V2_PREFIX) else 1
        for raw in text.splitlines()
        if raw.strip().startswith((META_PREFIX, _META_V2_PREFIX))
    }
    if len(meta_versions) > 1 or (row_versions and meta_versions and row_versions != meta_versions):
        parse_errors.append("pending row and metadata versions disagree")
    return {"exists": exists, "text": text, "entries": entries,
            "sources": sources, "has_meta": has_meta, "meta": meta,
            "parse_errors": parse_errors}
