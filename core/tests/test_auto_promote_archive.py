# -*- coding: utf-8 -*-
"""auto_promote archive consistency (batch A).

The old auto_promote archived EVERY source file even when one of its facts
was queued as a conflict — the queue then referenced a submission that no
longer existed in the inbox, severing the trail a reader needs to adjudicate.
Conflicted sources now stay until fully resolved.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch
from pathlib import Path

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import promoter

from unified_memory.app.govern.queue import read_conflicts
from unified_memory.infra.vault import canonical_dir, canonical_path

class AutoPromoteArchiveTests(unittest.TestCase):
    def test_reliable_sibling_advances_but_pending_fact_stays_out_of_active_notes(self):
        from unified_memory.app.govern import queue
        source = canonical_dir(self.vault) / 'Agent提交区' / 'mixed.md'
        source.write_text('- 【待证】推测同步端口是 9099\n- 构建时必须先运行检查\n', encoding='utf-8')
        result = promoter.auto_promote_outcome(self.vault)
        self.assertEqual(result['held_evidence'], [source.name])
        self.assertEqual(len(result['promoted']), 1)
        self.assertIn('构建时必须先运行检查', canonical_path(self.vault, 'rules').read_text(encoding='utf-8'))
        self.assertNotIn('9099', canonical_path(self.vault, 'env').read_text(encoding='utf-8'))
        self.assertEqual(len(list(queue.pending_facts(self.vault))), 1)
        self.assertTrue(source.exists())
        self.assertEqual(promoter.auto_promote(self.vault, verbose=False), 0)

    def test_failed_hold_or_audit_retains_input_without_promotion(self):
        from unified_memory.app.govern import queue
        source = canonical_dir(self.vault) / 'Agent提交区' / 'weak.md'
        source.write_text('- 【待证】同步端口为 9199\n', encoding='utf-8')
        for failure in (patch.object(queue, 'record_audit', return_value=False),
                        patch.object(queue, 'atomic_write', side_effect=OSError('interrupted'))):
            with failure, self.assertRaises(OSError):
                promoter.auto_promote_outcome(self.vault)
            self.assertTrue(source.is_file())
            self.assertNotIn('9199', canonical_path(self.vault, 'env').read_text(encoding='utf-8'))
            self.assertFalse(list(queue.pending_facts(self.vault)))
        self.assertEqual(promoter.auto_promote_outcome(self.vault)['held_evidence'], [source.name])

    def test_interrupted_mixed_claim_is_restored_not_archived_on_restart(self):
        from unified_memory.app.govern import source_tx
        source = canonical_dir(self.vault) / 'Agent提交区' / 'mixed.md'
        source.write_text('- 【待证】同步端口为 9199\n- 构建时必须先检查\n', encoding='utf-8')
        with patch.object(source_tx, 'restore_claim', side_effect=OSError('interrupted')), self.assertRaises(OSError):
            promoter.auto_promote_outcome(self.vault)
        result = promoter.auto_promote_outcome(self.vault)
        self.assertTrue(source.is_file())
        self.assertEqual(result['held_evidence'], [source.name])
        self.assertFalse(result['promoted'])

    def setUp(self) -> None:
        self.vault = make_scratch_vault()

    def tearDown(self) -> None:
        destroy_scratch(self.vault)

    def test_mixed_submission_is_held_not_archived(self) -> None:
        env = canonical_path(self.vault, "env")
        env.write_text(
            env.read_text(encoding="utf-8")
            + "\n- 同步端口为 8443（写入 2026-01-01｜来源：Agent提交区/old-20260101-01.md）\n",
            encoding="utf-8",
        )
        inbox = canonical_dir(self.vault) / "Agent提交区"
        submission = inbox / "tester-20260101-01.md"
        submission.write_text(
            "- 同步端口为 9443\n"
            "- 构建产物必须经过 typecheck 才能合并\n",
            encoding="utf-8",
        )
        promoted = promoter.auto_promote(self.vault, verbose=False)
        self.assertEqual(promoted, 1)
        self.assertTrue(submission.exists(), "conflicted source must stay in the inbox")
        queued = read_conflicts(self.vault)
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0].get("新"), "同步端口为 9443")

    def test_clean_submission_still_archives(self) -> None:
        inbox = canonical_dir(self.vault) / "Agent提交区"
        submission = inbox / "tester-20260101-01.md"
        submission.write_text(
            "- 构建产物必须经过 typecheck 才能合并\n", encoding="utf-8"
        )
        promoted = promoter.auto_promote(self.vault, verbose=False)
        self.assertEqual(promoted, 1)
        self.assertFalse(submission.exists(), "clean source should be archived")
        self.assertEqual(read_conflicts(self.vault), [])

    def test_adjudication_releases_the_held_source(self) -> None:
        env = canonical_path(self.vault, "env")
        env.write_text(
            env.read_text(encoding="utf-8")
            + "\n- 同步端口为 8443（写入 2026-01-01｜来源：Agent提交区/old-20260101-01.md）\n",
            encoding="utf-8",
        )
        inbox = canonical_dir(self.vault) / "Agent提交区"
        submission = inbox / "tester-20260101-01.md"
        submission.write_text("- 同步端口为 9443\n", encoding="utf-8")
        promoter.auto_promote(self.vault, verbose=False)
        self.assertTrue(submission.exists())
        entry = read_conflicts(self.vault)[0]
        promoter.decide(self.vault, entry, "用新")
        # The decision retires the old line; the next pass finds no conflict
        # and archives the source.
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["conflicts"], 0)
        self.assertEqual(result["pending"], [])
        promoter.auto_promote(self.vault, verbose=False)
        self.assertFalse(submission.exists())

class AutoPromoteWindowTests(unittest.TestCase):
    """M02: the review -> lock window must not promote stale or archive edited sources."""

    def setUp(self) -> None:
        self.vault = make_scratch_vault()
        self.inbox = canonical_dir(self.vault) / "Agent提交区"

    def tearDown(self) -> None:
        destroy_scratch(self.vault)

    def test_auto_promote_skips_source_edited_after_review(self) -> None:
        from unittest.mock import patch
        from unified_memory.app.govern import promote as promote_mod
        from unified_memory.infra.vault import read_maybe

        src = self.inbox / "tester-20260101-01.md"
        src.write_text("- 环境路径是 C:/example/old-path\n", encoding="utf-8")
        real_review = promote_mod.review

        def review_then_edit(vault, **kwargs):
            res = real_review(vault, **kwargs)
            src.write_text("- 环境路径是 C:/example/new-path\n", encoding="utf-8")
            return res

        with patch.object(promote_mod, "review", side_effect=review_then_edit):
            n = promoter.auto_promote(self.vault, verbose=False)

        self.assertEqual(n, 0)
        self.assertNotIn("old-path", read_maybe(canonical_path(self.vault, "env")))
        self.assertTrue(src.is_file())
        self.assertIn("new-path", read_maybe(src))
        self.assertFalse((self.inbox / "已处理" / src.name).exists())

        # A fresh pass promotes the new content and archives it.
        n2 = promoter.auto_promote(self.vault, verbose=False)
        self.assertEqual(n2, 1)
        self.assertIn("new-path", read_maybe(canonical_path(self.vault, "env")))
        self.assertFalse(src.exists())

    def test_accept_refuses_when_source_changed_after_review(self) -> None:
        from unittest.mock import patch
        from unified_memory.app.govern import promote as promote_mod
        from unified_memory.infra.vault import read_maybe

        name = "tester-20260101-01.md"
        src = self.inbox / name
        src.write_text("- 环境路径是 C:/example/old-path\n", encoding="utf-8")
        real_review = promote_mod.review

        def review_then_edit(vault, **kwargs):
            res = real_review(vault, **kwargs)
            src.write_text("- 环境路径是 C:/example/new-path\n", encoding="utf-8")
            return res

        with patch.object(promote_mod, "review", side_effect=review_then_edit):
            result = promoter.accept(self.vault, name)

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "changed")
        self.assertNotIn("old-path", read_maybe(canonical_path(self.vault, "env")))
        self.assertTrue(src.is_file())
        self.assertFalse((self.inbox / "已处理" / name).exists())

        again = promoter.accept(self.vault, name)
        self.assertTrue(again["ok"], again)
        self.assertIn("new-path", read_maybe(canonical_path(self.vault, "env")))
        self.assertFalse(src.exists())


class AutoPromoteStatusSummaryTests(unittest.TestCase):
    """P2-7: schedule stamp and summary match completed/partial/stale/zero."""

    def setUp(self) -> None:
        self.vault = make_scratch_vault()
        self.inbox = canonical_dir(self.vault) / "Agent提交区"

    def tearDown(self) -> None:
        destroy_scratch(self.vault)

    def _schedule(self):
        from unified_memory.infra.schedule import read_schedule_state

        return read_schedule_state(self.vault)

    def test_all_stale_auto_does_not_stamp_and_names_the_source(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from unified_memory.app.govern import promote as promote_mod

        src = self.inbox / "tester-20260101-01.md"
        src.write_text("- 环境路径是 C:/example/old-path\n", encoding="utf-8")
        real_review = promote_mod.review

        def review_then_edit(vault, **kwargs):
            res = real_review(vault, **kwargs)
            src.write_text("- 环境路径是 C:/example/new-path\n", encoding="utf-8")
            return res

        buf = io.StringIO()
        with patch.object(promote_mod, "review", side_effect=review_then_edit), redirect_stdout(buf):
            n = promoter.auto_promote(self.vault, verbose=True)
        self.assertEqual(n, 0)
        self.assertNotIn("last_promote", self._schedule())
        out = buf.getvalue()
        self.assertIn("re-review", out)
        self.assertIn(src.name, out)
        self.assertIn("changed", out)

    def test_partial_stale_auto_stamps_and_names_changed_source(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from unified_memory.app.govern import promote as promote_mod

        good = self.inbox / "tester-20260101-01.md"
        bad = self.inbox / "tester-20260101-02.md"
        good.write_text("- 环境路径是 C:/example/good-path\n", encoding="utf-8")
        bad.write_text("- 备份目录是 D:/backups\n", encoding="utf-8")
        real_review = promote_mod.review

        def review_then_edit(vault, **kwargs):
            res = real_review(vault, **kwargs)
            bad.write_text("- 备份目录是 E:/replaced\n", encoding="utf-8")
            return res

        buf = io.StringIO()
        with patch.object(promote_mod, "review", side_effect=review_then_edit), redirect_stdout(buf):
            n = promoter.auto_promote(self.vault, verbose=True)
        self.assertEqual(n, 1)
        self.assertIn("last_promote", self._schedule())
        out = buf.getvalue()
        self.assertIn(good.name, out)
        self.assertIn(bad.name, out)
        self.assertIn("re-review", out)
        self.assertTrue(bad.is_file())
        self.assertIn("E:/replaced", bad.read_text(encoding="utf-8"))

    def test_zero_changes_and_all_conflict_auto_stamp_with_reasons(self) -> None:
        import io
        from contextlib import redirect_stdout

        ui = canonical_path(self.vault, "ui")
        ui.write_text(ui.read_text(encoding="utf-8") + "\n- prefers dark theme in the UI（写入 2026-08-01｜来源：Agent提交区/x.md）\n", encoding="utf-8")
        dup = self.inbox / "tester-20260101-01.md"
        dup.write_text("- prefers dark theme in the UI\n", encoding="utf-8")
        buf = io.StringIO()
        with redirect_stdout(buf):
            n = promoter.auto_promote(self.vault, verbose=True)
        self.assertEqual(n, 0)
        self.assertIn("last_promote", self._schedule())
        self.assertIn(dup.name, buf.getvalue())
        self.assertFalse(dup.exists())

    def test_all_conflict_auto_stamps_and_holds_source(self) -> None:
        import io
        from contextlib import redirect_stdout

        env = canonical_path(self.vault, "env")
        env.write_text(env.read_text(encoding="utf-8") + "\n- 同步端口为 8443（写入 2026-01-01｜来源：Agent提交区/old.md）\n", encoding="utf-8")
        conflict = self.inbox / "tester-20260101-01.md"
        conflict.write_text("- 同步端口为 9443\n", encoding="utf-8")
        buf = io.StringIO()
        with redirect_stdout(buf):
            n = promoter.auto_promote(self.vault, verbose=True)
        self.assertEqual(n, 0)
        self.assertTrue(conflict.is_file())
        self.assertIn("last_promote", self._schedule())
        self.assertIn(conflict.name, buf.getvalue())
        self.assertIn("conflict", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
