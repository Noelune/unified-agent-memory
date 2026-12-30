# -*- coding: utf-8 -*-
"""Markdown fact-line and stamp handling (moved verbatim from common.py, B1).

Standard library only: redaction, credential detection, the DATA envelope
encoding (domain.envelope owns the fence), promotion-stamp parsing and the
bare-fact comparisons the dedup / conflict / forgetting paths all share.
"""
from __future__ import annotations

import re
import time
from datetime import date

# --------------------------------------------------------------------------
# Secret redaction (never let credential-shaped text reach canonical notes,
# the index, logs or the console).
# --------------------------------------------------------------------------

SECRET_PATTERNS = [
    # PEM private key blocks (multiline) — must run before line-oriented rules
    # so the header alone never survives; a block with no END fence is redacted
    # to end-of-text (the key body is the secret, the fence is just its label).
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)",
            re.S,
        ),
        "<REDACTED_PRIVATE_KEY>",
    ),
    # Authorization: Bearer <token> — JWTs and opaque bearer tokens evade the
    # hex/sk- patterns entirely (they are base64url, often >32 chars mixed).
    (
        re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)([A-Za-z0-9._~+/=-]{8,})"),
        r"\1<REDACTED_BEARER>",
    ),
    (re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)([^\s`'\"]{4,})"), r"\1<REDACTED>"),
    (re.compile(r"(?i)(access[_-]?token\s*[:=]\s*)([^\s`'\"]{4,})"), r"\1<REDACTED>"),
    (re.compile(r"(?i)(auth[_-]?token\s*[:=]\s*)([^\s`'\"]{4,})"), r"\1<REDACTED>"),
    (re.compile(r"(?i)(?<![A-Za-z_])(token\s*[:=]\s*)([^\s`'\"]{4,})"), r"\1<REDACTED>"),
    (re.compile(r"(?i)(secret\s*[:=]\s*)([^\s`'\"]{4,})"), r"\1<REDACTED>"),
    (re.compile(r"(?i)(password\s*[:=]\s*)([^\s`'\"]{4,})"), r"\1<REDACTED>"),
    # Prose-shaped credentials: `secret 是 xxx` / `appsecret 为 xxx` / `password 是 xxx`.
    # The value must carry ASCII (real secrets do) so ordinary Chinese sentences
    # like `secret 是必要字段` are not mangled.
    (
        re.compile(
            r"(?i)((?:api[_-]?key|access[_-]?token|auth[_-]?token|appsecret|secret|password)"
            r"\s*[是为]\s*)"
            r"((?=[^\s，。；、,;;'\"“”‘’（）()]{4,}[^\s]*[A-Za-z0-9])"
            r"[^\s，。；、,;;'\"“”‘’（）()]{4,})"
        ),
        r"\1<REDACTED>",
    ),
    # Chinese prose credentials: `密码是 xxx` / `口令为 xxx` / `密钥是：xxx`.
    (
        re.compile(
            r"((?:密码|口令|密钥|秘钥|令牌)(?:是|为)\s*)"
            r"((?=[^\s，。；、,;;'\"“”‘’（）()]{2,}[^\s]*[A-Za-z0-9])"
            r"[^\s，。；、,;;'\"“”‘’（）()]{2,})"
        ),
        r"\1<REDACTED>",
    ),
    (re.compile(r"sk-[A-Za-z0-9_\-]{20,}"), "<REDACTED_API_KEY>"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "<REDACTED_AWS_ACCESS_KEY>"),
    (re.compile(r"(?<![A-Za-z0-9])[A-Fa-f0-9]{32,}(?![A-Za-z0-9])"), "<REDACTED_HEX_SECRET>"),
]

# Credential-shaped lines are REJECTED at submission time (never written).
CREDENTIAL_LINE_RE = re.compile(
    r"(?i)(api[_-]?key|access[_-]?token|auth[_-]?token|appsecret|secret|password)\s*[:=是为]"
    r"|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
    r"|authorization\s*[:=]\s*bearer\s"
    r"|(?<![A-Za-z_])token\s*[:=是为]\s*(?=[^\s，。；、,;;'\"“”‘’（）()]{2,}[^\s]*[A-Za-z0-9])"
    r"|(?:密码|口令|密钥|秘钥|令牌)(?:是|为)\s*(?=[^\s，。；、,;;'\"“”‘’（）()]{2,}[^\s]*[A-Za-z0-9])"
    r"|sk-[A-Za-z0-9_\-]{20,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|(?<![A-Za-z0-9])[A-Fa-f0-9]{32,}(?![A-Za-z0-9])"
)

# A standalone markdown rule (`---`, `***`, `___`) is horizontal layout, not a
# fact line: `bare_fact_line("---")` used to return `---` (truthy), so backfill
# appended `^c-` block ids to every `---` rule and the ledger stored `---` as a
# claim. A rule is exactly runs of -/_/* (or =) with nothing else on the line.
RULE_LINE_RE = re.compile(r"[-*_]{3,}|={3,}")


def redact(text: str) -> str:
    out = text or ""
    for pattern, replacement in SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def encode_untrusted(text: str) -> str:
    """Make vault text safe to place inside the DATA envelope.

    A fact line that itself contains a closing fence tag would close the
    envelope early and turn everything after it into model-visible
    instructions (reproduced end to end in the batch-A audit). ``<`` and
    ``>`` are therefore escaped to their ``\\uXXXX`` forms — the same trick
    the JS side has used in repair-prompt.encodePayload since it was written:
    a model reads the escaped form as the same character, but it can no
    longer terminate a tag. NUL and the other C0 controls are dropped so a
    crafted byte cannot forge line structure either.

    Every field that reaches the envelope must pass through here: doc names,
    fact lines, snippets, echoed queries, whole-note bodies.
    """
    out = (text or "").replace("<", "\\u003c").replace(">", "\\u003e")
    return "".join(
        ch for ch in out if ch in ("\n", "\t") or (ch >= " " and ch != "\x7f")
    )


def looks_like_credential(line: str) -> bool:
    return bool(CREDENTIAL_LINE_RE.search(line))


def collapse_whitespace(text: str) -> str:
    """One line, no runs of whitespace — or "" when there is nothing to say.

    A reason is free text: an agent writes it, a person pastes it, and it has to
    travel into a line-oriented markdown block. Newlines would split the entry
    it belongs to, and a reason of pure whitespace would be written out as an
    empty field — which is how `- 解释：` with nothing after it ends up in the
    queue. Both are answered by the same collapse, so the check for "is there
    anything to say" and the normalisation of what is said cannot drift apart.
    """
    return " ".join(str(text or "").split())


# --------------------------------------------------------------------------
# Promotion stamps
# --------------------------------------------------------------------------

# Promotion stamps come in two dialects:
#
#   repo / dsh   （写入 2026-08-16｜来源：Agent提交区/dsh-20260816-001-01.md）
#   Hermes       （写入 2026-09-22｜来源：[[Agent提交区/dsh-20260922-000818-01.md]]）
#                （写入 2026-09-23｜来源：[[Hermes会话自动归档/2026-09-23]]，事件 `3d2f428c…`）
#
# Both may carry optional `｜使用 N 次·最近 YYYY-MM-DD` and `｜有效至 YYYY-MM-DD`
# segments. Hermes is the writer that actually owns the live vault, so parsing
# only the repo dialect silently dropped dates/sources for every real fact
# (0/460 on the reference vault) — which in turn disabled decay-by-age and left
# superseded versions searchable. One parser covers both.
STAMP_RE = re.compile(
    r"\s*（"
    r"(?:(?:写入\s*)?(?P<date>\d{4}-\d{2}-\d{2})\s*｜\s*)?"
    r"来源[:：]\s*(?P<source>[^）]+?)"
    r"(?:[，,]\s*事件\s*`[^`]*`)?"
    r"(?:｜使用\s*\d+\s*次(?:·最近\s*\d{4}-\d{2}-\d{2})?)?"
    r"(?:｜有效至\s*(?P<valid_until>\d{4}-\d{2}-\d{2}))?"
    r"）"
)
# Legacy English stamp kept for backwards compatibility with older vaults.
EN_STAMP_RE = re.compile(
    r"\s*\(written (?P<date>\d{4}-\d{2}-\d{2})｜source:\s*(?P<source>[^)]*)\)"
)
# Backwards-compatible alias: older callers imported WRITTEN_SUFFIX_RE.
WRITTEN_SUFFIX_RE = STAMP_RE
USAGE_TAG_RE = re.compile(r"｜使用 \d+ 次(·最近 \d{4}-\d{2}-\d{2})?")
VERSIONED_RE = re.compile(r"｜有效至 \d{4}-\d{2}-\d{2}")
# Obsidian-native block ID (batch D): the stable identity of a fact line,
# appended at first promotion / backfill and never regenerated. The `c-`
# prefix marks claim ids so they cannot collide with user-chosen block ids.
BLOCK_ID_RE = re.compile(r"\s+\^c-([0-9a-f]{16})\s*$")

# A whole-line form of STAMP_RE that tolerates the trailing `` ^c-<anchor>``.
# 2026-11-21: callers that asked "does this line END with a promotion stamp"
# anchored on ``）$`` and silently matched nothing, because every real fact line
# carries a block id after the stamp:
#     …（写入 2026-11-20｜来源：Agent提交区/x.md） ^c-bf2782717c574aaf
# On the reference vault that was 81/81 misses in one note. STAMP_RE itself is
# unanchored (uses ``search``) and was always correct; this constant exists so
# the anchored question has a correct answer too.
ANCHORED_STAMP_RE = re.compile(
    STAMP_RE.pattern + r"(?:" + BLOCK_ID_RE.pattern.replace(r"\s+", r"\s*") + r")?$"
)


def claim_id_of(line: str) -> str:
    """The 16-hex claim id a fact line carries, or "" when it has none."""
    m = BLOCK_ID_RE.search(line or "")
    return m.group(1) if m else ""


def has_claim_id(line: str) -> bool:
    return bool(BLOCK_ID_RE.search(line or ""))


def with_claim_id(line: str, claim_id: str) -> str:
    """Append (or replace) the line's block-id suffix."""
    stripped = BLOCK_ID_RE.sub("", (line or "").rstrip())
    return f"{stripped} ^c-{claim_id}"


def parse_stamp(line: str) -> tuple[str | None, str, str | None]:
    """Return (written_date, source, valid_until) from a canonical fact line.

    ``source`` keeps the vault-relative form (``Agent提交区/x.md`` or
    ``Hermes会话自动归档/2026-09-23``) with any ``[[...]]`` link wrapper
    removed. Missing pieces are ``None`` / ``""``.
    """
    match = STAMP_RE.search(line or "") or EN_STAMP_RE.search(line or "")
    if not match:
        return None, "", None
    source = (match.group("source") or "").strip()
    if source.startswith("[[") and source.endswith("]]"):
        source = source[2:-2].strip()
    else:
        source = source.strip("[]").strip()
    valid_until = match.groupdict().get("valid_until")
    try:
        date.fromisoformat(valid_until) if valid_until else None
    except ValueError:
        valid_until = None
    return match.group("date"), source, valid_until


def source_agent(source: str) -> str:
    """Best-effort agent name from a stamp source.

    Submission files start with the agent prefix (``dsh-2026...md``); archive
    sources carry the archive name instead, so map the known archives to their
    owning runtime rather than returning a date fragment.
    """
    text = (source or "").strip().strip("[]").replace("\\", "/")
    if not text:
        return ""
    compact = text.replace(" ", "")
    if "Hermes会话自动归档" in compact:
        return "hermes"
    if "会话归档" in compact:
        return "archive"
    name = text.rsplit("/", 1)[-1]
    agent = name.split("-", 1)[0].strip()
    return agent if agent and not agent[0].isdigit() else ""


def strip_suffix(line: str) -> str:
    """Remove promotion/usage/version suffixes, returning the bare fact text.

    The block-id suffix strips too (batch D): the bare text that feeds
    dedup/conflict comparison and the search index must stay id-free, so two
    copies of the same fact never differ by their identity suffix.
    """
    out = BLOCK_ID_RE.sub("", line or "")
    out = EN_STAMP_RE.sub("", STAMP_RE.sub("", out))
    out = USAGE_TAG_RE.sub("", out)
    out = PROVENANCE_RE.sub("", out)
    out = out.strip()
    return out


# A UTF-8 BOM survives read_text(encoding="utf-8") as a leading ﻿ on the
# FIRST line only (Windows editors write it). Without stripping, a BOM'd
# heading becomes a fact candidate and the first fact's bullet stops matching.
_BOM = "﻿"


def _no_bom(line: str) -> str:
    return line.lstrip(_BOM) if line.startswith(_BOM) else line


def fact_lines(text: str) -> list[str]:
    """Parse a submission file into fact lines (skips headers/comments/blank).

    `---` separators are layout, not facts: a submission that uses them as
    dividers used to produce one `---` claim per divider. HTML comments are
    layout too — the digest provenance header (3A) must not become a fact.
    """
    lines = []
    for raw in text.splitlines():
        line = _no_bom(raw.strip())
        if not line or line.startswith("#") or line.startswith("<!--"):
            continue
        if line.startswith(("- ", "• ", "* ")):
            line = line[2:].strip()
        if line and not RULE_LINE_RE.fullmatch(line):
            lines.append(line)
    return lines


def bare_fact_line(line: str) -> str:
    """Canonical-line -> comparable fact text: strip bullet prefix AND all
    promotion/usage/version suffixes. Used for dedup and conflict checks.

    A standalone markdown rule (`---`) is layout, never a fact: returning ""
    for it keeps backfill from appending block ids to horizontal rules and the
    ledger from storing them as claims.
    """
    t = _no_bom(line.strip())
    if t.startswith(("- ", "• ", "* ")):
        t = t[2:]
    t = strip_suffix(t).strip()
    if RULE_LINE_RE.fullmatch(t):
        return ""
    return t


def is_versioned(line: str) -> bool:
    return bool(VERSIONED_RE.search(line))


def write_stamp(src_name: str, when: str | None = None) -> str:
    day = when or time.strftime("%Y-%m-%d")
    return f"（写入 {day}｜来源：Agent提交区/{src_name}）"


# 3A provenance (P0-3): a digest-sourced fact carries the session archive it
# was distilled from, as its own trailing parenthesised group — a field inside
# the promotion stamp would be swallowed by STAMP_RE's source group
# (`[^）]+?`), which is exactly why this rides outside it.
PROVENANCE_RE = re.compile(r"（溯源：[^）]*）")


def write_provenance(origin: str) -> str:
    """The trailing provenance group for a promoted fact, "" when untraceable.

    Kept OUTSIDE the promotion stamp so `parse_stamp`'s source group cannot
    swallow it; `strip_suffix` removes both, so dedup and the search index
    never see it.
    """
    return f"（溯源：{origin}）" if origin else ""


# --------------------------------------------------------------------------
# CJK-aware tokenisation + canonical-note line parsing (moved verbatim from
# index.py, B2 — pure text processing, no storage). The store's lexical index
# and the migrations both need these, and infra may import domain freely.
# --------------------------------------------------------------------------

_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_WORD_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*")


def cjk_tokens(text: str) -> list[str]:
    """Overlapping-bigram tokens for Chinese + lowercased ASCII words.

    unicode61 treats a contiguous Chinese run as a single token, so a query
    like 记忆 can never match a line containing 记忆系统. Bigrams restore
    ordinary substring recall without a third-party segmenter.
    """
    tokens: list[str] = []
    for run in _CJK_RUN_RE.findall(text or ""):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    for word in _WORD_RE.findall(text or ""):
        word = word.lower()
        if len(word) >= 2:
            tokens.append(word)
    # Stable dedupe: repeated tokens add nothing to a BM25 query.
    seen: set[str] = set()
    return [t for t in tokens if not (t in seen or seen.add(t))]


SUPERSEDED_HEADING_RE = re.compile(r"已取代|已失效|已废弃|superseded|obsolete", re.I)


def parse_write_stamp(line: str) -> tuple[str | None, str]:
    """Return (created_date, source_agent) parsed from a promoted line's stamp.

    Delegates to parse_stamp so both the repo/dsh dialect and the Hermes
    ``[[Agent提交区/...]]`` / ``事件`` dialect resolve. Returning "" for every
    Hermes-written line used to make the whole live vault look undated and
    unattributed.
    """
    created, source, _valid_until = parse_stamp(line)
    return created, source_agent(source)


def doc_lines(text: str, *, day: str | None = None) -> list[tuple[str, str, str]]:
    """Parse a canonical note into (status, bare_line, raw_line) tuples.

    A line under a heading that mentions 已取代/已失效/已废弃 (or superseded)
    is marked ``superseded``; everything else is ``active``. Non-fact lines
    (headings, prose, tables) are ignored.
    """
    out: list[tuple[str, str, str]] = []
    for_recall = day is not None
    day = day or time.strftime("%Y-%m-%d")
    heading = ""
    for raw in text.splitlines():
        stripped = _no_bom(raw.strip())
        if stripped.startswith("#"):
            heading = stripped
            continue
        if not stripped.startswith(("- ", "• ", "* ")):
            continue
        bare = bare_fact_line(stripped)
        if not bare:
            continue
        # Bi-temporal versioning: a line carrying ｜有效至 becomes historical
        # when the date arrives (the date itself is included). Future dates
        # remain current until their review window closes.
        valid_until = parse_stamp(stripped)[2]
        status = (
            "superseded"
            if SUPERSEDED_HEADING_RE.search(heading)
            or (for_recall and re.search(r'休眠|遗忘|待证|隔离|dormant|forgotten|quarantined', heading, re.I))
            or (valid_until is not None and valid_until <= day)
            else "active"
        )
        out.append((status, bare, stripped))
    return out
