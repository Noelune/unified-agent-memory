# -*- coding: utf-8 -*-
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "integrations" / "hermes"))

import unclassified_handoff as handoff  # noqa: E402

from test_common import destroy_scratch, make_scratch_vault  # noqa: E402


TARGET = "50-Agent-Context\\情境信息\\未归类事实.md"
FACT = "长期保留：跨会话里对同一对象的称呼保持一致，避免每次重新询问。"


def _candidate(**overrides):
    data = {
        "event_id": "event-1",
        "day": "2026-12-19",
        "text": FACT,
        "source": r"C:\vault\Hermes会话自动归档\2026-12-19.md",
        "origin": "hermes",
        "target_rel": TARGET,
    }
    data.update(overrides)
    return data


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.fallback = self.vault / "50-Agent-Context" / "情境信息" / "未归类事实.md"

    def tearDown(self):
        destroy_scratch(self.vault)

    def test_writes_to_existing_fallback_note_under_core_lock(self):
        entered = []

        class _Lock:
            def __init__(self, _vault, *a, **k):
                entered.append(True)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with patch.object(handoff, "file_lock", _Lock):
            result = handoff.handoff_unclassified(self.vault, [_candidate()])

        self.assertEqual(entered, [True], "handoff must take the core vault lock")
        self.assertEqual(result["handed_off"], 1)
        self.assertTrue(result["changed"])
        text = self.fallback.read_text(encoding="utf-8")
        self.assertIn(FACT, text)
        self.assertIn("Hermes会话自动归档/2026-12-19", text)
        self.assertIn("事件 `event-1`", text)
        self.assertNotIn("事实冲突待裁决", text)

    def test_repeated_handoff_is_idempotent(self):
        first = handoff.handoff_unclassified(self.vault, [_candidate()])
        second = handoff.handoff_unclassified(self.vault, [_candidate()])

        self.assertEqual(first["handed_off"], 1)
        self.assertEqual(second["handed_off"], 0)
        self.assertEqual(second["duplicates"], 1)
        self.assertFalse(second["changed"])
        self.assertEqual(self.fallback.read_text(encoding="utf-8").count(FACT), 1)
        self.assertIn("event-1", second["handled_event_ids"])

    def test_existing_canonical_fact_is_not_duplicated_in_fallback(self):
        canonical = self.vault / "50-Agent-Context" / "常用路径与环境.md"
        canonical.write_text(
            canonical.read_text(encoding="utf-8").rstrip()
            + f"\n- {FACT}（写入 2026-12-19｜来源：测试）\n",
            encoding="utf-8",
        )

        result = handoff.handoff_unclassified(self.vault, [_candidate()])

        self.assertEqual(result["handed_off"], 0)
        self.assertEqual(result["duplicates"], 1)
        self.assertFalse(result["changed"])
        self.assertFalse(self.fallback.exists() and FACT in self.fallback.read_text(encoding="utf-8"))

    def test_partition_holds_unhandled_unclassified_but_keeps_noise_path(self):
        normal = _candidate(text="普通规则", target_rel="50-Agent-Context\\工程执行规则.md")
        handled = _candidate(event_id="handled", text=FACT)
        held = _candidate(event_id="held", text="长期保留：另一条暂时没有分类的事实。")
        noise = _candidate(event_id="noise", text="短", promotable=False)
        eligible = lambda c: bool(c.get("promotable", True))

        safe, waiting = handoff.partition_for_archive(
            [normal, handled, held, noise],
            [handoff._fact_key(FACT)],
            eligible=eligible,
        )

        self.assertEqual([c["event_id"] for c in safe], ["event-1", "handled", "noise"])
        self.assertEqual([c["event_id"] for c in waiting], ["held"])

    def test_write_failure_propagates_and_candidate_remains_held(self):
        with patch.object(handoff, "apply_changes", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                handoff.handoff_unclassified(self.vault, [_candidate()])

        safe, waiting = handoff.partition_for_archive([_candidate()], [])
        self.assertEqual(safe, [])
        self.assertEqual(len(waiting), 1)
        self.assertEqual(waiting[0]["event_id"], "event-1")

    def test_retry_after_failure_writes_once(self):
        with patch.object(handoff, "apply_changes", side_effect=OSError("temporary disk error")):
            with self.assertRaises(OSError):
                handoff.handoff_unclassified(self.vault, [_candidate()])

        retried = handoff.handoff_unclassified(self.vault, [_candidate()])
        repeated = handoff.handoff_unclassified(self.vault, [_candidate()])

        self.assertEqual(retried["handed_off"], 1)
        self.assertEqual(repeated["handed_off"], 0)
        self.assertEqual(repeated["duplicates"], 1)
        self.assertEqual(self.fallback.read_text(encoding="utf-8").count(FACT), 1)

    def test_lost_commit_is_recovered_before_dedup_not_counted_duplicate(self):
        from unified_memory.infra import journal as infra_journal
        from unified_memory.infra import vault as infra_vault

        with patch.object(infra_vault, "_journal_write_commit", side_effect=OSError("commit lost")):
            with self.assertRaises(OSError):
                handoff.handoff_unclassified(self.vault, [_candidate()])
        self.assertIn(FACT, self.fallback.read_text(encoding="utf-8"))
        self.assertIsNotNone(infra_journal.pending_intent(self.vault))

        journal_file = infra_journal.journal_path(self.vault)
        journal_before = journal_file.read_bytes()
        residue_before = self.fallback.read_bytes()
        preview = handoff.handoff_unclassified(self.vault, [_candidate()], dry_run=True)
        self.assertEqual(preview["handed_off"], 1)
        self.assertEqual(preview["duplicates"], 0)
        self.assertEqual(journal_file.read_bytes(), journal_before)
        self.assertEqual(self.fallback.read_bytes(), residue_before)

        result = handoff.handoff_unclassified(self.vault, [_candidate()])

        self.assertEqual(result["handed_off"], 1)
        self.assertEqual(result["duplicates"], 0)
        self.assertTrue(result["changed"])
        self.assertIsNone(infra_journal.pending_intent(self.vault))
        kinds = [r["kind"] for r in infra_journal._read(journal_file)]
        self.assertEqual(kinds[-4:], ["intent", "rollback", "intent", "commit"])
        self.assertEqual(self.fallback.read_text(encoding="utf-8").count(FACT), 1)
        self.assertFalse(infra_journal.recover(self.vault)["recovered"])
        self.assertIn(FACT, self.fallback.read_text(encoding="utf-8"))

    def test_dry_run_does_not_write_fallback(self):
        result = handoff.handoff_unclassified(self.vault, [_candidate()], dry_run=True)

        self.assertEqual(result["handed_off"], 1)
        self.assertFalse(result["changed"])
        self.assertTrue(result["dry_run"])
        self.assertFalse(self.fallback.exists())

    def test_does_not_touch_existing_conflict_queue(self):
        queue = self.vault / "50-Agent-Context" / "情境信息" / "事实冲突待裁决.md"
        queue.parent.mkdir(parents=True, exist_ok=True)
        queue.write_text("# 事实冲突待裁决队列\n\n- 状态：[待裁决]\n", encoding="utf-8")
        before = queue.read_text(encoding="utf-8")

        handoff.handoff_unclassified(self.vault, [_candidate()])

        self.assertEqual(queue.read_text(encoding="utf-8"), before)

    def test_report_required_covers_unclassified_held_and_failures(self):
        self.assertFalse(handoff.report_required())
        self.assertTrue(handoff.report_required(unclassified=1))
        self.assertTrue(handoff.report_required(handoff_held=1))
        self.assertTrue(handoff.report_required(failures=1))
        self.assertTrue(handoff.report_required(pulled=True))

    def test_archive_gate_opens_only_after_handoff(self):
        candidate = _candidate()
        before_safe, before_held = handoff.partition_for_archive([candidate], [])
        self.assertEqual(before_safe, [])
        self.assertEqual(len(before_held), 1)

        result = handoff.handoff_unclassified(self.vault, [candidate])
        after_safe, after_held = handoff.partition_for_archive(
            [candidate], result["handled_keys"]
        )
        self.assertEqual(len(after_safe), 1)
        self.assertEqual(after_held, [])

    def test_provenance_links_the_archive_folder_actually_read(self):
        renamed = _candidate(source=r"C:\vault\50-Agent-Context\会话归档\2026-12-19.md")
        handoff.handoff_unclassified(self.vault, [renamed])
        text = self.fallback.read_text(encoding="utf-8")
        self.assertIn("[[会话归档/2026-12-19]]", text)
        self.assertNotIn("Hermes会话自动归档", text)

    def test_accepts_live_hermes_candidate_objects(self):
        candidate = SimpleNamespace(
            event_id="event-object",
            day="2026-12-19",
            text=FACT,
            source="archive",
            origin="hermes",
            target_rel=TARGET,
        )
        result = handoff.handoff_unclassified(self.vault, [candidate])
        self.assertEqual(result["handed_off"], 1)
        self.assertIn("event-object", result["handled_event_ids"])


if __name__ == "__main__":
    unittest.main()
