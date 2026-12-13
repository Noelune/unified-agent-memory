# -*- coding: utf-8 -*-
"""config_yaml — the one sanctioned home for the optional PyYAML dependency.

``driftrc.yaml`` is the only YAML the project reads, and PyYAML is deliberately
NOT a core dependency (core-only/CI setups have no yaml). This module owns the
optional import once, at module level, behind a try/except — so every consumer
imports a stable name and the "is yaml available?" check is a plain attribute
instead of a scattered lazy import.

The project advertises a stdlib-only core, so refusing to read its OWN shipped
``driftrc.yaml`` without an extra install is a contradiction: ``npm run
drift:python`` — the last gate of ``npm run check`` — failed outright on a
machine without PyYAML, with a message telling the reader to ``pip install
pyyaml``. ``safe_load`` therefore falls back to :func:`_safe_load_subset`, a
small reader for the exact shape this project's config files use:

    version: 1
    tools:
      - name: memory_search
        doc: 工具可用性检查.md
        description_must_contain: "search"
    canonical_docs:
      doc: 上下文索引.md
      expected_map:
        index: 上下文索引.md

That is: block mappings, block sequences of mappings, ``key: scalar`` pairs,
``#`` comments, blank lines, and single- or double-quoted scalars. Anything
outside that subset (anchors, multi-document streams, flow collections used as
values, block scalars) is REFUSED with :class:`YamlUnavailable` rather than
silently mis-parsed — a config reader that quietly guesses is worse than one
that says it cannot read this file.

``YAMLError`` and :class:`YamlUnavailable` keep their meanings; the fallback
raises the latter so callers that already handle "no yaml" keep working.
"""
from __future__ import annotations

try:  # optional dependency: PyYAML may not be installed on CI/core-only setups
    import yaml as _yaml
except ModuleNotFoundError:  # pragma: no cover - environment dependent
    _yaml = None

AVAILABLE = _yaml is not None

if _yaml is not None:
    YAMLError = _yaml.YAMLError
else:  # pragma: no cover - only reachable without PyYAML
    class YAMLError(Exception):
        """Placeholder so `except YAMLError` stays importable without PyYAML."""


class YamlUnavailable(RuntimeError):
    """YAML content cannot be parsed by the available reader."""


def require_yaml() -> None:
    """Raise :class:`YamlUnavailable` only when NOTHING can read YAML.

    Kept for callers that want to fail fast, but note that
    :func:`safe_load` no longer needs it: the stdlib fallback handles the
    project's own config files. A consumer calling ``require_yaml()`` is asking
    for full YAML support, which still means PyYAML.
    """
    if _yaml is None:
        raise YamlUnavailable(
            "PyYAML is not installed — install it (pip install pyyaml) for full "
            "YAML support. Basic config files are read by the built-in fallback."
        )


def safe_load(text: str):
    """Parse YAML text: PyYAML when present, else the built-in subset reader.

    The fallback is not a YAML implementation and does not pretend to be one; it
    reads the block-style subset this repository ships. A file using anything
    outside that subset raises :class:`YamlUnavailable` so the caller can report
    "install PyYAML for this file" instead of receiving a wrong structure.
    """
    if _yaml is not None:
        try:
            return _yaml.safe_load(text)
        except _yaml.YAMLError as exc:
            raise YAMLError(str(exc)) from exc
    return _safe_load_subset(text)


# ── The built-in subset reader ──────────────────────────────────────────

def _strip_comment(line: str) -> str:
    """Drop a trailing ``#`` comment, respecting quotes.

    A ``#`` inside a quoted scalar is content (``"a # b"``), so the scan tracks
    quote state. Only ``#`` preceded by whitespace or starting the line begins a
    comment, which is what YAML requires and what keeps `description_must_contain:
    search` from being truncated when a value legitimately contains a hash.
    """
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch in ('"', "'"):
            quote = ch
            continue
        if ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def _scalar(raw: str):
    """Interpret one scalar token the way YAML would for the shapes we accept."""
    value = raw.strip()
    if value == "":
        return None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        body = value[1:-1]
        if value[0] == '"':
            # Only the escapes this project's files could plausibly contain.
            return (
                body.replace("\\\\", "\x00")
                .replace('\\"', '"')
                .replace("\\n", "\n")
                .replace("\\t", "\t")
                .replace("\x00", "\\")
            )
        return body.replace("''", "'")
    lowered = value.lower()
    if lowered in ("null", "~"):
        return None
    if lowered in ("true", "yes", "on"):
        return True
    if lowered in ("false", "no", "off"):
        return False
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        pass
    # Empty flow collections are unambiguous and common in hand-written configs;
    # anything else flow-style is outside the subset.
    if value == "[]":
        return []
    if value == "{}":
        return {}
    # Non-empty flow collections and anchors are outside the subset: refuse
    # rather than hand back a string that looks like structure.
    if value[0] in "[{|>&*!":
        raise YamlUnavailable(
            f"unsupported YAML construct {value[:20]!r} — install PyYAML to read this file"
        )
    return value


def _safe_load_subset(text: str):
    """Parse the block-style subset described in the module docstring."""
    lines = []
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = _strip_comment(raw).rstrip()
        if not stripped.strip():
            continue
        if stripped.strip() in ("---", "..."):
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        if "\t" in stripped[: indent + 1]:
            raise YamlUnavailable(f"tab indentation at line {number} — YAML requires spaces")
        lines.append((indent, stripped.strip(), number))

    if not lines:
        return None

    value, index = _parse_block(lines, 0, lines[0][0])
    if index != len(lines):
        raise YamlUnavailable(
            f"unexpected content at line {lines[index][2]} (indentation {lines[index][0]})"
        )
    return value


def _parse_block(lines, start: int, indent: int):
    """One block at `indent`; returns (value, next index)."""
    if start >= len(lines):
        return None, start
    is_sequence = lines[start][1].startswith("- ") or lines[start][1] == "-"
    if is_sequence:
        items = []
        index = start
        while index < len(lines):
            level, body, number = lines[index]
            if level < indent:
                break
            if level > indent:
                raise YamlUnavailable(f"unexpected indentation at line {number}")
            if not (body.startswith("- ") or body == "-"):
                break
            rest = body[1:].strip()
            index += 1
            if not rest:
                # A bare `-` opens a nested block.
                if index < len(lines) and lines[index][0] > indent:
                    child, index = _parse_block(lines, index, lines[index][0])
                    items.append(child)
                else:
                    items.append(None)
                continue
            if ":" in rest and not rest.startswith(("'", '"')):
                # `- key: value` starts a mapping whose remaining keys are
                # indented to line up with `key`, NOT with the dash. The first
                # key's column is the dash's indent + 1 (the dash) + the spaces
                # before the key. Getting this off by one silently dropped every
                # sibling key of every sequence-of-mappings item — which is how
                # `env:` and `doc:` vanished from a parsed driftrc.
                after_dash = body[1:]
                leading = len(after_dash) - len(after_dash.lstrip())
                child_indent = indent + 1 + leading
                item, index = _parse_mapping_with_first(
                    lines, index, child_indent, rest, number
                )
                items.append(item)
                continue
            items.append(_scalar(rest))
        return items, index

    return _parse_mapping(lines, start, indent)


def _parse_mapping(lines, start: int, indent: int):
    mapping = {}
    index = start
    while index < len(lines):
        level, body, number = lines[index]
        if level < indent:
            break
        if level > indent:
            raise YamlUnavailable(f"unexpected indentation at line {number}")
        if body.startswith("- ") or body == "-":
            break
        key, value, index = _mapping_entry(lines, index, indent, body, number)
        mapping[key] = value
    return mapping, index


def _mapping_entry(lines, index: int, indent: int, body: str, number: int):
    """Parse one `key: value` line plus its optional nested block.

    Returns ``(key, value, next_index)`` where ``next_index`` is the first line
    AFTER this entry (and after any block it owns).
    """
    if ":" not in body:
        raise YamlUnavailable(f"expected 'key: value' at line {number}")
    key, _, rest = body.partition(":")
    key_text = key.strip()
    if not key_text:
        raise YamlUnavailable(f"empty key at line {number}")
    if len(key_text) >= 2 and key_text[0] == key_text[-1] and key_text[0] in ('"', "'"):
        key_text = str(_scalar(key_text))
    rest = rest.strip()
    index += 1
    if rest:
        return key_text, _scalar(rest), index
    # No inline value: either a nested block or an explicit null.
    if index < len(lines) and lines[index][0] > indent:
        child, index = _parse_block(lines, index, lines[index][0])
        return key_text, child, index
    return key_text, None, index


def _parse_mapping_with_first(lines, index: int, indent: int, first: str, number: int):
    """Parse a mapping that began on a `- ` line, then its indented siblings.

    `index` already points PAST the `- key: value` line, so the first entry is
    parsed from the text alone (`_entry_from_text`) and consumes no line.
    Calling `_mapping_entry` here advanced the cursor a second time and silently
    dropped the next sibling key — which is how `env:` vanished from every
    `config` entry of a parsed driftrc.
    """
    key, value = _entry_from_text(first, number)
    mapping = {key: value}
    while index < len(lines):
        level, body, next_number = lines[index]
        if level != indent:
            break
        if body.startswith("- ") or body == "-":
            break
        key, value, index = _mapping_entry(lines, index, indent, body, next_number)
        mapping[key] = value
    return mapping, index


def _entry_from_text(body: str, number: int):
    """Split one `key: value` line into a pair. No nested block is possible."""
    if ":" not in body:
        raise YamlUnavailable(f"expected 'key: value' at line {number}")
    key, _, rest = body.partition(":")
    key_text = key.strip()
    if not key_text:
        raise YamlUnavailable(f"empty key at line {number}")
    if len(key_text) >= 2 and key_text[0] == key_text[-1] and key_text[0] in ('"', "'"):
        key_text = str(_scalar(key_text))
    return key_text, _scalar(rest.strip())
