"""Exact, reference-preserving list edits shared by diagnosis and repair."""
from __future__ import annotations

import re
import time
from collections import defaultdict

from ...domain.facts import history_start
from ...domain.markdown import BLOCK_ID_RE, SUPERSEDED_HEADING_RE, bare_fact_line, claim_id_of, parse_stamp
from ...domain.policy import recallable


TEMPLATE_PLACEHOLDER_RE = re.compile(r"^示例[:：]|（示例，替换为|（示例）")


def _active_bullets(lines: list[str], today: str):
    fence = ""
    section = 0
    inactive = False
    frontmatter = bool(lines and lines[0].strip().lstrip("\ufeff") == "---")
    for position, raw in enumerate(lines[:history_start(lines)]):
        line = raw.rstrip("\r\n")
        stripped = line.lstrip()
        if frontmatter:
            if position and stripped in ("---", "..."):
                frontmatter = False
            continue
        if fence:
            if stripped.startswith(fence) and not stripped.strip(fence[0]).strip():
                fence = ""
            continue
        if stripped.startswith(("```", "~~~")):
            fence = stripped[:len(stripped) - len(stripped.lstrip(stripped[0]))]
            section += 1
            continue
        if stripped.startswith("#") and SUPERSEDED_HEADING_RE.search(stripped):
            break
        if stripped.startswith('#'):
            inactive = bool(re.search(r'休眠|遗忘|待证|隔离|dormant|forgotten|quarantined', stripped, re.I))
        if inactive:
            section += 1
            continue
        if not line.startswith(("- ", "* ", "• ")) or not bare_fact_line(line):
            section += 1
            continue
        if position + 1 < len(lines) and lines[position + 1].startswith((" ", "\t")):
            section += 1
            continue
        expiry = parse_stamp(line)[2]
        if not expiry or expiry > today:
            yield section, position, line


def removal_plan(lines: list[str], blocked: set[str], *, templates: bool = False) -> dict[int, int | None]:
    """Map redundant positions to survivors. Never retire a distinct block identity."""
    groups = defaultdict(list)
    drops = {}
    today = time.strftime('%Y-%m-%d')
    for section, position, line in _active_bullets(lines, today):
        bare = bare_fact_line(line)
        if not recallable(bare, blocked, today, raw=line):
            continue
        identity = claim_id_of(line)
        content = BLOCK_ID_RE.sub("", line)
        if re.search(r"\s\^[\w-]+\s*$", content):
            continue
        if TEMPLATE_PLACEHOLDER_RE.search(bare):
            if templates and not identity:
                drops[position] = None
        else:
            groups[section, content].append((position, identity))
    for occurrences in groups.values():
        if len(occurrences) < 2:
            continue
        anchors = {identity for _, identity in occurrences if identity}
        if len(anchors) > 1:
            continue
        survivor = next((pos for pos, identity in occurrences if identity), occurrences[0][0])
        drops.update((pos, survivor) for pos, _ in occurrences if pos != survivor)
    return drops
