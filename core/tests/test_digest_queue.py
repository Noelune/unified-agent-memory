# -*- coding: utf-8 -*-
"""Tests for the hook-queue write path (batch E3): the Claude Code transcript
adapter and digest --queue.

The live LLM is never called (chat_extract_facts is patched); the real
~/.unified-memory.yaml, the real hook-state dir and the real vault are never
touched — queue/state live in a temp dir, the vault is a scratch one.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault

from unified_memory.infra.transcripts.claude_code import claude_code_transcript
from unified_memory.infra import config, hookstate
from unified_memory.app.ingest import digest as digest_mod
from unified_memory.app.lifecycle import maintenance, tasks
from unified_memory.infra.vault import canonical_dir, read_maybe

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] / "integrations" / "hooks"), *sys.path]):
    import memory_hook

class TranscriptAdapterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="um-transcript-"))

    def _write(self, lines: list[str]) -> Path:
        path = self.tmp / "t.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_user_assistant_lines_become_a_transcript(self):
        path = self._write([
            '{"type":"user","message":{"content":[{"type":"text","text":"把同步端口改一下"}]}}',
            '{"type":"assistant","message":{"content":[{"type":"text","text":"已把同步端口改为 9443"}]}}',
        ])
        text = claude_code_transcript(path)
        self.assertIn("用户: 把同步端口改一下", text)
        self.assertIn("助手: 已把同步端口改为 9443", text)

    def test_array_content_joins_text_blocks(self):
        path = self._write([
            '{"type":"assistant","message":{"content":[{"type":"text","text":"第一段"},'
            '{"type":"tool_use","name":"x"},{"type":"text","text":"第二段"}]}}',
        ])
        text = claude_code_transcript(path)
        self.assertIn("第一段", text)
        self.assertIn("第二段", text)
        self.assertNotIn("tool_use", text)

    def test_bad_and_non_conversation_lines_are_skipped(self):
        path = self._write([
            "{not json at all",
            '{"type":"summary","summary":"无关行"}',
            "42",
            '{"type":"user","message":{"content":"纯字符串内容也可以"}}',
        ])
        text = claude_code_transcript(path)
        self.assertNotIn("not json", text)
        self.assertNotIn("无关行", text)
        self.assertIn("纯字符串内容也可以", text)

    def test_every_produced_line_is_redacted(self):
        path = self._write([
            '{"type":"user","message":{"content":[{"type":"text","text":"我的 api_key=qwertyuiop123 记得别提交"}]}}',
        ])
        text = claude_code_transcript(path)
        self.assertNotIn("qwertyuiop123", text)
        self.assertIn("api_key=<REDACTED>", text)

class VaultQueueIsolationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="um-hook-isolation-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / "hooks"
        self.state.mkdir()
        self.config_path = self.root / "config.yaml"
        self.transcript = self.root / "session.jsonl"
        self.transcript.write_text(
            '{"type":"user","message":{"content":"决定把缓存目录迁到 D 盘"}}\n'
            '{"type":"assistant","message":{"content":"已迁移完成"}}\n', encoding="utf-8",
        )
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        environment = patch.dict(os.environ, {
            "UNIFIED_MEMORY_HOOK_STATE": str(self.state),
            "UNIFIED_MEMORY_CONFIG": str(self.config_path),
        })
        environment.start()
        self.addCleanup(environment.stop)
        default = patch.object(config, "DEFAULT_VAULT", self.root / "uninitialized")
        default.start()
        self.addCleanup(default.stop)
        configured = patch("unified_memory.infra.providers.embed.configured", return_value=True)
        configured.start()
        self.addCleanup(configured.stop)
        extraction = patch.object(digest_mod, "chat_extract_facts", return_value=["缓存目录已迁移到 D 盘"])
        self.extract = extraction.start()
        self.addCleanup(extraction.stop)

    def _enqueue(self, vault: Path | None) -> None:
        os.environ.pop(config.VAULT_ENV, None)
        if vault is not None:
            self.config_path.write_text(f"vault: {vault}\n", encoding="utf-8")
            self.assertEqual(config.resolve_vault(), vault)
        payload = {"session_id": "session-1", "transcript_path": str(self.transcript)}
        self.assertEqual(memory_hook.handle("session-end", payload, ""), "")

    def _drain(self, vault: Path) -> tuple[int, int]:
        report = digest_mod.digest(vault, source="queue")
        return report["pending"], report["written"]

    def test_other_vault_cannot_preview_or_consume_first(self):
        other = make_scratch_vault()
        self.addCleanup(destroy_scratch, other)
        self._enqueue(self.vault)
        self.assertEqual(tasks.queue_view(self.vault)[1]["hook_queue_pending"], 1)
        with self.subTest(check="queue view"):
            self.assertEqual(tasks.queue_view(other)[1]["hook_queue_pending"], 0)
        with self.subTest(check="maintenance preview"):
            self.assertEqual(maintenance.queue_digest_job(other, apply=False)[1]["pending"], 0)
        with self.subTest(check="digest preview"):
            self.assertEqual(digest_mod.digest(other, source="queue", dry_run=True)["pending"], 0)
        with self.subTest(check="other drain"):
            self.assertEqual(self._drain(other), (0, 0))
        with self.subTest(check="no model disclosure"):
            self.extract.assert_not_called()
        self.extract.reset_mock()
        self.assertEqual(self._drain(self.vault), (1, 1))
        self.extract.assert_called_once()

    def test_relative_transcript_path_is_pinned_before_consume_changes_cwd(self):
        first = self.root / "cwd-a"
        second = self.root / "cwd-b"
        first.mkdir()
        second.mkdir()
        (first / "session.jsonl").write_text(
            '{"type":"user","message":{"content":"来自 A 工作目录"}}\n',
            encoding="utf-8",
        )
        (second / "session.jsonl").write_text(
            '{"type":"user","message":{"content":"来自 B 工作目录"}}\n',
            encoding="utf-8",
        )
        self.config_path.write_text(f"vault: {self.vault}\n", encoding="utf-8")
        previous = os.getcwd()
        try:
            os.chdir(first)
            memory_hook.handle(
                "session-end",
                {"session_id": "relative", "transcript_path": "session.jsonl"},
                "",
            )
            queued = json.loads(hookstate.queue_path(self.vault).read_text(encoding="utf-8"))
            self.assertEqual(Path(queued["path"]), (first / "session.jsonl").resolve())
            os.chdir(second)
            report = digest_mod.digest(self.vault, source="queue")
        finally:
            os.chdir(previous)
        self.assertEqual((report["pending"], report["written"]), (1, 1))
        self.assertIn("来自 A 工作目录", self.extract.call_args.args[0])
        self.assertNotIn("来自 B 工作目录", self.extract.call_args.args[0])

    def test_same_transcript_is_consumed_once_per_vault(self):
        other = make_scratch_vault()
        self.addCleanup(destroy_scratch, other)
        for vault in (self.vault, other):
            self._enqueue(vault)
            self.assertEqual(self._drain(vault), (1, 1))
            self.assertEqual(self._drain(vault), (0, 0))
        self.assertEqual(self.extract.call_count, 2)

    def test_vault_alias_shares_queue_and_done(self):
        alias = self.root / "alias"
        try:
            alias.symlink_to(self.vault, target_is_directory=True)
        except (OSError, NotImplementedError):
            alias = self.vault / ".." / self.vault.name
        self._enqueue(alias)
        self.assertEqual(self._drain(self.vault), (1, 1))
        self.assertEqual(self._drain(alias), (0, 0))
        self.extract.assert_called_once()

    def test_legacy_files_are_ignored_and_byte_preserved(self):
        legacy = self.root / "legacy.jsonl"
        legacy.write_bytes(self.transcript.read_bytes())
        queue = self.state / "queue.jsonl"
        done = self.state / "queue.done"
        original_queue = (json.dumps({"path": str(legacy), "session_id": "old"}) + "\r\n").encode()
        original_done = f"{self.transcript}\r\n".encode()
        queue.write_bytes(original_queue)
        done.write_bytes(original_done)
        with self.subTest(check="no legacy pending"):
            self.assertEqual(tasks.queue_view(self.vault)[1]["hook_queue_pending"], 0)
        self._enqueue(self.vault)
        with self.subTest(check="legacy done does not suppress new work"):
            self.assertEqual(self._drain(self.vault), (1, 1))
        with self.subTest(check="legacy queue unchanged"):
            self.assertEqual(queue.read_bytes(), original_queue)
        with self.subTest(check="legacy done unchanged"):
            self.assertEqual(done.read_bytes(), original_done)

    def test_missing_config_does_not_enqueue(self):
        self._enqueue(None)
        self.assertEqual(list(self.state.rglob("queue.jsonl")), [])
        self.assertEqual(list(self.state.rglob("queue.done")), [])


class DigestQueueTest(unittest.TestCase):
    def test_unread_input_is_not_a_successful_empty_extraction(self):
        transcript = self._transcript()
        self._seed_queue(transcript)
        transcript.write_text('{broken json\n', encoding='utf-8')
        with patch.object(digest_mod.embed, 'configured', return_value=True), \
                patch.object(digest_mod, 'chat_extract_facts', return_value=[]) as extract:
            unread = digest_mod.digest(self.vault, source='queue')
            self.assertEqual((unread['unread'], unread['empty']), (1, 0))
            extract.assert_not_called()
            self.assertFalse(hookstate.done_path(self.vault).exists())
            self._transcript()
            empty = digest_mod.digest(self.vault, source='queue')
            self.assertEqual((empty['unread'], empty['empty'], empty['written']), (0, 1, 0))
            self.assertEqual(tasks.hook_queue_pending(self.vault), 0)
            self.assertEqual(digest_mod.digest(self.vault, source='queue')['pending'], 0)
            extract.assert_called_once()

    def test_duplicate_legacy_rows_share_one_delivery_and_one_done_marker(self):
        self._seed_queue(self._transcript())
        queue = hookstate.queue_path(self.vault)
        queue.write_text(queue.read_text(encoding='utf-8') * 2, encoding='utf-8')
        self.assertEqual(tasks.hook_queue_pending(self.vault), 1)
        with patch.object(digest_mod.embed, 'configured', return_value=True), \
                patch.object(digest_mod, 'chat_extract_facts', return_value=['sample']) as extract:
            self.assertEqual(digest_mod.digest(self.vault, source='queue')['written'], 1)
            extract.assert_called_once()
        self.assertEqual(len(hookstate.done_path(self.vault).read_text().splitlines()), 1)

    def test_receipt_and_done_failures_resume_only_the_missing_step(self):
        self._seed_queue(self._transcript())
        with patch.object(digest_mod.embed, 'configured', return_value=True), \
                patch.object(tasks.time, 'time', return_value=1800000000), \
                patch.object(digest_mod, 'chat_extract_facts', return_value=['sample']) as extract, \
                patch.object(digest_mod, 'atomic_create', wraps=digest_mod.atomic_create) as create:
            with patch.object(digest_mod, 'record_audit', return_value=False):
                self.assertTrue(digest_mod.digest(self.vault, source='queue')['skipped'])
            with patch.object(digest_mod, '_mark_queue_done', side_effect=OSError()):
                self.assertTrue(digest_mod.digest(self.vault, source='queue')['skipped'])
            self.assertFalse(digest_mod.digest(self.vault, source='queue')['skipped'])
            extract.assert_called_once()
            create.assert_called_once()
        self.assertTrue(hookstate.done_path(self.vault).exists())

    def test_missing_reference_is_quarantined_and_disabled_digest_does_not_wake(self):
        path = self._transcript()
        self._seed_queue(path)
        with patch.object(digest_mod.embed, 'configured', return_value=True), \
                patch.object(tasks.time, 'time', return_value=1800000000), \
                patch.object(digest_mod, 'chat_extract_facts', return_value=None) as extract:
            digest_mod.digest(self.vault, source='queue')
            with patch.object(maintenance, 'digest_enabled', return_value=False):
                self.assertEqual(maintenance.queue_digest_job(self.vault, True)[0], 'nothing_due')
            path.rename(path.with_suffix('.moved'))
            self.assertEqual(digest_mod.digest(self.vault, source='queue')['gaps'], 1)
            extract.assert_called_once()
            self.assertFalse(tasks.due(self.vault, 1800000600))

    def setUp(self):
        self.vault = make_scratch_vault()
        self.state = Path(tempfile.mkdtemp(prefix="um-queue-"))
        self._env = patch.dict(os.environ, {"UNIFIED_MEMORY_HOOK_STATE": str(self.state)})
        self._env.start()
        os.environ.pop("UNIFIED_MEMORY_HOOK_RECALL_MODE", None)

    def tearDown(self):
        self._env.stop()
        destroy_scratch(self.vault)

    def _seed_queue(self, transcript: Path) -> None:
        hookstate.queue_path(self.vault).parent.mkdir(parents=True, exist_ok=True)
        hookstate.queue_path(self.vault).write_text(
            json.dumps({"ts": "2026-10-31T12:00:00", "source": "clear",
                        "path": str(transcript), "vault_id": hookstate.vault_id(self.vault),
                        "session_id": "s1"}) + "\n",
            encoding="utf-8",
        )

    def _transcript(self, name: str = "t.jsonl") -> Path:
        path = self.state / name
        path.write_text(
            '{"type":"user","message":{"content":[{"type":"text","text":"决定把缓存目录迁到 D 盘"}]}}\n'
            '{"type":"assistant","message":{"content":[{"type":"text","text":"已迁移完成"}]}}\n',
            encoding="utf-8",
        )
        return path

    def test_queue_drain_writes_inbox_and_marks_done(self):
        transcript = self._transcript()
        self._seed_queue(transcript)
        with patch("unified_memory.infra.providers.embed.configured", return_value=True), patch(
            "unified_memory.app.ingest.digest.chat_extract_facts",
            return_value=["缓存目录已迁移到 D 盘"],
        ):
            report = digest_mod.digest(self.vault, source="queue")
        self.assertEqual(report["source"], "queue")
        self.assertEqual(report["pending"], 1)
        self.assertEqual(report["written"], 1)
        inbox = canonical_dir(self.vault) / "Agent提交区"
        self.assertEqual(len(list(inbox.glob("digest-*.md"))), 1)
        self.assertIn(str(transcript), read_maybe(hookstate.done_path(self.vault)))

    def test_queue_drain_is_idempotent(self):
        transcript = self._transcript()
        self._seed_queue(transcript)
        with patch("unified_memory.infra.providers.embed.configured", return_value=True), patch(
            "unified_memory.app.ingest.digest.chat_extract_facts",
            return_value=["缓存目录已迁移到 D 盘"],
        ):
            digest_mod.digest(self.vault, source="queue")
            report = digest_mod.digest(self.vault, source="queue")
        # Second run: the done file filters the path, so nothing is re-extracted.
        self.assertEqual(report["pending"], 0)
        inbox = canonical_dir(self.vault) / "Agent提交区"
        self.assertEqual(len(list(inbox.glob("digest-*.md"))), 1)

    def test_dry_run_neither_writes_nor_marks_done(self):
        transcript = self._transcript()
        self._seed_queue(transcript)
        with patch("unified_memory.infra.providers.embed.configured", return_value=True), patch(
            "unified_memory.app.ingest.digest.chat_extract_facts",
            return_value=["缓存目录已迁移到 D 盘"],
        ):
            report = digest_mod.digest(self.vault, dry_run=True, source="queue")
        self.assertEqual(report["facts"], 1)
        self.assertEqual(report["written"], 0)
        inbox = canonical_dir(self.vault) / "Agent提交区"
        self.assertEqual(list(inbox.glob("digest-*.md")), [])
        self.assertFalse(hookstate.done_path(self.vault).exists())

    def test_bad_entries_are_skipped_and_counted(self):
        transcript = self._transcript()
        hookstate.queue_path(self.vault).parent.mkdir(parents=True, exist_ok=True)
        hookstate.queue_path(self.vault).write_text(
            "{broken json\n"
            + json.dumps({"ts": "2026-10-31T12:00:00", "path": str(transcript),
                          "vault_id": hookstate.vault_id(self.vault), "source": "clear"}) + "\n"
            + json.dumps({"ts": "2026-10-31T12:01:00", "path": "/no/such/transcript.jsonl"}) + "\n",
            encoding="utf-8",
        )
        with patch("unified_memory.infra.providers.embed.configured", return_value=True), patch(
            "unified_memory.app.ingest.digest.chat_extract_facts",
            return_value=["缓存目录已迁移到 D 盘"],
        ):
            report = digest_mod.digest(self.vault, source="queue")
        # The broken line is dropped at parse; the missing transcript is
        # filtered at collection (both never reach the extraction loop).
        self.assertEqual(report["pending"], 1)
        self.assertEqual(report["written"], 1)

    def test_wrong_vault_entry_is_retained_and_not_consumed(self):
        other = make_scratch_vault()
        self.addCleanup(destroy_scratch, other)
        transcript = self._transcript()
        queue = hookstate.queue_path(self.vault)
        queue.parent.mkdir(parents=True, exist_ok=True)
        queue.write_text(
            json.dumps({
                "ts": "2026-10-31T12:00:00",
                "path": str(transcript),
                "vault_id": hookstate.vault_id(other),
                "session_id": "wrong-vault",
            }) + "\n",
            encoding="utf-8",
        )
        before = queue.read_bytes()
        with patch("unified_memory.infra.providers.embed.configured", return_value=True), patch(
            "unified_memory.app.ingest.digest.chat_extract_facts",
            return_value=["不应被处理"],
        ) as extract:
            report = digest_mod.digest(self.vault, source="queue")
        self.assertEqual((report["pending"], report["written"]), (0, 0))
        extract.assert_not_called()
        self.assertEqual(queue.read_bytes(), before)
        self.assertFalse(hookstate.done_path(self.vault).exists())
        self.assertEqual(tasks.hook_queue_pending(self.vault), 0)

    def test_extraction_failure_leaves_entry_unmarked(self):
        transcript = self._transcript()
        self._seed_queue(transcript)
        with patch("unified_memory.infra.providers.embed.configured", return_value=True), patch(
            "unified_memory.app.ingest.digest.chat_extract_facts",
            return_value=None,
        ):
            report = digest_mod.digest(self.vault, source="queue")
        # 3C names the failure and how far it got: the message is informational
        # (the contract is the STATE — entry unmarked, cursor untouched), so the
        # wording may carry more detail than the old bare label.
        self.assertEqual(len(report["skipped"]), 1)
        self.assertIn(f"claude-code {transcript.name}", report["skipped"][0])
        self.assertIn("chunk extraction failed", report["skipped"][0])
        self.assertFalse(hookstate.done_path(self.vault).exists())
        # A later successful run can still process it.
        with patch("unified_memory.infra.providers.embed.configured", return_value=True), patch(
            "unified_memory.app.ingest.digest.chat_extract_facts",
            return_value=["缓存目录已迁移到 D 盘"],
        ):
            report = digest_mod.digest(self.vault, source="queue")
        self.assertEqual(report["written"], 1)

    def test_archive_cursor_is_never_touched_by_queue_mode(self):
        transcript = self._transcript()
        self._seed_queue(transcript)
        with patch("unified_memory.infra.providers.embed.configured", return_value=True), patch(
            "unified_memory.app.ingest.digest.chat_extract_facts",
            return_value=["缓存目录已迁移到 D 盘"],
        ):
            digest_mod.digest(self.vault, source="queue")
        from unified_memory.infra.store import get_meta

        self.assertEqual(get_meta(self.vault, "digest_cursor"), "")
        self.assertEqual(get_meta(self.vault, "digest_cursor_state"), "")
