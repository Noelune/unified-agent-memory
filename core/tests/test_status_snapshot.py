import io
import json
import mmap
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import memory
from unified_memory.app import system
from unified_memory.infra.store import get_conn, index_db_for, search_index
from unified_memory.infra.vault import canonical_dir, canonical_path, indexed_files


class StatusSnapshotTest(unittest.TestCase):
    INDEX_FIELDS = {
        "path", "reindexed", "fts5", "files", "indexedFiles",
        "missingFiles", "staleFiles", "verifiedAt",
    }

    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)

    def status(self, *flags):
        output = io.StringIO()
        with redirect_stdout(output):
            memory.main(["status", "--json", *flags])
        return json.loads(output.getvalue())["data"]

    def test_non_snapshot_reports_complete_coverage_fields(self):
        baseline = self.status()
        self.assertTrue(self.INDEX_FIELDS.issubset(baseline["index"]))
        self.assertEqual(baseline["index"]["files"], baseline["index"]["indexedFiles"])
        self.assertEqual(baseline["index"]["missingFiles"], 0)
        self.assertEqual(baseline["index"]["staleFiles"], 0)
        verified_at = baseline["index"]["verifiedAt"]
        if verified_at is not None:
            self.assertIsInstance(verified_at, int)
            self.assertLessEqual(verified_at, int(time.time()))

    def test_snapshot_detects_new_qualified_file_without_reading_or_rebuilding(self):
        baseline = self.status()
        added = canonical_dir(self.vault) / "snapshot-extra.md"
        added.write_text("# extra\n\n- extra snapshot fact\n", encoding="utf-8")

        with mock.patch.object(system, "update_index", side_effect=AssertionError("rebuild")), \
                mock.patch.object(Path, "read_bytes", side_effect=AssertionError("note read")):
            snapshot = self.status("--snapshot")

        self.assertEqual(snapshot["memories"], baseline["memories"])
        self.assertEqual(snapshot["index"]["reindexed"], 0)
        self.assertEqual(snapshot["index"]["files"], baseline["index"]["files"] + 1)
        self.assertEqual(snapshot["index"]["indexedFiles"], baseline["index"]["indexedFiles"])
        self.assertEqual(snapshot["index"]["missingFiles"], 1)
        self.assertEqual(snapshot["index"]["staleFiles"], 0)

    def test_snapshot_reports_deleted_indexed_file_as_stale(self):
        baseline = self.status()
        canonical_path(self.vault, "prefs").unlink()

        with mock.patch.object(system, "update_index", side_effect=AssertionError("rebuild")), \
                mock.patch.object(Path, "read_bytes", side_effect=AssertionError("note read")):
            snapshot = self.status("--snapshot")

        self.assertEqual(snapshot["memories"], baseline["memories"])
        self.assertEqual(snapshot["index"]["reindexed"], 0)
        self.assertEqual(snapshot["index"]["files"], baseline["index"]["files"] - 1)
        self.assertEqual(snapshot["index"]["indexedFiles"], baseline["index"]["indexedFiles"])
        self.assertEqual(snapshot["index"]["missingFiles"], 0)
        self.assertEqual(snapshot["index"]["staleFiles"], 1)

    def test_snapshot_verified_at_is_current_or_null(self):
        self.status()
        snapshot = self.status("--snapshot")
        verified_at = snapshot["index"]["verifiedAt"]
        if verified_at is not None:
            self.assertIsInstance(verified_at, int)
            self.assertLessEqual(verified_at, int(time.time()))

    def test_snapshot_never_rebuilds_or_writes_the_index(self):
        self.status()
        database = index_db_for(self.vault)
        before = database.stat()
        with mock.patch.object(system, "update_index", side_effect=AssertionError("rebuild")), \
                mock.patch.object(Path, "read_bytes", side_effect=AssertionError("note read")):
            self.status("--snapshot")
        after = database.stat()
        self.assertEqual((before.st_size, before.st_mtime_ns), (after.st_size, after.st_mtime_ns))

    def test_indexed_file_strings_match_docs_paths_before_coverage_diff(self):
        self.status()
        disk_paths = {str(path) for path in indexed_files(self.vault)}
        with get_conn(self.vault) as conn:
            doc_paths = {row["path"] for row in conn.execute("SELECT path FROM docs")}
        self.assertEqual(disk_paths, doc_paths)

    def test_status_forces_same_version_content_verification(self):
        self.status()
        target = canonical_path(self.vault, "prefs")
        stable_versions = search_index._IndexScan(self.vault)._file_versions()
        body = target.read_bytes()
        offset = body.find(b"# ")
        self.assertGreaterEqual(offset, 0)
        with target.open("r+b") as handle, mmap.mmap(handle.fileno(), 0) as mapped:
            mapped[offset:offset + 2] = b"##"
            mapped.flush()

        with mock.patch.object(search_index._IndexScan, "_file_versions", return_value=stable_versions):
            refreshed = self.status()
        self.assertEqual(refreshed["index"]["reindexed"], 1)

    def test_missing_index_is_unavailable_not_created_or_reported_as_empty(self):
        database = index_db_for(self.vault)
        self.assertFalse(database.exists())
        snapshot = self.status("--snapshot")
        self.assertIsNone(snapshot["index"])
        self.assertIsNone(snapshot["memories"])
        self.assertFalse(database.exists())

    def test_non_snapshot_handles_readonly_query_failure(self):
        output = io.StringIO()
        with mock.patch.object(system, "update_index", return_value=(0, True)) as update, \
                mock.patch.object(system, "index_snapshot", return_value=None), \
                redirect_stdout(output):
            memory.main(["status"])

        update.assert_called_once_with(self.vault, force=True)
        self.assertIn("index: unavailable", output.getvalue())
        self.assertIn("memories: unavailable", output.getvalue())

    def test_incomplete_index_is_not_repaired_by_polling(self):
        database = index_db_for(self.vault)
        database.touch()
        snapshot = self.status("--snapshot")
        self.assertIsNone(snapshot["index"])
        self.assertIsNone(snapshot["memories"])
        self.assertEqual(database.stat().st_size, 0)

    def test_corrupt_index_is_unavailable_and_not_recreated(self):
        database = index_db_for(self.vault)
        database.write_bytes(b"not a sqlite database")
        before = database.stat()
        snapshot = self.status("--snapshot")
        self.assertIsNone(snapshot["index"])
        self.assertIsNone(snapshot["memories"])
        after = database.stat()
        self.assertEqual((before.st_size, before.st_mtime_ns), (after.st_size, after.st_mtime_ns))
