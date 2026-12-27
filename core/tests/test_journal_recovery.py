# -*- coding: utf-8 -*-
"""Journal recovery (batch B): a crash between intent and commit must not
leave canonical notes half-written.

infra.vault.apply writes `intent` before the first file and `commit` after the
last; recover() rolls an uncommitted intent back to before_text. These tests
rebind the journal base to a temp dir and exercise recover() and apply()
directly — no real vault, no real ~/.unified-memory.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_common import destroy_scratch, make_scratch_vault
from unified_memory.domain.model import Change, ChangeSet
from unified_memory.infra import journal, vault as vault_mod


class JournalRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self._tmp.name) / "vault"
        (self.vault / "50-Agent-Context").mkdir(parents=True)
        self.note = self.vault / "50-Agent-Context" / "我的偏好摘要.md"
        self.note.write_text("- 原有事实一条\n", encoding="utf-8")
        self._base = journal.JOURNAL_BASE
        journal.JOURNAL_BASE = Path(self._tmp.name) / "journal"

    def tearDown(self) -> None:
        journal.JOURNAL_BASE = self._base
        self._tmp.cleanup()

    def _changeset(self) -> ChangeSet:
        return ChangeSet(
            actor="test", reason="recover",
            changes=(
                Change(op="rewrite_doc", doc=self.note,
                       before_text="- 原有事实一条\n",
                       after_text="- 原有事实一条\n- 新增事实\n"),
            ),
        )

    def test_committed_apply_writes_intent_then_commit(self) -> None:
        vault_mod.apply(self.vault, self._changeset())
        self.assertIn("- 新增事实", self.note.read_text(encoding="utf-8"))
        records = journal._read(journal.journal_path(self.vault))
        self.assertEqual([r["kind"] for r in records], ["intent", "commit"])
        self.assertEqual(records[0]["changes"][0]["after_text"],
                         "- 原有事实一条\n- 新增事实\n")
        # Recovery after a clean commit does nothing.
        report = journal.recover(self.vault)
        self.assertFalse(report["recovered"])
        self.assertIn("- 新增事实", self.note.read_text(encoding="utf-8"))

    def test_crash_before_any_write_rolls_nothing(self) -> None:
        # Intent recorded, process died before the first file write.
        journal.write_intent(self.vault, self._changeset())
        report = journal.recover(self.vault)
        self.assertTrue(report["recovered"])
        self.assertEqual(report["restored"], 0)  # current == before: nothing to undo
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- 原有事实一条\n")

    def test_crash_mid_apply_restores_before_text(self) -> None:
        # Intent recorded, the file was already rewritten, then the process
        # died before the commit. Recovery must undo the applied write.
        self._interrupt_before_commit(self._changeset())
        report = journal.recover(self.vault)
        self.assertTrue(report["recovered"])
        self.assertEqual(report["restored"], 1)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- 原有事实一条\n")

    def _interrupt_before_commit(self, changeset: ChangeSet) -> None:
        journal.write_intent(self.vault, changeset)
        for change in changeset.changes:
            vault_mod.atomic_write(change.doc, change.after_text)

    def test_recovery_preserves_external_edit_and_pending_intent(self) -> None:
        self._interrupt_before_commit(self._changeset())
        pending = journal.pending_intent(self.vault)
        external = b"external edit\r\n"
        self.note.write_bytes(external)

        with vault_mod.file_lock(self.vault), self.subTest("report conflict"):
            with self.assertRaises(RuntimeError):
                journal.recover(self.vault)
        with self.subTest("preserve external bytes"):
            self.assertEqual(self.note.read_bytes(), external)
        with self.subTest("leave intent pending"):
            self.assertEqual(journal.pending_intent(self.vault), pending)
        with self.subTest("no rollback marker"):
            records = journal._read(journal.journal_path(self.vault))
            self.assertEqual([record["kind"] for record in records], ["intent"])

    def test_late_conflict_prevents_partial_rollback(self) -> None:
        first = self._changeset().changes[0]
        second = self.note.with_name("second.md")
        second.write_bytes(b"before\n")
        self._interrupt_before_commit(ChangeSet(
            actor="test", reason="recover",
            changes=(first, Change(op="rewrite_doc", doc=second,
                                   before_text="before\n", after_text="after\n")),
        ))
        second.write_bytes(b"external edit\n")

        with vault_mod.file_lock(self.vault), self.subTest("report conflict"):
            with self.assertRaises(RuntimeError):
                journal.recover(self.vault)
        with self.subTest("first file still matches after"):
            self.assertEqual(self.note.read_bytes(), first.after_text.encode("utf-8"))
        with self.subTest("second file still has external edit"):
            self.assertEqual(second.read_bytes(), b"external edit\n")

    def test_external_edit_during_rollback_stops_before_second_restore(self) -> None:
        second = self.note.with_name("second.md")
        second.write_bytes(b"before second\n")
        changeset = ChangeSet(
            actor="test", reason="recover",
            changes=(
                self._changeset().changes[0],
                Change(op="rewrite_doc", doc=second,
                       before_text="before second\n", after_text="after second\n"),
            ),
        )
        self._interrupt_before_commit(changeset)
        pending = journal.pending_intent(self.vault)
        original_restore = journal._restore

        def restore_then_edit(*args, **kwargs):
            original_restore(*args, **kwargs)
            if args[0] == self.note:
                second.write_bytes(b"external edit during rollback\n")

        with mock.patch.object(journal, "_restore", side_effect=restore_then_edit):
            with self.assertRaisesRegex(RuntimeError, "journal recovery conflict"):
                journal.recover(self.vault)

        self.assertEqual(self.note.read_text(encoding="utf-8"), "- 原有事实一条\n")
        self.assertEqual(second.read_bytes(), b"external edit during rollback\n")
        self.assertEqual(journal.pending_intent(self.vault), pending)
        records = journal._read(journal.journal_path(self.vault))
        self.assertEqual([record["kind"] for record in records], ["intent"])

    def test_apply_blocks_new_intent_when_created_file_was_edited(self) -> None:
        created = self.note.with_name("created.md")
        self._interrupt_before_commit(ChangeSet(
            actor="test", reason="create",
            changes=(Change(op="rewrite_doc", doc=created,
                            before_text="", after_text="created\n"),),
        ))
        created.write_bytes(b"external edit\n")
        original = self.note.read_bytes()

        with self.subTest("refuse unrelated write"):
            with self.assertRaises(RuntimeError):
                vault_mod.apply(self.vault, self._changeset())
        with self.subTest("preserve edited creation"):
            self.assertTrue(created.exists())
            self.assertEqual(created.read_bytes(), b"external edit\n")
        with self.subTest("skip unrelated write"):
            self.assertEqual(self.note.read_bytes(), original)
        with self.subTest("no rollback or new transaction"):
            records = journal._read(journal.journal_path(self.vault))
            self.assertEqual([record["kind"] for record in records], ["intent"])

    def test_replayed_recovery_is_idempotent(self) -> None:
        self._interrupt_before_commit(self._changeset())
        journal.recover(self.vault)
        report = journal.recover(self.vault)
        self.assertFalse(report["recovered"])  # rollback record closed the intent
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- 原有事实一条\n")

    def test_no_journal_means_nothing_to_recover(self) -> None:
        report = journal.recover(self.vault)
        self.assertFalse(report["recovered"])

    def test_absent_file_is_restored_to_absent(self) -> None:
        # A plan may create a file that did not exist (before_text == "").
        # Rolling that back means REMOVING it, not writing an empty file.
        changeset = ChangeSet(
            actor="test", reason="recover",
            changes=(Change(op="rewrite_doc", doc=self.vault / "50-Agent-Context" / "新建笔记.md",
                            before_text="", after_text="- 凭空事实\n"),),
        )
        self._interrupt_before_commit(changeset)
        journal.recover(self.vault)
        self.assertFalse(changeset.changes[0].doc.exists())

    def test_recovery_restores_empty_file_and_exact_newlines(self) -> None:
        empty = self.note.with_name("empty.md")
        empty.touch()
        original = "one\r\ntwo\rthree\u2028four\n".encode("utf-8")
        self.note.write_bytes(original)
        changeset = ChangeSet(actor="test", reason="recover", changes=(
            Change(op="rewrite_doc", doc=empty, before_text="", after_text="new\n"),
            Change(op="rewrite_doc", doc=self.note, before_text=vault_mod.read_maybe(self.note),
                   after_text="after\n"),
        ))
        with mock.patch.object(vault_mod, "_journal_write_commit", side_effect=OSError("commit lost")):
            with self.assertRaisesRegex(OSError, "commit lost"):
                vault_mod.apply(self.vault, changeset)
        self.note.write_bytes(b"after\r\n")
        with self.assertRaisesRegex(RuntimeError, "journal recovery conflict.*retry"):
            journal.recover(self.vault)
        self.assertEqual(empty.read_bytes(), b"new\n")
        self.assertEqual(self.note.read_bytes(), b"after\r\n")
        self.note.write_bytes(b"after\n")
        self.assertEqual(journal.recover(self.vault)["restored"], 2)
        self.assertEqual(empty.read_bytes(), b"")
        self.assertEqual(self.note.read_bytes(), original)

    def test_missing_file_does_not_match_empty_after_text(self) -> None:
        original = self.note.read_bytes()
        self._interrupt_before_commit(ChangeSet(
            actor="forgetter", reason="demote",
            changes=(Change(op="rewrite_doc", doc=self.note,
                            before_text=vault_mod.read_maybe(self.note), after_text=""),),
        ))
        self.note.unlink()
        with self.assertRaisesRegex(RuntimeError, "journal recovery conflict"):
            journal.recover(self.vault)
        self.assertFalse(self.note.exists())
        self.note.touch()
        self.assertEqual(journal.recover(self.vault)["restored"], 1)
        self.assertEqual(self.note.read_bytes(), original)

    def test_legacy_intent_recovers_rewrite_and_creation(self) -> None:
        created = self.note.with_name("created.md")
        journal._append({
            "_path": journal.journal_path(self.vault), "kind": "intent", "seq": 1,
            "changes": [
                {"doc": str(self.note), "before_text": "before\n", "after_text": "after\n"},
                {"doc": str(created), "before_text": "", "after_text": "new\n"},
            ],
        })
        self.note.write_bytes(b"after\n")
        created.write_bytes(b"new\n")
        self.assertEqual(journal.recover(self.vault)["restored"], 2)
        self.assertEqual(self.note.read_bytes(), b"before\n")
        self.assertFalse(created.exists())


class ApplyUnderJournalTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self._tmp.name) / "vault"
        self.note = self.vault / "50-Agent-Context" / "笔记.md"
        self.note.parent.mkdir(parents=True)
        self.note.write_text("- 第一条\n", encoding="utf-8")
        self._base = journal.JOURNAL_BASE
        journal.JOURNAL_BASE = Path(self._tmp.name) / "journal"

    def tearDown(self) -> None:
        journal.JOURNAL_BASE = self._base
        self._tmp.cleanup()

    def test_apply_without_lock_still_journals(self) -> None:
        changeset = ChangeSet(
            actor="test", reason="apply",
            changes=(Change(op="rewrite_doc", doc=self.note,
                            before_text="- 第一条\n", after_text="- 第一条\n- 第二条\n"),),
        )
        vault_mod.apply(self.vault, changeset, take_lock=False)
        self.assertIn("- 第二条", self.note.read_text(encoding="utf-8"))
        records = journal._read(journal.journal_path(self.vault))
        self.assertEqual([r["kind"] for r in records], ["intent", "commit"])

    def test_stale_plan_is_refused(self) -> None:
        # No replan callback: if the world moved, the executor refuses rather
        # than writes over a file it did not read.
        changeset = ChangeSet(
            actor="test", reason="apply",
            changes=(Change(op="rewrite_doc", doc=self.note,
                            before_text="- 第一条\n", after_text="- 过期内容\n"),),
        )
        self.note.write_text("- 世界已经变了\n", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            vault_mod.apply(self.vault, changeset, take_lock=False)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- 世界已经变了\n")
        # And the journal holds no intent for the refused plan.
        records = journal._read(journal.journal_path(self.vault))
        self.assertEqual(records, [])


if __name__ == "__main__":
    unittest.main()
