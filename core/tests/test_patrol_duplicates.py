"""Doctor, patrol and the manual repair entry share one reference-safe plan."""
import datetime as dt
import hashlib
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import catchup
from unified_memory.app.govern.queue import append_conflict
from unified_memory.app.maintain import dispatch, health, recovery, repair
from unified_memory.app.govern import queue
from unified_memory.infra import vault as vault_mod
from unified_memory.infra.providers import embed
from unified_memory.infra.schedule import mark_schedule_run
from unified_memory.infra.store import get_conn
from unified_memory.infra.store.ledger import claim_timeline
from unified_memory.infra.vault import canonical_dir, canonical_path, indexed_files, situation_dir


NOW = dt.datetime(2026, 12, 28, 12)


class PatrolDuplicatesTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.enterContext(patch.object(embed, "configured", return_value=False))
        for path in indexed_files(self.vault):
            path.write_text("# Facts\n", encoding="utf-8")
        self.note = canonical_path(self.vault, "rules")

    def report(self):
        return health.doctor(self.vault, refresh=False)["canonical"]["duplicateLines"]

    def test_dry_run_and_patrol_match_all_indexed_roots_without_touching_archives(self):
        for job in ("promote", "forget", "drift"):
            mark_schedule_run(self.vault, job, day=NOW.date().isoformat())
        paths = [canonical_dir(self.vault) / "split" / "facts.md",
                 self.vault / "20-Knowledge" / "nested" / "facts.md",
                 self.vault / "30-Knowledge" / "facts.md",
                 situation_dir(self.vault) / "未归类事实.md"]
        excluded = [situation_dir(self.vault) / "archive.md", self.vault / "outside" / "facts.md",
                    canonical_dir(self.vault) / "_backup" / "facts.md"]
        original = b"- same exact sentence\n- same exact sentence\n"
        for path in paths + excluded:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(original)
        self.assertEqual({row["path"] for row in self.report()}, {str(path) for path in paths})
        preview = repair.repair_existing(self.vault, dry_run=True)
        self.assertEqual((preview['planned_count'], preview['planned']), (4, 4))
        self.assertEqual((preview['changed_count'], preview['removed_items']), (0, 0))
        self.assertFalse(list(situation_dir(self.vault).glob("_repair_backup_*")))
        jobs = catchup.run(self.vault, NOW, config={})["jobs"]
        cases = [row for row in jobs["doctor"]["cases"] if row["code"] == "duplicate-facts"]
        self.assertEqual([row["status"] for row in cases], ["verified"] * 4)
        self.assertFalse(self.report())
        for path in paths:
            if path == situation_dir(self.vault) / "未归类事实.md":
                # 去重后剩下的一条会被 catchup 的 review-classification 自动迁出未归类文件。
                self.assertNotIn("same exact sentence", path.read_text(encoding="utf-8"))
            else:
                self.assertEqual(path.read_text(encoding="utf-8").count("same exact sentence"), 1)
        self.assertEqual(
            canonical_path(self.vault, "tools").read_text(encoding="utf-8").count("same exact sentence"),
            1,
        )
        for path in excluded:
            self.assertEqual(path.read_bytes(), original)
        backups = list(situation_dir(self.vault).glob("_repair_backup_*/**/*.md"))
        self.assertEqual([path.read_bytes() for path in backups], [original] * 4)

    def test_single_identity_survives_and_ledger_tracks_same_named_notes(self):
        anchors = ["1111111111111111", "2222222222222222"]
        notes = [self.vault / root / "facts.md" for root in ("20-Knowledge", "30-Knowledge")]
        reference = "[[20-Knowledge/facts#^c-1111111111111111]]\n"
        self.note.write_text(reference, encoding="utf-8")
        for path, anchor in zip(notes, anchors):
            path.parent.mkdir(exist_ok=True)
            line = f"- same sentence ^c-{anchor}\r\n"
            path.write_bytes(("- same sentence\r\n" + line + line).encode())
        result = repair.repair_existing(self.vault)
        self.assertEqual((result["changed_count"], result["removed_items"]), (2, 4))
        self.assertEqual(self.note.read_text(encoding="utf-8"), reference)
        conn = get_conn(self.vault)
        self.addCleanup(conn.close)
        for path, anchor in zip(notes, anchors):
            self.assertEqual(path.read_bytes(), f"- same sentence ^c-{anchor}\r\n".encode())
            relative = path.relative_to(self.vault)
            backup = Path(result["backup_root"]) / relative
            self.assertEqual(backup.read_bytes().count(b"\r\n"), 3)
            occurrences = claim_timeline(conn, anchor)["occurrences"]
            self.assertEqual([(row["doc"], row["line"]) for row in occurrences], [(relative.as_posix(), 1)])
        self.assertFalse(self.report())

    def test_no_cross_identity_cross_source_history_nested_or_disputed_merges(self):
        original = ("- duplicate ^c-1111111111111111\n- duplicate ^c-2222222222222222\n"
                    "- scoped（写入 2026-12-01｜来源：first）\n- scoped（写入 2026-12-01｜来源：second）\n"
                    "- count 12\n- count 13\n- count not 12\n- previous\n- previous\n- proposed\n- proposed\n"
                    "- parent\n  - child\n- parent\n- same\n## Different scope\n- same\n"
                    "```markdown\n- code\n- code\n```\n"
                    "- expired（写入 2020-01-01｜来源：seed｜有效至 2020-01-02）\n"
                    "- expired（写入 2020-01-01｜来源：seed｜有效至 2020-01-02）\n"
                    "## 已取代\n- past\n- past\n")
        self.note.write_text(original, encoding="utf-8")
        append_conflict(self.vault, "proposed", "previous", "test")
        self.assertFalse(self.report())
        self.assertFalse(repair.repair_existing(self.vault)["changed_count"])
        dispatch.run(self.vault, NOW, Mock(return_value={}))
        self.assertEqual(self.note.read_text(encoding="utf-8"), original)

    def test_new_dispute_under_lock_invalidates_an_already_built_plan(self):
        text = "- changing\n- changing\n"
        self.note.write_bytes(text.encode("utf-8"))
        version = hashlib.sha256(text.encode()).hexdigest()
        apply = vault_mod.apply

        def race(vault, plan):
            append_conflict(vault, "other", "changing", "test")
            return apply(vault, plan)

        with patch.object(vault_mod, "apply", side_effect=race), self.assertRaises(RuntimeError):
            repair.repair_duplicates(self.vault, self.note, version)
        self.assertEqual(self.note.read_text(encoding="utf-8"), text)
        self.assertFalse(list(situation_dir(self.vault).glob("_repair_backup_*")))

    def test_unreadable_backup_aborts_before_rewriting_canonical_note(self):
        text = "- original\n- original\n"
        self.note.write_bytes(text.encode("utf-8"))
        version = hashlib.sha256(text.encode()).hexdigest()
        with patch.object(vault_mod, "atomic_create", return_value=False), self.assertRaises(OSError):
            repair.repair_duplicates(self.vault, self.note, version)
        self.assertEqual(self.note.read_text(encoding="utf-8"), text)

    def test_crlf_repair_preserves_windows_newline_bytes(self):
        original = b"- repeated\r\n- repeated\r\n"
        self.note.write_bytes(original)
        removed = repair.repair_duplicates(self.vault, self.note, hashlib.sha256(original).hexdigest())
        self.assertEqual(removed, 1)
        self.assertEqual(self.note.read_bytes(), b"- repeated\r\n")

    def test_patrol_preserves_identity_and_protected_rows_and_is_reversible(self):
        protected = ('- 【待证】check me\n' * 2 + '- held fact\n' * 2 + '- 示例：template\n' * 2
                     + '- deadline（写入 2020-01-01｜来源：seed｜有效至 2020-01-02）\n' * 2
                     + '## 休眠\n' + '- sleeping\n' * 2 + '## 已取代\n' + '- retired\n' * 2)
        retained = '- anchor ^c-1234567890abcdef\r\n'
        original = ('- anchor\r\n' + retained + protected).encode()
        self.note.write_bytes(original)
        queue.hold_fact(self.vault, 'held fact', 'test', 'first')
        result = dispatch.run(self.vault, NOW, Mock(return_value={}))
        case, = [row for row in result['cases'] if row['code'] == 'duplicate-facts']
        self.assertEqual((case['before'], case['after'], case['changed'], case['retained']), (1, 0, 1, 1))
        self.assertEqual(case['status'], 'verified')
        self.assertEqual(self.note.read_bytes(), (retained + protected).encode())
        root = recovery.backup_root(self.vault, case['operation'])
        self.assertEqual((root / self.note.name).read_bytes(), original)
        self.assertEqual(recovery.recover(self.vault, case['operation'], confirm=True)['status'], 'restored')
        self.assertEqual(self.note.read_bytes(), original)
        dispatch.run(self.vault, NOW, Mock(return_value={}))
        self.assertEqual(self.note.read_bytes(), original)

    def test_expiry_after_planning_stops_the_write_under_lock(self):
        text = '- timed（写入 2026-01-01｜来源：seed｜有效至 2026-12-28）\n' * 2
        self.note.write_text(text, encoding='utf-8')
        with patch('unified_memory.app.maintain.duplicates.time.strftime', return_value='2026-12-27'):
            plan = repair.plan_repair(self.vault)
        self.assertTrue(plan.changes)
        with patch('unified_memory.app.maintain.duplicates.time.strftime', return_value='2026-12-28'), \
                self.assertRaises(RuntimeError):
            vault_mod.apply(self.vault, plan)
        self.assertEqual(self.note.read_text(encoding='utf-8'), text)
        self.assertFalse(list(situation_dir(self.vault).glob('_repair_backup_*')))
