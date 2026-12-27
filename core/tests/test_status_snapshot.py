import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import memory
from unified_memory.infra.store import index_db_for
from unified_memory.infra.vault import canonical_dir, canonical_path


class StatusSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)

    def status(self, *flags):
        output = io.StringIO()
        with redirect_stdout(output):
            memory.main(["status", "--json", *flags])
        return json.loads(output.getvalue())["data"]

    def test_snapshot_reads_index_and_live_inbox_without_walking_or_reading_notes(self):
        baseline = self.status()
        with canonical_path(self.vault, "prefs").open("a", encoding="utf-8") as note:
            note.write("\n- 新增一条尚未索引的偏好\n")
        inbox = canonical_dir(self.vault) / "Agent提交区"
        (inbox / "dsh-20261227-120000-01.md").write_text("- 待确认\n", encoding="utf-8")

        with mock.patch.object(Path, "rglob", side_effect=AssertionError("vault scan")), \
                mock.patch.object(Path, "read_bytes", side_effect=AssertionError("note read")):
            snapshot = self.status("--snapshot")

        self.assertEqual(snapshot["memories"], baseline["memories"])
        self.assertEqual(snapshot["index"], {**baseline["index"], "reindexed": 0})
        self.assertEqual(snapshot["inboxPending"], baseline["inboxPending"] + 1)
        refreshed = self.status()
        self.assertEqual(refreshed["index"]["reindexed"], 1)
        self.assertEqual(refreshed["memories"]["count"], baseline["memories"]["count"] + 1)

    def test_missing_index_is_unavailable_not_created_or_reported_as_empty(self):
        database = index_db_for(self.vault)
        self.assertFalse(database.exists())
        snapshot = self.status("--snapshot")
        self.assertIsNone(snapshot["index"])
        self.assertIsNone(snapshot["memories"])
        self.assertFalse(database.exists())

    def test_incomplete_index_is_not_repaired_by_polling(self):
        database = index_db_for(self.vault)
        database.touch()
        snapshot = self.status("--snapshot")
        self.assertIsNone(snapshot["memories"])
        self.assertEqual(database.stat().st_size, 0)
