# -*- coding: utf-8 -*-
"""Tests for health diagnostics and derived-data garbage collection."""
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory.infra.store import index_db_for
from unified_memory.app.maintain import health
from unified_memory.domain.policy import CONFLICT_FILE, UNCLASSIFIED_FACT_REL
from unified_memory.infra.vault import canonical_dir, canonical_path, situation_dir

class DoctorTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def test_clean_vault_reports_ok(self):
        with patch("unified_memory.infra.providers.embed.configured", return_value=False):
            report = health.doctor(self.vault)
        self.assertTrue(report["ok"])
        self.assertEqual(report["inbox"]["count"], 0)
        self.assertEqual(report["conflicts"]["count"], 0)
        self.assertIsInstance(report["index"]["memories"], int)

    def test_pending_conflict_is_reported(self):
        """The first pending conflict must reach the report, not raise.

        `_flag_conflicts` read `report["conflicts"]["count"]` — already an int —
        and then called `len()` on it, so the first queued conflict crashed
        `doctor()` with a TypeError. The finding the user most needs to see was
        the one report they could not get: both the CLI and the health pane
        died on it.
        """
        

        queue = situation_dir(self.vault) / CONFLICT_FILE
        queue.parent.mkdir(parents=True, exist_ok=True)
        queue.write_text(
            "# 事实冲突待裁决\n\n"
            "## 2026-11-05 03:01 冲突 #20261105030125-1\n"
            "- 状态：[待裁决]\n"
            "- 新提交：备份目录已迁移到 D:/backups\n"
            "- 来源：[[Hermes会话自动归档/2026-11-04]]\n"
            "- 既有：- 备份目录是 C:/backups（写入 2026-11-01）\n",
            encoding="utf-8",
        )
        with patch("unified_memory.infra.providers.embed.configured", return_value=False):
            report = health.doctor(self.vault)
        self.assertEqual(report["conflicts"]["count"], 1)
        issue = next(i for i in report["issues"] if i["code"] == "conflicts-pending")
        self.assertIn("1 fact conflict(s)", issue["message"])

    def test_embeddings_configured_reaches_the_report(self):
        # Defect D1 (batch B): the provider import sat inside the function with
        # a wrong relative level and an `except Exception: pass` wrapper, so
        # this field was hardcoded False no matter what the user configured.
        # Both directions are pinned: the field must follow the provider, not
        # stick to either value.
        with patch("unified_memory.infra.providers.embed.configured", return_value=True):
            report = health.doctor(self.vault)
        self.assertTrue(report["embeddings"]["configured"])

        with patch("unified_memory.infra.providers.embed.configured", return_value=False):
            report = health.doctor(self.vault)
        self.assertFalse(report["embeddings"]["configured"])

    def test_sync_conflict_copy_is_an_error(self):
        ctx = canonical_dir(self.vault)
        (ctx / "prefs 2.md").write_text("# copy\n\n- duplicate truth\n", encoding="utf-8")
        with patch("unified_memory.infra.providers.embed.configured", return_value=False):
            report = health.doctor(self.vault)
        self.assertFalse(report["ok"])
        self.assertIn("sync-conflict-copies", [issue["code"] for issue in report["issues"]])

    def test_stale_inbox_is_a_warning(self):
        inbox = canonical_dir(self.vault) / "Agent提交区"
        stale = inbox / "dsh-20200101-000000-01.md"
        stale.write_text("- old pending fact\n", encoding="utf-8")
        old = time.time() - 10 * 86400
        os.utime(stale, (old, old))
        with patch("unified_memory.infra.providers.embed.configured", return_value=False):
            report = health.doctor(self.vault)
        self.assertIn("inbox-stale", [issue["code"] for issue in report["issues"]])

    def test_unclassified_count_ignores_markdown_rules(self):
        """A `---` rule is not a fact line.

        `unclassifiedLines` used to count any line starting with `-`, so a
        single horizontal rule inflated the "N fact(s) landed in 未归类事实"
        finding by one. The file's other reader (the duplicate scan) has
        always required `- `, `• ` or `* `; these two must agree.
        """
        note = canonical_dir(self.vault) / UNCLASSIFIED_FACT_REL
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(
            "# 未归类事实\n"
            "\n"
            "- 真事实一\n"
            "- 真事实二\n"
            "\n"
            "---\n"
            "\n"
            "- 真事实三\n",
            encoding="utf-8",
        )
        with patch("unified_memory.infra.providers.embed.configured", return_value=False):
            report = health.doctor(self.vault)
        self.assertEqual(report["canonical"]["unclassifiedLines"], 3)

class OrphanIndexReportTest(unittest.TestCase):
    """Unconfirmed indexes remain available for recovery at every age."""

    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def _report(self, items: list[dict]) -> dict:
        with patch("unified_memory.app.maintain.health._orphan_indexes", return_value=items), \
             patch("unified_memory.infra.providers.embed.configured", return_value=False):
            return health.doctor(self.vault)

    def _issue(self, report: dict) -> dict:
        return next(issue for issue in report["issues"] if issue["code"] == "orphan-indexes")

    def test_age_never_authorizes_deletion(self):
        for age in (0.2, 45, 365):
            with self.subTest(age=age):
                report = self._report([{'path': 'x/index-1.db', 'bytes': 1024, 'ageDays': age}])
                self.assertEqual(report['orphanIndexes']['prunable'], 0)
                self.assertEqual(report['orphanIndexes']['retained'], 1)
                self.assertIn('Report only', self._issue(report)['hint'])
                self.assertNotIn('--apply', self._issue(report)['hint'])

    def test_unmeasured_orphan_size_is_not_zero(self):
        report = self._report([{'path': 'x/index-1.db', 'bytes': None, 'ageDays': None}])
        self.assertIsNone(report['orphanIndexes']['bytes'])
        self.assertIn('unknown size', self._issue(report)['message'])

    def test_mixed_ages_are_all_retained(self):
        report = self._report([{'path': 'x/index-3.db', 'bytes': 1024, 'ageDays': 45},
                               {'path': 'x/index-4.db', 'bytes': 2048, 'ageDays': 0.1}])
        self.assertEqual(report['orphanIndexes']['retained'], 2)
        self.assertEqual(report['orphanIndexes']['newestAgeDays'], 0.1)

class GcTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def _make_db(self, name, doc_path):
        db = index_db_for(self.vault).parent / name
        conn = sqlite3.connect(str(db))
        try:
            conn.execute("CREATE TABLE docs (path TEXT PRIMARY KEY, digest TEXT, title TEXT)")
            conn.execute(
                "INSERT INTO docs (path, digest, title) VALUES (?, 'd', 't')",
                (str(doc_path),),
            )
            conn.commit()
        finally:
            conn.close()
        return db

    def test_orphan_index_and_live_one_are_both_kept(self):
        missing = Path(tempfile.gettempdir()) / "no-such-vault-xyz" / "note.md"
        orphan = self._make_db("index-deadbeefdeadbeef.db", missing)
        live = self._make_db("index-feedfacefeedface.db", canonical_path(self.vault, "prefs"))
        report = health.gc(
            self.vault, apply=True, older_than_days=0, vacuum=False
        )
        removed = {Path(item["path"]).name for item in report["orphanIndexes"]}
        self.assertIn(orphan.name, removed)
        self.assertTrue(orphan.exists())
        self.assertTrue(live.exists(), "a DB whose vault still exists must be kept")
        self.assertNotIn(live.name, removed)

if __name__ == "__main__":
    unittest.main()
