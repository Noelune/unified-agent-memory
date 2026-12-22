#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Synthetic stand-in for Hermes ``dream_memory_promoter.py`` (test fixture).

Written for the P1 adapter tests; it is NOT a copy of the Hermes script.  It
implements the module surface the adapter and the wiring use, with the same
signatures, paths-from-environment and -- deliberately -- the same quirks the
adapter has to guard against:

* ``parse_daily_file`` swallows read errors and returns ``[]``;
* ``archive_processed_submissions`` swallows move errors and only counts;
* ``append_grouped(dry_run=True)`` still calls ``ensure_note`` (creates notes);
* ``enqueue_conflicts(dry_run=True)`` still creates a missing queue file;
* ``load_json`` returns the default for corrupt files;
* the legacy ``run()``/``main()`` order: digest first, then promotion.

TDAI is never contacted: ``_tdai_post`` records calls in ``TDAI_SENT``.
Paths come from ``HERMES_HOME`` / ``OBSIDIAN_VAULT_PATH`` at import time;
``HERMES_FIXTURE_ARCHIVE_DIRNAME`` selects the daily archive folder name.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

HERMES_HOME = Path(os.environ["HERMES_HOME"])
VAULT = Path(os.environ["OBSIDIAN_VAULT_PATH"])
ARCHIVE_DIR = VAULT / "50-Agent-Context" / os.environ.get("HERMES_FIXTURE_ARCHIVE_DIRNAME", "会话归档")
INBOX = ARCHIVE_DIR / "_待整理重点.md"
STATE = HERMES_HOME / "dream_memory_promoter_state.json"
PENDING_FILE = HERMES_HOME / "dream_memory_promoter_pending.json"
CAPTURE_SCRIPT = HERMES_HOME / "scripts" / "capture_secrets_to_vault.py"
SUBMISSION_DIR = VAULT / "50-Agent-Context" / "Agent提交区"
SUBMISSION_DONE = SUBMISSION_DIR / "已处理"
CONFLICT_QUEUE = VAULT / "50-Agent-Context" / "情境信息" / "事实冲突待裁决.md"
ADJUDICATED_FILE = VAULT / "50-Agent-Context" / "情境信息" / "事实冲突已裁决.md"
TDAI_GATEWAY_TOKEN = os.environ.get("TDAI_GATEWAY_API_KEY", "")
TDAI_SENT: list[tuple[str, dict]] = []

SECRET_PATTERNS = [
    (re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)([^\s`'\"]{8,})"), r"\1<REDACTED>"),
    (re.compile(r"(?i)(password\s*[:=]\s*)([^\s`'\"]{6,})"), r"\1<REDACTED>"),
    (re.compile(r"sk-[A-Za-z0-9_\-]{20,}"), "<REDACTED_API_KEY>"),
]
DURABLE_FACT_SIGNAL = re.compile(r"偏好|默认|必须|固定|长期|路径|目录|配置|规则|当前")
CATEGORY_RULES = [
    ("preference", re.compile(r"用户偏好|喜欢"), r"50-Agent-Context\我的偏好摘要.md"),
    ("path_env", re.compile(r"[A-Za-z]:\\|路径|目录|配置"), r"50-Agent-Context\常用路径与环境.md"),
]
DEFAULT_TARGET = r"50-Agent-Context\情境信息\未归类事实.md"
AUTO_TARGETS = [target for _, _, target in CATEGORY_RULES] + [DEFAULT_TARGET]
SOURCE_SUFFIX_RE = re.compile(r"（写入 [^）]*）$")


@dataclass
class Candidate:
    event_id: str
    day: str
    text: str
    source: str
    category: str
    target_rel: str
    origin: str = "hermes"
    metadata: dict = None


def redact(text: str) -> str:
    out = text or ""
    for pattern, repl in SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def compact_line(text: str, max_len: int = 260) -> str:
    s = re.sub(r"\s+", " ", text or "").strip().strip("-• ")
    return s if len(s) <= max_len else s[: max_len - 1].rstrip() + "…"


def fact_text(line: str) -> str:
    return SOURCE_SUFFIX_RE.sub("", line).strip()


def is_promotable_fact(text: str) -> bool:
    text = compact_line(fact_text(text), 500)
    return 14 <= len(text) <= 420 and bool(DURABLE_FACT_SIGNAL.search(text))


def classify(text: str) -> tuple[str, str]:
    for name, pattern, target in CATEGORY_RULES:
        if pattern.search(text):
            return name, target
    return "uncategorized", DEFAULT_TARGET


def load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def iter_recent_daily_files(days: int) -> Iterable[Path]:
    if not ARCHIVE_DIR.exists():
        return []
    cutoff = time.time() - days * 86400
    return sorted(
        (p for p in ARCHIVE_DIR.glob("20*.md") if p.stat().st_mtime >= cutoff),
        key=lambda p: p.name,
    )


def iter_submission_files() -> list[Path]:
    if not SUBMISSION_DIR.exists():
        return []
    return [p for p in sorted(SUBMISSION_DIR.glob("*.md")) if p.name != "README.md"]


def parse_submission_file(path: Path) -> list[Candidate]:
    try:
        txt = redact(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []
    out = []
    for raw in txt.splitlines():
        line = raw.strip()
        if not line.startswith("- "):
            continue
        text = compact_line(line[2:])
        if len(text) < 14:
            continue
        category, target = classify(text)
        out.append(Candidate(path.stem, path.name, text, str(path), category, target, "submission"))
    return out


def archive_processed_submissions(candidates: list[Candidate], dry_run: bool = False) -> int:
    moved = 0
    seen: set[str] = set()
    for c in candidates:
        if c.origin != "submission" or c.source in seen:
            continue
        seen.add(c.source)
        src = Path(c.source)
        if not src.exists():
            continue
        if dry_run:
            moved += 1
            continue
        SUBMISSION_DONE.mkdir(parents=True, exist_ok=True)
        dst = SUBMISSION_DONE / src.name
        if dst.exists():
            dst = SUBMISSION_DONE / f"{src.stem}-{time.strftime('%Y%m%d%H%M%S')}{src.suffix}"
        try:
            src.replace(dst)
            moved += 1
        except Exception:
            continue
    return moved


def migrate_explicit_secrets_to_vault(raw_text: str, source: str) -> int:
    return 0


def parse_daily_file(path: Path, migrate_secrets: bool = True) -> list[Candidate]:
    try:
        raw_txt = path.read_text(encoding="utf-8", errors="replace")
        if migrate_secrets:
            migrate_explicit_secrets_to_vault(raw_txt, str(path))
        txt = redact(raw_txt)
    except Exception:
        return []
    chunks = re.split(r"\n## \d{2}:\d{2}:\d{2} turn `([a-f0-9]{16,64})`\n", txt)
    out: list[Candidate] = []
    for i in range(1, len(chunks), 2):
        body = chunks[i + 1] if i + 1 < len(chunks) else ""
        m = re.search(r"### 候选长期事实 / 待整理重点\n(?P<section>.*?)(?:\n### |\Z)", body, re.S)
        if not m:
            continue
        for raw in m.group("section").splitlines():
            line = raw.strip()
            if not line.startswith("- "):
                continue
            text = compact_line(line[2:])
            if not text or text.startswith("未检测到明显长期事实"):
                continue
            category, target = classify(text)
            out.append(Candidate(chunks[i], path.stem, text, str(path), category, target))
    return out


def target_path(rel: str) -> Path:
    return VAULT / rel.replace("\\", "/")


def ensure_note(path: Path, title: str) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {title}\n\n> 由 Hermes 梦境晋升流程自动维护。\n", encoding="utf-8")


def _bigram_sim(a: str, b: str) -> float:
    a, b = re.sub(r"\s+", "", a).lower(), re.sub(r"\s+", "", b).lower()
    if len(a) < 2 or len(b) < 2:
        return 0.0
    ga = {a[i:i + 2] for i in range(len(a) - 1)}
    gb = {b[i:i + 2] for i in range(len(b) - 1)}
    return len(ga & gb) / max(len(ga), len(gb))


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def append_grouped(candidates: list[Candidate], dry_run: bool = False) -> dict:
    grouped: dict[str, list[Candidate]] = {}
    for c in candidates:
        grouped.setdefault(c.target_rel, []).append(c)
    seen: set[str] = set()
    for rel in AUTO_TARGETS:
        p = target_path(rel)
        if p.exists():
            for x in p.read_text(encoding="utf-8").splitlines():
                if x.strip().startswith("- "):
                    seen.add(compact_line(fact_text(x.strip()[2:])).lower())
    changed, conflicts = [], []
    duplicates_skipped = unclassified_skipped = 0
    today = time.strftime("%Y-%m-%d")
    for rel, items in grouped.items():
        path = target_path(rel)
        ensure_note(path, path.stem)
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        additions = []
        for c in items:
            if not is_promotable_fact(c.text):
                continue
            if c.target_rel == DEFAULT_TARGET:
                unclassified_skipped += 1
                continue
            if c.origin == "submission":
                line = f"- {c.text}（写入 {today}｜来源：[[Agent提交区/{c.day}]]）"
            else:
                line = f"- {c.text}（写入 {today}｜来源：[[{ARCHIVE_DIR.name}/{c.day}]]，事件 `{c.event_id}`）"
            if compact_line(c.text).lower() in seen:
                duplicates_skipped += 1
                continue
            hit = next(
                (
                    raw.strip() for raw in existing.splitlines()
                    if raw.strip().startswith("- ")
                    and _bigram_sim(fact_text(raw.strip()[2:]), c.text) >= 0.5
                ),
                None,
            )
            if hit is not None and rel.endswith("我的偏好摘要.md") and c.origin != "hermes":
                conflicts.append({"text": c.text, "day": c.day, "source": c.source,
                                  "origin": c.origin, "conflict": hit, "target_rel": rel})
                continue
            additions.append(line)
            seen.add(compact_line(c.text).lower())
        if not additions:
            continue
        if not dry_run:
            block = f"\n\n---\n## 梦境晋升 {today}\n" + "\n".join(additions) + "\n"
            _atomic_write(path, existing + block)
        changed.append({"target": str(path), "added": len(additions), "new_lines": additions})
    return {
        "changed_files": changed,
        "changed_count": len(changed),
        "added_items": sum(x["added"] for x in changed),
        "duplicates_skipped": duplicates_skipped,
        "unclassified_skipped": unclassified_skipped,
        "conflicts": conflicts,
        "auto_versioned": 0,
        "auto_coexist": 0,
        "auto_kept_old": 0,
    }


def enqueue_conflicts(conflicts: list[dict], dry_run: bool = False) -> int:
    if not conflicts:
        return 0
    CONFLICT_QUEUE.parent.mkdir(parents=True, exist_ok=True)
    if not CONFLICT_QUEUE.exists():
        CONFLICT_QUEUE.write_text("# 事实冲突待裁决队列\n", encoding="utf-8")
    existing = CONFLICT_QUEUE.read_text(encoding="utf-8")
    fresh = [cf for cf in conflicts if f"新提交：{cf['text']}" not in existing]
    if fresh and not dry_run:
        with CONFLICT_QUEUE.open("a", encoding="utf-8", newline="\n") as handle:
            for cf in fresh:
                handle.write(f"\n---\n- 状态：[待裁决]\n- 新提交：{cf['text']}\n- 所在：{cf['target_rel']}\n")
    return len(fresh)


def mark_inbox_processed(processed_ids: set[str], dry_run: bool = False) -> int:
    if not INBOX.exists() or not processed_ids:
        return 0
    txt = INBOX.read_text(encoding="utf-8")
    count = 0

    def repl(m):
        nonlocal count
        line = m.group(0)
        if m.group(1) in processed_ids and line.startswith("- [ ]"):
            count += 1
            return line.replace("- [ ]", "- [x]", 1) + " <!-- promoted -->"
        return line

    new = re.sub(r"^- \[[ xX]\].*?`([a-f0-9]{16,64})`.*$", repl, txt, flags=re.M)
    if count and not dry_run:
        INBOX.write_text(new, encoding="utf-8")
    return count


def extract_candidates(text: str, source: str) -> list[dict]:
    return []


def append_candidates(vault: Path, candidates: list[dict], dry_run: bool = False) -> int:
    return 0


def _tdai_post(route: str, payload: dict):
    TDAI_SENT.append((route, payload))
    return {"ok": True}, True


def sync_tdai(changed_files: list[dict] | None = None, dry_run: bool = False) -> dict:
    if dry_run:
        return {"skipped": True, "reason": "dry_run"}
    messages = [
        {"role": "user", "content": compact_line(fact_text(line[2:]))}
        for rec in (changed_files or []) for line in rec.get("new_lines") or []
    ]
    if not messages:
        return {"skipped": True, "reason": "no_items"}
    result, ok = _tdai_post("/v2/conversation/add", {"messages": messages})
    return {"ok": ok, "sent_items": len(messages)}


def retry_pending_tdai(dry_run: bool = False) -> dict:
    return {"pending": 0, "sent": 0, "ok": True}


def repair_existing_auto_notes(dry_run: bool = False) -> dict:
    return {"changed_files": [], "changed_count": 0, "removed_items": 0, "kept_items": 0, "backup_root": ""}


def run_digest(vault: Path | None = None, limit: int = 8, dry_run: bool = False) -> dict:
    """Like the real digest, writes distilled facts into Agent提交区.

    Only when ``HERMES_FIXTURE_DIGEST_FACT`` is set (subprocess drills use it
    to observe whether the digest ran); otherwise a no-op.
    """
    fact = os.environ.get("HERMES_FIXTURE_DIGEST_FACT")
    if not fact or dry_run:
        return {"ok": True, "skipped": True, "reason": "fixture digest"}
    SUBMISSION_DIR.mkdir(parents=True, exist_ok=True)
    target = SUBMISSION_DIR / f"hermes-digest-{time.strftime('%Y%m%d-%H%M%S')}-01.md"
    target.write_text(f"- {fact}\n", encoding="utf-8")
    return {"ok": True, "written": [target.name]}


def run(days: int, dry_run: bool = False, limit: int = 100) -> dict:
    pending_retry = retry_pending_tdai(dry_run=dry_run)
    state = load_json(STATE, {"processed_event_ids": []})
    processed = set(state.get("processed_event_ids") or [])
    candidates: list[Candidate] = []
    for p in iter_submission_files():
        candidates.extend(parse_submission_file(p))
    for p in iter_recent_daily_files(days):
        candidates.extend(parse_daily_file(p, migrate_secrets=not dry_run))
    deduped, seen = [], set()
    for c in candidates:
        key = (c.event_id, c.text.lower())
        if key in seen or c.event_id in processed:
            continue
        seen.add(key)
        deduped.append(c)
        if len(deduped) >= limit:
            break
    write_result = append_grouped(deduped, dry_run=dry_run)
    archived = archive_processed_submissions(deduped, dry_run=dry_run)
    conflicts_queued = enqueue_conflicts(write_result.get("conflicts") or [], dry_run=dry_run)
    promoted_ids = {c.event_id for c in deduped} if write_result.get("added_items", 0) else set()
    inbox_marked = mark_inbox_processed(promoted_ids, dry_run=dry_run)
    if promoted_ids and not dry_run:
        processed.update(promoted_ids)
        state["processed_event_ids"] = sorted(processed)[-5000:]
        write_json(STATE, state)
    sync_result = sync_tdai(write_result.get("changed_files", []), dry_run=dry_run or not write_result.get("added_items"))
    return {"ok": True, "dry_run": dry_run, "candidates_found": len(candidates),
            "candidates_new": len(deduped), "promoted_event_ids": len(promoted_ids),
            "submissions_archived": archived, "conflicts_queued": conflicts_queued,
            "inbox_marked": inbox_marked, **write_result, "tdai_sync": sync_result,
            "tdai_pending_retry": pending_retry}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Promote Hermes auto-archive facts into Obsidian canonical memory")
    ap.add_argument("--days", type=int, default=2)
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--repair-existing", action="store_true")
    ap.add_argument("--no-digest", action="store_true")
    ap.add_argument("--digest-limit", type=int, default=8)
    args = ap.parse_args(argv)
    if args.repair_existing:
        print(json.dumps(repair_existing_auto_notes(dry_run=args.dry_run), ensure_ascii=False, indent=2))
        return 0
    if not args.no_digest:
        digest_result = run_digest(limit=args.digest_limit, dry_run=args.dry_run)
    else:
        digest_result = {"ok": True, "skipped": True, "reason": "--no-digest"}
    result = run(days=args.days, dry_run=args.dry_run, limit=args.limit)
    result["digest"] = digest_result
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
