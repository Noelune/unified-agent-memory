# -*- coding: utf-8 -*-
"""P3: read-only verbs leave every byte, mtime and directory exactly as found.

The snapshot covers the whole temp world: vault, index dir, journal dir,
retry-queue state dir and hook dir. A positive control proves the snapshot
would notice: the old write-mode review changes the index and the conflict
queue.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p3_support as s  # noqa: E402

from unified_memory import promoter  # noqa: E402


class DryRunZeroWriteTest(unittest.TestCase):
    def setUp(self):
        self.root = s.Root()
        self.addCleanup(self.root.cleanup)
        self.root.pin_in_process(self)
        self.root.seed()
        self.config = self.root.write_config()

    def _world(self):
        p = self.root.path
        return s.snapshot(p / "vault", p / "index", p / "journal", p / "state", p / "hook", p / "home")

    def _zero_write(self, *argv: str, expect_code: int = 0) -> dict:
        before = self._world()
        code, out, err = s.run_main("--config", str(self.config), *argv, "--json")
        self.assertEqual(code, expect_code, (argv, out, err))
        self.assertEqual(s.diff(before, self._world()), [], argv)
        return s.envelope(out)

    def test_promote_dry_run_counts_every_kind_and_writes_nothing(self):
        # cross-document conflict: the old value sits in the rules note, the new
        # fact classifies into the env note
        rules = self.root.vault / s.CTX / "工程执行规则.md"
        rules.write_text(rules.read_text(encoding="utf-8") + "- 监听端口为 5000（写入 2026-12-01｜来源：seed）\n",
                         encoding="utf-8", newline="\n")
        self.root.submit("cindy-20261222-100200-01.md", ["监听端口为 6000"])
        env = self._zero_write("promote", "--dry-run")
        data = env["data"]
        self.assertEqual(env["status"], "ok")
        self.assertEqual(data["duplicates"], 1)
        self.assertEqual(data["conflicts"], 2)
        self.assertEqual(data["cross_conflicts"], 1)
        self.assertEqual(data["unclassified"], 1)
        self.assertEqual(data["candidates"], 3)
        self.assertEqual(data["index"], "missing")
        self.assertFalse(data["journal_pending_intent"])
        self.assertEqual(len(data["sources"]), 3)
        self.assertEqual(sorted(data["conflicted_sources"]),
                         ["cindy-20261222-100200-01.md", "claude-20261222-100100-01.md"])
        text = s.json.dumps(env, ensure_ascii=False)
        for fact in s.NEW_FACTS + [s.CONFLICT_FACT, s.UNCLASSIFIED_FACT]:
            self.assertNotIn(fact, text, "the dry-run report must not carry fact text")
        self.assertNotIn(str(self.root.path), text)

    def test_two_dry_runs_give_identical_results(self):
        first = self._zero_write("promote")
        second = self._zero_write("promote")
        self.assertEqual(first, second)

    def test_dry_run_with_existing_index_and_journal_is_still_zero_write(self):
        code, out, err = s.run_main("--config", str(self.config), "promote", "--apply", "--json")
        self.assertIn(code, (0, 4), err)
        self.root.submit("codex-20261222-110000-01.md", ["用户偏好：代码注释使用中文"])
        self.assertTrue(any((self.root.path / "index").iterdir()))
        self.assertTrue(any((self.root.path / "journal").iterdir()))
        env = self._zero_write("promote")
        self.assertEqual(env["data"]["index"], "readable")
        self._zero_write("forget")
        self._zero_write("forget", "--dry-run")

    def test_empty_inbox_is_nothing_due_and_zero_write(self):
        for path in (self.root.vault / s.CTX / "Agent提交区").glob("*-2026*.md"):
            path.unlink()
        env = self._zero_write("promote")
        self.assertEqual(env["status"], "nothing_due")
        self.assertEqual(env["data"]["candidates"], 0)

    def test_corrupt_input_is_reported_not_written(self):
        inbox = self.root.vault / s.CTX / "Agent提交区"
        (inbox / "codex-20261222-120000-01.md").write_bytes(b"- \xff\xfe\x00broken\n\x00\x00")
        (inbox / "codex-20261222-120100-01.md").write_bytes(b"")
        state = self.root.vault / s.CTX / "调度状态.json"
        state.write_text("{not json", encoding="utf-8")
        env = self._zero_write("promote")
        self.assertIn("codex-20261222-120000-01.md", env["data"]["sources"])
        self._zero_write("forget")
        env = self._zero_write("validate")
        self.assertIn("schedule-state-corrupt", [p["code"] for p in env["data"]["problems"]])

    def test_read_only_verbs_are_zero_write(self):
        self._zero_write("validate")
        self._zero_write("queue")
        self._zero_write("maintain", "backfill")
        self._zero_write("maintain", "queue-digest")
        self._zero_write("adapters", "run", "session-archive-candidates")
        self._zero_write("adapters", "run", "repair-existing")

    def test_promoter_review_dry_run_is_zero_write(self):
        before = self._world()
        with s.redirect_stdout(s.io.StringIO()):
            promoter.main(["--vault", str(self.root.vault), "--dry-run"])
        self.assertEqual(s.diff(before, self._world()), [])

    def test_positive_control_write_mode_review_is_detected(self):
        before = self._world()
        promoter.review(self.root.vault, verbose=False)
        changed = s.diff(before, self._world())
        self.assertTrue(any(k.startswith("index/") for k in changed), changed)
        self.assertTrue(any("事实冲突待裁决.md" in k for k in changed), changed)


if __name__ == "__main__":
    unittest.main()
