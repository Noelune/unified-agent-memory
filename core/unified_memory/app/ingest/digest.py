# -*- coding: utf-8 -*-
"""digest — extract durable facts from archived sessions (optional, default on).

New sessions archived under 50-Agent-Context/会话归档/ (and the Hermes auto
archive Hermes会话自动归档/) are summarized by a small LLM call (SiliconFlow
chat completions, OpenAI-compatible) into durable facts. The facts are written
into the submission inbox as ``digest-<ts>.md`` and flow through the normal
promoter lifecycle — nothing is ever written to canonical notes directly.

Guarantees:

  - Idempotent: a per-vault cursor (index_meta 'digest_cursor') tracks the last
    processed archive date; only newer files are considered.
  - Safe: transcripts are redacted BEFORE being sent to the LLM, and the LLM
    output is redacted + credential-checked before being written to the inbox.
  - Reversible: facts land in Agent提交区 only; the promoter's review/apply
    gates them.
  - Degradable: no key / network failure → the digest run is skipped with a
    clear note; the archive is never modified.

Usage:
    python -m unified_memory.digest            (extract new sessions)
    python -m unified_memory.digest --dry-run  (preview without writing)
    python -m unified_memory.digest --source state   (read Hermes state.db too)
    python -m unified_memory.digest --queue    (drain the hook queue, batch E3)
    python -m unified_memory.digest --off      (disable)
    python -m unified_memory.digest --on       (re-enable)

Two sources exist because two kinds of session exist. The archive is the
normal path; ``--source state`` additionally reads Hermes's ``state.db``, which
holds sessions that were never archived as Markdown (191 of 369 on the machine
this was measured on, all predating the archiver). Each source keeps its own
cursor, so switching between them never re-bills a date or skips one.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from ...infra.providers import embed
from ...infra import hookstate
from ...infra.lock import file_lock
from ...domain.markdown import looks_like_credential, redact
from ...infra.config import parse_config, resolve_vault
from ...infra import config as config_mod
from ...infra.store import get_meta, record_audit, set_meta
from ...infra.store.audit import execution_batch
from ...infra.transcripts.claude_code import claude_code_transcript
from ...infra.vault import atomic_create, canonical_dir, read_maybe
from ...domain.adjudication import candidate_fact
from ..govern.queue import hold_fact
from ..lifecycle import archive_handoff, tasks
from .digest_inputs import (
    DATE_RE, _archive_files, _mark_queue_done, _pending_units, _queue_units, _transcript_of, backlog_starts,
)

CHAT_URL = "https://api.siliconflow.cn/v1/chat/completions"
DEFAULT_CHAT_MODEL = "Qwen/Qwen2.5-14B-Instruct"  # 7B missed facts buried in session noise; 8B (reasoning) burns TPM — see CHANGELOG 0.12.0
MAX_INPUT_CHARS = 6000      # per-chunk cap sent to the LLM (3C: chunked, not tail-truncated)
CHUNK_OVERLAP = 500         # context shared between neighbouring chunks (3C)
MAX_FACTS_PER_FILE = 30
CURSOR_KEY = "digest_cursor"
STATE_CURSOR_KEY = "digest_cursor_state"
CONFIG_ENABLED_KEY = "digest.enabled"
SOURCES = ("archive", "state", "queue")

SYSTEM_PROMPT = (
    "你是记忆提炼助手。下面是一段 Agent 会话记录，请逐段仔细阅读，提取所有值得长期记忆的"
    "持久事实：用户偏好（语言/格式/风格）、技术决策及原因、路径/端口/服务/配置、工程规则、"
    "项目状态与下一步。"
    "输出要求：每条一行、以“- ”开头、保留具体数值与路径，即使只有一条也要输出；"
    "对猜测、未经核实或证据不足的内容保留限定语并在行首标注【待证】，不要补造依据。"
    "会话里确实没有任何值得记忆的内容时才输出“- (无)”。"
    "示例：会话说“数据库从 14 迁到 16” → 输出“- 生产数据库从 Postgres 14 迁移到 Postgres 16”。"
    "绝不输出 API key、token、密码、私钥等敏感凭据。"
)


def digest_enabled(config_path: Path) -> bool:
    """digest is on by default; a config ``digest.enabled: false`` turns it off."""
    try:
        cfg = parse_config(config_path)
    except OSError:
        return True
    return digest_enabled_from_config(cfg)


def digest_enabled_from_config(cfg: dict[str, str]) -> bool:
    return cfg.get(CONFIG_ENABLED_KEY, "true").strip().lower() != "false"


def _set_enabled(config_path: Path, enabled: bool) -> None:
    """Flip ``digest.enabled`` through the single config writer.

    This used to be a second read-modify-write of ~/.unified-memory.yaml that
    took no lock, so racing `memory use` could silently drop `vault:`.
    """
    config_mod.set_key(CONFIG_ENABLED_KEY, "true" if enabled else "false", config_path)


def _parse_facts(text: str) -> list[str]:
    facts: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line in ("-", "—", "- (无)", "（无）", "无"):
            continue
        if line.startswith(("- ", "• ", "* ")):
            line = line[2:].strip()
        if len(line) < 2:  # too short to be a durable fact
            continue
        if line and not looks_like_credential(line):
            facts.append(redact(line))
        if len(facts) >= MAX_FACTS_PER_FILE:
            break
    return facts


def chat_completion(messages: list[dict], *, temperature: float, max_tokens: int) -> str | None:
    """One SiliconFlow chat call; the assistant text, or None on any failure.

    The one HTTP path every LLM feature shares (digest extraction, 3B drift
    entailment): no key or any transport/shape failure degrades to None and
    the caller reports it — never raises into the caller's flow.
    """
    key = embed.get_api_key()
    if not key:
        return None
    payload = {
        "model": DEFAULT_CHAT_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(
        CHAT_URL,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, json.JSONDecodeError):
        return None
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None


def _chunk_transcript(
    text: str, cap: int = MAX_INPUT_CHARS, overlap: int = CHUNK_OVERLAP
) -> list[str]:
    """Sliding windows of <= cap chars sharing `overlap` chars between
    neighbours (3C), so a fact straddling a boundary is visible from both
    sides. A single chunk when the text already fits."""
    if len(text) <= cap:
        return [text]
    step = cap - overlap
    chunks: list[str] = []
    start = 0
    while start < len(text):
        chunks.append(text[start : start + cap])
        if start + cap >= len(text):
            break
        start += step
    return chunks


def _extract_facts_chunked(transcript: str, state: dict | None = None, save=None,
                           budget: int | None = None) -> tuple[list[str] | None, int, int]:
    """Per-chunk extraction with cross-chunk dedup (3C).

    Returns (facts, chars_sent, chars_total). ``facts`` is None when ANY chunk
    failed: a partial extraction must neither be written nor advance the
    cursor — the same no-silent-loss guarantee the single-shot path had. The
    per-file fact cap applies to the aggregate.
    """
    total = len(transcript)
    facts = list(state['facts']) if state else []
    seen = {' '.join(fact.split()) for fact in facts}
    sent = 0
    offset = state['offset'] if state else 0
    chunks = _chunk_transcript(transcript)
    for position, chunk in enumerate(chunks[offset:], offset):
        if budget is not None and position - offset >= budget:
            return None, sent, total
        try:
            extracted = chat_extract_facts(chunk)
        except (TimeoutError, OSError):
            extracted = None
        if extracted is None:
            return None, sent, total
        sent += len(chunk)
        for fact in extracted:
            key = " ".join(fact.split())
            if key not in seen:
                seen.add(key)
                facts.append(fact)
        if save:
            save({'offset': position + 1, 'facts': facts[:MAX_FACTS_PER_FILE],
                  'complete': position + 1 == len(chunks)})
    return facts[:MAX_FACTS_PER_FILE], sent, total


def chat_extract_facts(transcript: str) -> list[str] | None:
    """Ask the SiliconFlow chat model to distill facts; None on any failure."""
    content = chat_completion(
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": transcript},
        ],
        temperature=0.2,
        max_tokens=1200,
    )
    if content is None:
        return None
    return _parse_facts(content)


def _hold_uncertain(vault: Path, name: str, body: str, facts: list[str]) -> None:
    for fact in facts:
        clean, uncertain = candidate_fact(fact)
        if uncertain:
            hold_fact(vault, clean, name, hashlib.sha256(body.encode()).hexdigest())


def _write_digest_facts(vault: Path, facts: list[str], origin: str = "", *, operation: str = '') -> int:
    if not facts:
        return 0
    inbox = canonical_dir(vault) / "Agent提交区"
    inbox.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    body = "\n".join(f"- {f}" for f in facts) + "\n"
    if origin:
        # 3A provenance (P0-3): the machine-readable source line review reads
        # back so a digest fact can be traced to its session archive after
        # promotion. A comment never parses as a fact line (fact_lines skips
        # it), so this cannot leak a fact into the pending list by itself.
        body = f"<!-- digest-source: {origin} -->\n" + body
    if operation:
        name = f"digest-{operation}.md"
        existing = next(archive_handoff.receipt_files(vault, name), None)
        if existing:
            if read_maybe(existing) != body:
                raise OSError('digest target changed')
        elif not atomic_create(inbox / name, body):
            raise OSError('digest creation not confirmed')
        _hold_uncertain(vault, name, body, facts)
        if not record_audit(vault, 'digest', 'digest', name, str(len(facts)), operation=operation,
                            event_key=operation, object_key=operation, reason_code='extracted'):
            raise ReceiptPending('digest receipt unavailable')
        return len(facts)
    for seq in range(1, 100):
        candidate = inbox / f"digest-{stamp}-{seq:02d}.md"
        if atomic_create(candidate, body):
            _hold_uncertain(vault, candidate.name, body, facts)
            record_audit(
                vault, "digest", "digest", candidate.name, str(len(facts)),
                operation="digest:" + (origin or candidate.name), reason_code="extracted",
            )
            return len(facts)
    return 0


class ReceiptPending(OSError):
    pass


def _gap(vault: Path, job: str, origin: str, version: str, stage: str) -> None:
    tasks.wake_failure(vault, job, tasks.wake_payload(vault, origin, version, stage))


@execution_batch
def archive_digest_batch(vault: Path, budget: int = 2, *, paths: list[Path] | None = None) -> dict:
    """Resume bounded LLM work on an archive snapshot without advancing its old date cursor."""
    with archive_handoff.claim_lock(vault):
        return _archive_batch(vault, max(0, min(budget, 2)), paths)


def _publish_archive(vault: Path, path: Path, revision: str, key: str, state: dict, result: dict) -> bool:
    relative = path.relative_to(canonical_dir(vault)).as_posix()
    origin = path.relative_to(vault).as_posix()
    state_key = 'archive_digest_batch_' + key
    offset, facts = state['offset'], state['facts']
    try:
        if revision != hookstate.transcript_version(path.absolute(), root=canonical_dir(vault)):
            raise OSError('archive changed during extraction')
        operation = archive_handoff.archive_prefix(relative) + '-' + key
        submitted = state.get('submitted')
        if submitted is None:
            submitted = [fact for fact in facts if not archive_handoff.candidate_received(vault, relative, fact)]
            set_meta(vault, state_key, json.dumps({'offset': offset, 'facts': facts, 'submitted': submitted},
                                                   ensure_ascii=False))
        if submitted:
            present = next(archive_handoff.receipt_files(vault, f'digest-{operation}.md'), None)
            if not _write_digest_facts(vault, submitted, origin, operation=operation):
                raise OSError('candidate not confirmed')
            result['written'] += int(present is None)
        if not all(archive_handoff.candidate_received(vault, relative, fact) for fact in facts):
            raise OSError('candidate receipt missing')
        set_meta(vault, state_key, json.dumps({'offset': offset, 'facts': facts, 'submitted': submitted,
                                               'done': True}, ensure_ascii=False))
    except OSError as error:
        _gap(vault, 'archive-digest', origin, key, 'receipt' if isinstance(error, ReceiptPending) else 'handoff')
        return False
    tasks.settle_wakes(vault, 'archive-digest', target=origin, version=key)
    return True


def _archive_batch(vault: Path, budget: int, paths: list[Path] | None) -> dict:
    result = {"pending": 0, "written": 0, "skipped": 0, "deferred": 0, "chunks": 0}
    files = _archive_files(vault) if paths is None else paths
    for path in files:
        relative = path.relative_to(canonical_dir(vault)).as_posix()
        origin = path.relative_to(vault).as_posix()
        try:
            archive_handoff.archive_path(vault, relative)
            revision = hookstate.transcript_version(path, root=canonical_dir(vault))
            transcript = _transcript_of(path)
            if not transcript.strip():
                raise ValueError('empty archive')
        except (OSError, ValueError, RuntimeError):
            result['skipped'] += 1
            continue
        key = hashlib.sha256((origin + "\n" + transcript).encode("utf-8")).hexdigest()[:24]
        tasks.retire_sources(vault, 'archive-digest', {origin}, version=key)
        state_key = "archive_digest_batch_" + key
        saved = get_meta(vault, state_key)
        if saved == 'done':
            continue
        chunks = _chunk_transcript(transcript)
        state = json.loads(saved) if saved else {"offset": 0, "facts": []}
        if state.get('done') and all(archive_handoff.candidate_received(vault, relative, fact)
                                     for fact in state['facts']):
            continue
        result['pending'] += 1
        if state['offset'] < len(chunks) and result['chunks'] >= budget:
            result['deferred'] += 1
            continue
        if state['offset'] < len(chunks) and not embed.configured():
            _gap(vault, 'archive-digest', origin, key, f"chunk:{state['offset']}")
            record_audit(vault, "digest", "digest", key, operation=state_key,
                         outcome="deferred", reason_code="unavailable")
            return {**result, "unavailable": True}
        offset, facts = state["offset"], state["facts"]
        for chunk in chunks[offset:offset + budget - result['chunks']]:
            result['chunks'] += 1
            try:
                extracted = chat_extract_facts(chunk)
            except OSError:
                extracted = None
            if extracted is None:
                _gap(vault, 'archive-digest', origin, key, f'chunk:{offset}')
                record_audit(vault, "digest", "digest", key, operation=state_key,
                             outcome="failed", reason_code="unavailable")
                return {**result, "skipped": 1}
            facts = list(dict.fromkeys([*facts, *extracted]))[:MAX_FACTS_PER_FILE]
            offset += 1
            set_meta(vault, state_key, json.dumps({"offset": offset, "facts": facts}, ensure_ascii=False))
        if offset < len(chunks):
            record_audit(vault, "digest", "digest", key, operation=state_key,
                         outcome="deferred", reason_code="budget")
            result['deferred'] += 1
            continue
        state.update(offset=offset, facts=facts)
        if not _publish_archive(vault, path, revision, key, state, result):
            return {**result, 'skipped': 1}
    return result


@execution_batch
def digest(vault: Path, dry_run: bool = False, limit: int = 0, source: str = "archive", *,
           budget: int | None = None, reserved: set[str] | None = None, confirmed: set[str] | None = None) -> dict:
    """Process units newer than the source's cursor. Returns a report dict."""
    if source == 'queue' and not dry_run and hookstate.queue_path(vault).is_file():
        lock_dir = hookstate.vault_dir(vault) / 'drain'
        lock_dir.mkdir(parents=True, exist_ok=True)
        with file_lock(lock_dir):
            for marker in confirmed or ():
                _mark_queue_done(vault, marker)
            return _digest(vault, dry_run, limit, source, budget, reserved)
    return _digest(vault, dry_run, limit, source)


class _DigestUnit:
    def __init__(self, vault: Path, source: str, unit: tuple, queue_paths: dict, dry_run: bool):
        self.vault = vault
        self.source = source
        self.label, self.date, self.transcript, self.origin = unit
        self.dry_run = dry_run
        self.job = 'queue-digest' if source == 'queue' else 'archive-digest'
        self.target = queue_paths[self.label] if source == 'queue' else self.origin
        self.version = hashlib.sha256((self.origin + '\n' + self.transcript).encode()).hexdigest()[:24]
        if source == 'queue' and self.target != self.origin:
            self.version = self.target
        self.operation = source + '-' + self.version
        self.state_key = 'digest_progress_' + self.operation
        self.state = None
        if not dry_run and source in ('archive', 'queue'):
            tasks.retire_sources(vault, self.job, {self.target}, version=self.version)
            saved = get_meta(vault, self.state_key)
            self.state = json.loads(saved) if saved else {'offset': 0, 'facts': []}

    def _save(self, chunk_state: dict) -> None:
        self.state.update(chunk_state)
        self.state.pop('reason', None)
        set_meta(self.vault, self.state_key, json.dumps(self.state, ensure_ascii=False))

    def process(self, report: dict, budget: int | None, cursor_key: str) -> None:
        state, label = self.state, self.label
        before = state['offset'] if state else 0
        remaining = None if budget is None else max(0, budget - report['chunks'])
        save = self._save if state is not None else None
        facts, sent, total = _extract_facts_chunked(self.transcript, state, save, remaining)
        report["charsSent"] += sent
        report["charsTotal"] += total
        if self.source == 'queue' and state is not None:
            processed = state['offset'] - before
            report['chunks'] += processed
            if facts is None and remaining == processed:
                report['deferred'] += 1
                return
            if facts is None:
                report['chunks'] += 1
        if facts is None:
            if self.source == 'queue':
                report['failed'] += 1
                if state is not None:
                    self._save({'outcome': 'failed'})
            if state is not None:
                self._gap(f"chunk:{state['offset']}")
            if not self.dry_run:
                self._audit_failure('unavailable')
            report['skipped'].append(f'{label} (chunk extraction failed, {sent}/{total} chars sent)')
            return
        if self.dry_run:
            report['facts'] += len(facts)
            print(f"[dry-run] {label}: {len(facts)} fact(s), {sent}/{total} chars sent", file=sys.stderr)
            for fact in facts[:6]:
                print(f"    - {fact[:70]}", file=sys.stderr)
            return
        if self._deliver(facts, report):
            self._acknowledge(facts, report, cursor_key)

    def _audit_failure(self, reason: str) -> None:
        target = self.origin or self.label
        record_audit(self.vault, 'digest', 'digest', '', operation='digest:' + target,
                     object_key=target, outcome='failed', reason_code=reason)

    def _gap(self, stage: str) -> None:
        if self.state is not None:
            _gap(self.vault, self.job, self.target, self.version, stage)

    def _incomplete(self, report: dict, stage: str, reason: str) -> None:
        self._gap(stage)
        if self.source == 'queue':
            report['failed'] += 1
        report['skipped'].append(f'{self.label} ({reason})')

    def _deliver(self, facts: list[str], report: dict) -> bool:
        delivered = self.state and self.state.get('delivered')
        try:
            written = 0 if delivered else _write_digest_facts(
                self.vault, facts, origin=self.origin, operation=self.operation if self.state is not None else '')
            if self.state is not None and not delivered and (written or not facts):
                self._save({'delivered': True, 'outcome': 'written' if written else 'empty'})
        except OSError as error:
            self._incomplete(report, 'receipt' if isinstance(error, ReceiptPending) else 'handoff', 'delivery incomplete')
            return False
        if facts and not written and not delivered:
            self._incomplete(report, 'handoff', 'could not write inbox')
            self._audit_failure('write_failed')
            return False
        report['written'] += int(bool(written))
        report['facts'] += written
        return True

    def _acknowledge(self, facts: list[str], report: dict, cursor_key: str) -> None:
        try:
            if self.source == 'queue':
                _mark_queue_done(self.vault, self.target)
                if not facts:
                    report['empty'] += 1
            elif not report['skipped']:
                set_meta(self.vault, cursor_key, self.date)
        except OSError:
            self._incomplete(report, 'acknowledge', 'acknowledgement incomplete')
            return
        if self.state is not None:
            tasks.settle_wakes(self.vault, self.job, target=self.target, version=self.version)


def _digest(vault: Path, dry_run: bool, limit: int, source: str, budget=None, reserved=None) -> dict:
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}, got {source!r}")
    cursor_key = STATE_CURSOR_KEY if source == "state" else CURSOR_KEY
    if source == 'queue':
        avail_files = degraded = None
        pending, queue_paths, unread, live = _queue_units(
            vault, limit, dry_run, reserved or set(), read_transcript=claude_code_transcript)
    else:
        avail_files = len(_archive_files(vault))
        pending, degraded, queue_paths = _pending_units(vault, source, cursor_key)
    if limit > 0:
        pending = pending[:limit]
    report = {
        "files": avail_files, "pending": len(pending), "written": 0, "facts": 0,
        "skipped": [], "source": source, "charsSent": 0, "charsTotal": 0,
    }
    if degraded is not None:
        return degraded
    if source == 'queue':
        report.update(unread=len(unread), empty=0, failed=0, deferred=0, chunks=0)
        report['skipped'].extend(unread.values())
        if unread:
            report['gaps'] = len(unread)
        if not dry_run:
            tasks.retire_sources(vault, 'queue-digest', live)
    if not pending:
        return report
    if not embed.configured() and not (source == 'queue' and all(not unit[2] for unit in pending)):
        report["skipped"].append("no SiliconFlow API key (digest requires it)")
        return report
    for unit in pending:
        _DigestUnit(vault, source, unit, queue_paths, dry_run).process(report, budget, cursor_key)
    return report


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="memory digest", description="extract durable facts from archived sessions")
    parser.add_argument("--vault", default=None, help="vault path (default: config/env)")
    parser.add_argument("--dry-run", action="store_true", help="preview extractions without writing to the inbox")
    parser.add_argument("--limit", type=int, default=0, help="max archive files to process per run (0 = all)")
    parser.add_argument(
        "--source",
        choices=SOURCES,
        default="archive",
        help="where to read sessions from: the Markdown archive (default), Hermes state.db, or the hook queue",
    )
    parser.add_argument(
        "--queue",
        action="store_true",
        help="drain the hook queue (UNIFIED_MEMORY_HOOK_STATE/queue.jsonl) — same as --source queue",
    )
    parser.add_argument("--off", action="store_true", help="disable the session digest")
    parser.add_argument("--on", action="store_true", help="re-enable a digest turned off with --off")
    args = parser.parse_args(argv)
    vault = Path(args.vault) if args.vault else resolve_vault()

    if args.queue and args.source != "archive":
        raise SystemExit("digest: --queue and --source are mutually exclusive")
    if args.off and args.on:
        raise SystemExit("digest: --on and --off are mutually exclusive")
    if args.off:
        _set_enabled(config_mod.default_path(), False)
        print("session digest disabled (digest.enabled=false)")
        return
    if args.on:
        # --off had no counterpart: once disabled, the only way back was to
        # hand-edit the config file that --off itself had just written.
        _set_enabled(config_mod.default_path(), True)
        print("session digest enabled (digest.enabled=true)")
        return
    if not digest_enabled(config_mod.default_path()):
        print("session digest is disabled (run `memory digest --on` to re-enable)")
        return
    source = "queue" if args.queue else args.source
    report = digest(vault, dry_run=args.dry_run, limit=args.limit, source=source)
    print(
        f"digest [{report['source']}]: {report['pending']} new unit(s), wrote "
        f"{report['written']} file(s), {report['facts']} fact(s)"
    )
    for skipped in report["skipped"]:
        print(f"  skipped: {skipped}")


if __name__ == "__main__":
    main()
