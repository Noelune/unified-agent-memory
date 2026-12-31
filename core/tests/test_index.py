# -*- coding: utf-8 -*-
"""Tests for the memory database layer (unified_memory.index)."""
import hashlib
import mmap
import multiprocessing
import os
import sqlite3
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from unified_memory import memory
from unified_memory.app import system
from unified_memory.app.govern import promote
from unified_memory.app.govern.review import review
from unified_memory.infra.store import search_index
from unified_memory.infra.store import (
    active_memories, fts_search, get_conn, index_db_for, lexical_search,
    pending_vector_rows, record_access, update_index,
)
from unified_memory.infra.store.search_index import _doc_match
from test_common import destroy_scratch, make_scratch_vault
from unified_memory.domain.policy import ADJUDICATED_FILE, PENDING_FILE
from unified_memory.infra.vault import (
    canonical_dir,
    canonical_path,
    indexed_files,
    situation_dir,
    unindexed_notes,
)


def _path_forms(path):
    return str(path), str(path.resolve())

class IndexTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def _append(self, doc_id, text):
        path = canonical_path(self.vault, doc_id)
        path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")

    def test_update_index_builds_memories_with_types_and_importance(self):
        self._append("prefs", "\n- 用户偏好简体中文回复（写入 2026-08-16｜来源：Agent提交区/claude-20260816-001-01.md）\n")
        self._append("rules", "\n- 部署前必须先验证（写入 2026-08-15｜来源：Agent提交区/codex-20260815-002-01.md）\n")
        update_index(self.vault)
        rows = {m["line"]: m for m in active_memories(self.vault)}
        self.assertEqual(rows["用户偏好简体中文回复"]["type"], "preference")
        self.assertEqual(rows["用户偏好简体中文回复"]["source_agent"], "claude")
        self.assertGreater(rows["用户偏好简体中文回复"]["importance"], 0.8)
        self.assertEqual(rows["部署前必须先验证"]["type"], "workflow")
        self.assertEqual(rows["部署前必须先验证"]["source_agent"], "codex")


    def test_superseded_section_is_marked(self):
        self._append(
            "env",
            "\n## 已取代\n- 旧版使用 8080 端口（写入 2026-01-01｜来源：Agent提交区/claude-20260101-001-01.md）\n",
        )
        update_index(self.vault)
        mems = active_memories(self.vault)
        self.assertTrue(all(m["status"] == "active" for m in mems))
        with get_conn(self.vault) as conn:
            row = conn.execute(
                "SELECT status FROM memories WHERE line = '旧版使用 8080 端口'"
            ).fetchone()
        self.assertEqual(row["status"], "superseded")

    def test_stale_docs_are_removed(self):
        prefs = canonical_path(self.vault, "prefs")
        prefs.write_text("# Preferences\n\n- stable-token-abc\n", encoding="utf-8")
        update_index(self.vault)
        with get_conn(self.vault) as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS c FROM memories WHERE line = 'stable-token-abc'"
            ).fetchone()["c"]
        self.assertEqual(count, 1)
        prefs.unlink()
        update_index(self.vault)
        with get_conn(self.vault) as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS c FROM memories WHERE line = 'stable-token-abc'"
            ).fetchone()["c"]
            doc = conn.execute("SELECT COUNT(*) AS c FROM docs WHERE path = ?", (str(prefs),)).fetchone()["c"]
        self.assertEqual(count, 0)
        self.assertEqual(doc, 0)

    def test_fts_search_returns_legacy_shape(self):
        self._append("prefs", "\n- prefers indigo terminal prompts\n")
        result = fts_search(self.vault, "indigo", 8)
        self.assertEqual(result["ok"], True)
        self.assertEqual(result["count"], 1)
        self.assertIn("indigo", result["results"][0]["snippet"])
        self.assertIn("index", result)

    def test_record_access_increments_count(self):
        self._append("prefs", "\n- 常用路径是 D:/Projects\n")
        update_index(self.vault)
        mems = active_memories(self.vault)
        target = next(m for m in mems if m["line"] == "常用路径是 D:/Projects")
        record_access(self.vault, [target["id"]])
        record_access(self.vault, [target["id"]])
        with get_conn(self.vault) as conn:
            count = conn.execute(
                "SELECT access_count FROM memories WHERE id = ?", (target["id"],)
            ).fetchone()["access_count"]
            log_rows = conn.execute("SELECT COUNT(*) AS c FROM access_log").fetchone()["c"]
        self.assertEqual(count, 2)
        self.assertEqual(log_rows, 2)

    def test_hermes_stamp_attributes_date_and_agent(self):
        self._append(
            "env",
            "\n- 线上 Hermes 归档在 D 盘（写入 2026-09-22｜来源：[[Agent提交区/dsh-20260921-223255-01.md]]）\n",
        )
        update_index(self.vault)
        with get_conn(self.vault) as conn:
            row = conn.execute(
                "SELECT created_at, source_agent FROM memories WHERE line LIKE '%Hermes 归档%'"
            ).fetchone()
        self.assertTrue(row["created_at"].startswith("2026-09-22"))
        self.assertEqual(row["source_agent"], "dsh")

    def test_versioned_line_is_superseded(self):
        self._append(
            "env",
            "\n- 旧端口是 8080（写入 2026-01-01｜来源：[[Agent提交区/x-1.md]]｜有效至 2026-02-01）\n",
        )
        update_index(self.vault)
        with get_conn(self.vault) as conn:
            row = conn.execute(
                "SELECT status FROM memories WHERE line = '旧端口是 8080'"
            ).fetchone()
        self.assertEqual(row["status"], "superseded")
        self.assertNotIn("旧端口是 8080", [m["line"] for m in active_memories(self.vault)])

    def test_access_count_survives_a_note_edit(self):
        self._append("prefs", "\n- 用户偏好深色终端\n")
        update_index(self.vault)
        target = next(m for m in active_memories(self.vault) if m["line"] == "用户偏好深色终端")
        record_access(self.vault, [target["id"]])
        record_access(self.vault, [target["id"]])
        # Edit the same note (adds a different fact) -> full note rebuild.
        self._append("prefs", "\n- 用户偏好等宽字体\n")
        update_index(self.vault)
        with get_conn(self.vault) as conn:
            count = conn.execute(
                "SELECT access_count FROM memories WHERE id = ?", (target["id"],)
            ).fetchone()["access_count"]
        self.assertEqual(count, 2, "a note edit must not reset reinforcement history")

    def test_embedding_survives_a_note_edit(self):
        self._append("prefs", "\n- 用户偏好深色终端\n")
        update_index(self.vault)
        target = next(m for m in active_memories(self.vault) if m["line"] == "用户偏好深色终端")
        with get_conn(self.vault) as conn:
            conn.execute(
                "INSERT INTO embeddings (memory_id, dim, vector) VALUES (?, 4, ?)",
                (target["id"], b"\0" * 16),
            )
            conn.commit()
        self._append("prefs", "\n- 用户偏好等宽字体\n")
        update_index(self.vault)
        with get_conn(self.vault) as conn:
            vectors = conn.execute(
                "SELECT COUNT(*) FROM embeddings WHERE memory_id = ?", (target["id"],)
            ).fetchone()[0]
        self.assertEqual(vectors, 1, "an edit must not force a paid re-embed of unchanged lines")

    def test_sync_conflict_copy_is_not_indexed(self):
        ctx = canonical_dir(self.vault)
        (ctx / "prefs 2.md").write_text(
            "# conflict copy\n\n- unique-conflict-copy-token\n", encoding="utf-8"
        )
        update_index(self.vault)
        with get_conn(self.vault) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM memories WHERE line = 'unique-conflict-copy-token'"
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_cjk_bigram_search_matches_a_two_char_query(self):
        self._append("env", "\n- 记忆索引保存在本地 SQLite\n")
        update_index(self.vault)
        rows = lexical_search(self.vault, "记忆", limit=5)
        self.assertTrue(any("记忆索引" in row["line"] for row in rows))

    def test_fts_search_returns_the_matched_line(self):
        self._append("env", "\n- 记忆索引保存在本地 SQLite\n")
        result = fts_search(self.vault, "记忆", 5)
        self.assertTrue(result["results"])
        self.assertTrue(any("记忆索引" in r["snippet"] for r in result["results"]))

    def test_index_is_isolated_per_vault(self):
        second = self.vault.parent / "second-vault"
        first_db = index_db_for(self.vault)
        second_db = index_db_for(second)
        self.assertNotEqual(first_db, second_db)
        self.assertEqual(first_db.name, f"index-{hashlib_hex(self.vault)[:16]}.db")


class IndexNoteBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.ctx = canonical_dir(self.vault)
        self.roots = (self.ctx, self.vault / "20-Knowledge", self.vault / "30-Knowledge")
        self.local = self.ctx / "中文对照.md"
        self.local.write_text("- 普通笔记 insidesentinel\n", encoding="utf-8")
        self.outside = self.vault.parent / "outside.md"
        self.outside.write_text("- outsidesentinel\n", encoding="utf-8")
        self.alias = self.ctx / "externalalias.md"

    def _link(self, note, target, *, directory=False):
        try:
            note.symlink_to(target, target_is_directory=directory)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"Cannot create {'directory' if directory else 'file'} symlink: {exc}")

    def _tables_with_note(self, note, memory_id=None):
        checks = [("docs", "path", str(note)), ("fts", "path", str(note)), ("memories", "doc", str(note))]
        if memory_id is not None:
            checks.extend([("fts_lex", "memory_id", memory_id), ("embeddings", "memory_id", memory_id)])
        with closing(get_conn(self.vault)) as conn:
            return {
                table for table, column, value in checks
                if conn.execute(f"SELECT 1 FROM {table} WHERE {column} = ?", (value,)).fetchone()
            }

    def test_enumeration_excludes_external_links_in_all_three_roots(self):
        links = set()
        for root in self.roots:
            root.mkdir(exist_ok=True)
            note = root / self.alias.name
            self._link(note, self.outside)
            links.add(note)
        files = set(indexed_files(self.vault))
        self.assertIn(self.local, files)
        self.assertEqual(files & (links | {self.outside}), set())

    def test_enumeration_refuses_external_note_roots(self):
        outside_dir = self.vault.parent / "outside-notes"
        outside_dir.mkdir()
        self.outside.rename(outside_dir / self.outside.name)
        for root in self.roots:
            with self.subTest(root=root.name):
                probe = self.vault.parent / f"probe-{root.name}"
                probe.mkdir()
                if root != self.ctx:
                    canonical_dir(probe).mkdir()
                self._link(probe / root.name, outside_dir, directory=True)
                self.assertEqual(indexed_files(probe), [])

    def test_knowledge_root_alias_to_workspace_is_excluded(self):
        knowledge = self.vault / "20-Knowledge"
        saved = self.vault / "20-Knowledge-original"
        if knowledge.is_dir():
            knowledge.rename(saved)
        elif knowledge.is_symlink():
            knowledge.unlink()
        workspace = self.vault / "40-Reference"
        workspace.mkdir()
        note = workspace / "workspace-note.md"
        note.write_text("- workspace alias must stay excluded\n", encoding="utf-8")
        self._link(knowledge, workspace, directory=True)
        self.assertNotIn(note, indexed_files(self.vault))
        update_index(self.vault)
        self.assertNotIn("workspace alias must stay excluded", {
            row["line"] for row in active_memories(self.vault)
        })

    def test_trailing_target_separator_is_not_indexed(self):
        target = self.ctx / "valid-target.md"
        target.write_text("- valid target\n", encoding="utf-8")
        note = self.ctx / "trailing-target.md"
        try:
            os.symlink(str(target) + "/", note)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"Cannot create trailing-target link: {exc}")
        self.assertNotIn(note, indexed_files(self.vault))
        update_index(self.vault)
        self.assertEqual(self._tables_with_note(note), set())

    def test_build_excludes_external_note_from_index_tables(self):
        self._link(self.alias, self.outside)
        update_index(self.vault)
        self.assertEqual(self._tables_with_note(self.local), {"docs", "fts", "memories"})
        self.assertEqual(self._tables_with_note(self.alias), set())
        self.assertEqual(self._tables_with_note(self.outside), set())

    def test_lexical_search_excludes_external_note(self):
        self._link(self.alias, self.outside)
        update_index(self.vault)
        self.assertTrue(lexical_search(self.vault, "insidesentinel"))
        self.assertEqual(lexical_search(self.vault, "outsidesentinel"), [])

    def test_fts_search_excludes_external_note(self):
        self._link(self.alias, self.outside)
        self.assertTrue(fts_search(self.vault, "insidesentinel", 5)["results"])
        self.assertEqual(fts_search(self.vault, "outsidesentinel", 5)["results"], [])

    def test_fts_title_fallback_excludes_external_note(self):
        self._link(self.alias, self.outside)
        self.assertEqual(fts_search(self.vault, self.alias.stem, 5)["results"], [])

    def test_pending_vectors_exclude_external_note(self):
        self._link(self.alias, self.outside)
        update_index(self.vault)
        lines = {row["line"] for row in pending_vector_rows(self.vault, limit=-1)}
        self.assertIn("普通笔记 insidesentinel", lines)
        self.assertNotIn("outsidesentinel", lines)

    def test_refresh_purges_note_and_vector_after_link_replacement(self):
        self.alias.write_text("- oldsentinel\n", encoding="utf-8")
        update_index(self.vault)
        old_id = next(row["id"] for row in active_memories(self.vault) if row["line"] == "oldsentinel")
        with closing(get_conn(self.vault)) as conn:
            conn.execute(
                "INSERT INTO embeddings (memory_id, dim, vector) VALUES (?, 4, ?)", (old_id, bytes(16))
            )
            conn.commit()
        self.assertEqual(
            self._tables_with_note(self.alias, old_id), {"docs", "fts", "memories", "fts_lex", "embeddings"}
        )
        self.alias.unlink()
        self.outside.write_text("- oldsentinel\n- outsidesentinel\n", encoding="utf-8")
        self._link(self.alias, self.outside)
        update_index(self.vault)
        self.assertEqual(self._tables_with_note(self.alias, old_id), set())
        self.assertEqual(self._tables_with_note(self.outside), set())
        self.assertEqual(lexical_search(self.vault, "oldsentinel"), [])
        self.assertNotIn("outsidesentinel", {row["line"] for row in pending_vector_rows(self.vault, limit=-1)})

    def test_link_swapped_during_scan_is_not_read_or_cached(self):
        self.alias.write_text("- oldsentinel\n", encoding="utf-8")
        update_index(self.vault)
        first = self.ctx / "000-first.md"
        first.write_text("- firstsentinel\n", encoding="utf-8")
        read_bytes = Path.read_bytes

        def read(path):
            if os.path.realpath(path) == os.path.realpath(first) and not self.alias.is_symlink():
                self.alias.unlink()
                self._link(self.alias, self.outside)
            self.assertNotEqual(path.resolve(), self.outside.resolve())
            return read_bytes(path)

        with mock.patch.object(Path, "read_bytes", read):
            update_index(self.vault, force=True)
        self.assertTrue(self.alias.is_symlink())
        self.assertEqual(self._tables_with_note(self.alias), set())
        self.assertEqual(self._tables_with_note(first), {"docs", "fts", "memories"})
        with closing(get_conn(self.vault)) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM doc_versions WHERE path = ?", (str(self.alias),)).fetchone())

    def test_broken_and_cyclic_links_are_ignored(self):
        broken = self.ctx / "失效.md"
        cycle = self.ctx / "循环.md"
        self._link(broken, self.vault.parent / "missing.md")
        self._link(cycle, cycle)
        files = indexed_files(self.vault)
        self.assertNotIn(broken, files)
        self.assertNotIn(cycle, files)
        update_index(self.vault)
        self.assertEqual(self._tables_with_note(broken), set())
        self.assertEqual(self._tables_with_note(cycle), set())
        self.assertTrue(lexical_search(self.vault, "insidesentinel"))

    def test_chinese_note_and_subvolume_remain_searchable(self):
        volume = self.ctx / "工程执行规则" / "中文子卷.md"
        volume.parent.mkdir(exist_ok=True)
        volume.write_text("- 合法子卷 volumesentinel\n", encoding="utf-8")
        files = indexed_files(self.vault)
        update_index(self.vault)
        pending = {row["line"] for row in pending_vector_rows(self.vault, limit=-1)}
        for note, line in ((self.local, "普通笔记 insidesentinel"), (volume, "合法子卷 volumesentinel")):
            with self.subTest(note=note.name):
                self.assertIn(note, files)
                self.assertIn(line, pending)
                query = line.split()[-1]
                self.assertIn(line, [row["line"] for row in lexical_search(self.vault, query)])
                self.assertIn(line, [row["snippet"] for row in fts_search(self.vault, query, 5)["results"]])


class IncrementalRefreshReadBudgetTest(unittest.TestCase):
    NOTE_COUNT = 100

    def setUp(self):
        self.vault = make_scratch_vault()
        for path in indexed_files(self.vault):
            path.unlink()
        self.notes_dir = self.vault / "20-Knowledge" / "perf-01"
        self.notes_dir.mkdir(parents=True)
        self.notes = []
        for number in range(self.NOTE_COUNT):
            path = self.notes_dir / f"note-{number:03d}.md"
            path.write_bytes(f"# note {number}\n\n- stable-{number:03d}\n".encode())
            self.notes.append(path)

        self.platform = SimpleNamespace(name="posix")
        self.inodes = {path.resolve(): number for number, path in enumerate(self.notes, 1)}
        self.ctimes = {}
        file_versions = search_index._IndexScan._file_versions

        def stable_versions(scan):
            return {
                path: (
                    1,
                    self.inodes[path.resolve()],
                    size,
                    1_000_000_000,
                    self.ctimes.get(path.resolve(), 1_000_000_001),
                )
                for path, (_, _, size, _, _) in file_versions(scan).items()
            }

        for patcher in (
            mock.patch.object(search_index, "os", self.platform),
            mock.patch.object(search_index._IndexScan, "_file_versions", stable_versions),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        destroy_scratch(self.vault)

    def _refresh_with_read_count(self, *, force=False):
        real_read_bytes = Path.read_bytes
        reads = []
        byte_count = 0
        vault = self.vault.resolve()

        def read_bytes(path):
            nonlocal byte_count
            raw = real_read_bytes(path)
            if path.resolve().is_relative_to(vault):
                reads.append(path)
                byte_count += len(raw)
            return raw

        with mock.patch.object(Path, "read_bytes", read_bytes):
            result = update_index(self.vault, force=force)
        return result, reads, byte_count

    def _assert_refresh_budget(self, reads, byte_count, expected):
        self.assertEqual([path.resolve() for path in reads], [path.resolve() for path in expected])
        self.assertEqual(byte_count, sum(path.stat().st_size for path in expected))

    def test_cold_refresh_reads_each_note_body_once(self):
        result, reads, byte_count = self._refresh_with_read_count()

        self.assertEqual(result["changed_docs"], self.NOTE_COUNT)
        self._assert_refresh_budget(reads, byte_count, self.notes)

    def test_warm_refresh_reads_no_unchanged_note_bodies(self):
        update_index(self.vault)

        result, reads, byte_count = self._refresh_with_read_count()

        self.assertEqual(result["changed_docs"], 0)
        self._assert_refresh_budget(reads, byte_count, [])

    def test_single_modified_note_is_the_only_body_reread(self):
        update_index(self.vault)
        target = self.notes[37]
        target.write_text("# note 37\n\n- changed-037\n", encoding="utf-8")

        result, reads, byte_count = self._refresh_with_read_count()

        self.assertEqual(result["changed_docs"], 1)
        self._assert_refresh_budget(reads, byte_count, [target])

    def test_deleted_note_is_removed_without_rereading_remaining_bodies(self):
        update_index(self.vault)
        target = self.notes[11]
        target.unlink()

        result, reads, byte_count = self._refresh_with_read_count()

        self.assertEqual(result["changed_docs"], 0)
        self._assert_refresh_budget(reads, byte_count, [])
        with closing(get_conn(self.vault)) as conn:
            self.assertIsNone(
                conn.execute("SELECT 1 FROM docs WHERE path IN (?, ?)", _path_forms(target)).fetchone()
            )
            self.assertIsNone(
                conn.execute(
                    "SELECT 1 FROM doc_versions WHERE path IN (?, ?)", _path_forms(target)
                ).fetchone()
            )

    def test_same_size_replacement_refreshes_new_content(self):
        update_index(self.vault)
        target = self.notes[5]
        replacement = b"# note 5\n\n- freshx-005\n"
        self.assertEqual(len(replacement), target.stat().st_size)
        swap = target.with_suffix(".swap")
        swap.write_bytes(replacement)
        original = target.stat()
        os.utime(swap, ns=(original.st_atime_ns, original.st_mtime_ns))
        os.replace(swap, target)
        self.inodes[target.resolve()] = self.NOTE_COUNT + 1

        result, reads, byte_count = self._refresh_with_read_count()

        self.assertEqual(result["changed_docs"], 1)
        self._assert_refresh_budget(reads, byte_count, [target])
        with closing(get_conn(self.vault)) as conn:
            self.assertIsNotNone(
                conn.execute(
                    "SELECT 1 FROM memories WHERE doc IN (?, ?) AND line = ?",
                    (*_path_forms(target), "freshx-005"),
                ).fetchone()
            )

    def test_missing_version_table_and_expired_checks_revalidate_unchanged_notes(self):
        update_index(self.vault)
        with closing(get_conn(self.vault)) as conn:
            conn.execute("DROP TABLE doc_versions")
        for phase in ("legacy database", "expired checks"):
            with self.subTest(phase=phase):
                if phase == "expired checks":
                    with closing(get_conn(self.vault)) as conn, conn:
                        conn.execute("UPDATE doc_versions SET verified_at = 0")
                result, reads, byte_count = self._refresh_with_read_count()
                self.assertEqual(result["changed_docs"], 0)
                self._assert_refresh_budget(reads, byte_count, self.notes)
                _, reads, byte_count = self._refresh_with_read_count()
                self._assert_refresh_budget(reads, byte_count, [])

    def test_mixed_versions_revalidate_only_unreliable_and_changed_files(self):
        coarse, missing, edited = self.notes[5], self.notes[9], self.notes[37]
        self.ctimes[coarse.resolve()] = 1_000_000_000
        self.inodes[missing.resolve()] = 0
        update_index(self.vault)
        result, reads, byte_count = self._refresh_with_read_count()
        self.assertEqual(result["changed_docs"], 0)
        self._assert_refresh_budget(reads, byte_count, [coarse, missing])

        coarse.write_bytes(b"# note 5\n\n- freshx-005\n")
        missing.write_bytes(b"# note 9\n\n- freshx-009\n")
        edited.write_bytes(b"- edited\n")
        result, reads, byte_count = self._refresh_with_read_count()
        self.assertEqual(result["changed_docs"], 3)
        self._assert_refresh_budget(reads, byte_count, [coarse, missing, edited])
        self._assert_indexed_body(missing, missing.read_bytes())

        edited.unlink()
        result, reads, byte_count = self._refresh_with_read_count()
        self.assertEqual(result["changed_docs"], 0)
        self._assert_refresh_budget(reads, byte_count, [coarse, missing])

    def test_non_posix_rechecks_even_subsecond_versions(self):
        self.platform.name = "nt"
        update_index(self.vault)
        target = self.notes[5]
        replacement = target.read_bytes().replace(b"stable", b"freshx")
        target.write_bytes(replacement)
        result, reads, byte_count = self._refresh_with_read_count()
        self.assertEqual(result["changed_docs"], 1)
        self._assert_refresh_budget(reads, byte_count, self.notes)
        self._assert_indexed_body(target, replacement)

    def _assert_indexed_body(self, target, raw):
        with closing(get_conn(self.vault)) as conn:
            args = _path_forms(target)
            digest = conn.execute("SELECT digest FROM docs WHERE path IN (?, ?)", args).fetchone()[0]
            content = conn.execute("SELECT content FROM fts WHERE path IN (?, ?)", args).fetchone()[0]
            lines = [
                row[0] for row in conn.execute("SELECT line FROM memories WHERE doc IN (?, ?)", args)
            ]
        self.assertEqual(digest, hashlib.sha256(raw).hexdigest())
        self.assertEqual(content, raw.decode())
        self.assertEqual(lines, [raw.decode().splitlines()[-1].removeprefix("- ")])

    def test_same_version_mmap_edit_expires_without_sliding_the_window(self):
        target = self.notes[5]
        original = target.read_bytes()
        replacement = original.replace(b"stable", b"freshx")
        checked = 1_700_000_000
        with target.open("r+b") as handle, mmap.mmap(handle.fileno(), 0) as mapped:
            mapped[:] = original
            mapped.flush()
            with mock.patch.object(search_index.time, "time", return_value=checked):
                update_index(self.vault)
            mapped[:] = replacement
            mapped.flush()
        self.assertEqual(target.read_bytes(), replacement)
        with mock.patch.object(search_index.time, "time", return_value=checked + 86_399):
            result, reads, byte_count = self._refresh_with_read_count()
        self.assertEqual(result["changed_docs"], 0)
        self._assert_refresh_budget(reads, byte_count, [])
        self._assert_indexed_body(target, original)
        with mock.patch.object(search_index.time, "time", return_value=checked + 86_400):
            result, reads, byte_count = self._refresh_with_read_count()
        self.assertEqual(result["changed_docs"], 1)
        self._assert_refresh_budget(reads, byte_count, self.notes)
        self._assert_indexed_body(target, replacement)

    def test_immediate_refreshes_verify_same_version_edits(self):
        target = self.notes[5]
        update_index(self.vault)

        def sync():
            with (
                mock.patch.object(system, "resolve_vault", return_value=self.vault),
                mock.patch.object(system, "ensure_backfilled", return_value=None),
                mock.patch.object(system, "emit_json"),
            ):
                system.cmd_sync(SimpleNamespace(no_embed=True, json=True))

        refreshes = (
            ("force", lambda: memory.update_index(self.vault, force=True)),
            ("review", lambda: review(self.vault, verbose=False)),
            ("post-write", lambda: promote._refresh_index(self.vault)),
            ("sync", sync),
        )
        for number, (label, refresh) in enumerate(refreshes):
            with self.subTest(refresh=label):
                replacement = f"# note 5\n\n- edited-{number:03d}\n".encode()
                self.assertEqual(len(replacement), target.stat().st_size)
                target.write_bytes(replacement)
                refresh()
                self._assert_indexed_body(target, replacement)

    def test_forced_verification_matches_logic_version_rebuild(self):
        def snapshot():
            with closing(get_conn(self.vault)) as conn:
                return (
                    [tuple(row) for row in conn.execute("SELECT * FROM docs ORDER BY path")],
                    [tuple(row) for row in conn.execute("SELECT path, content FROM fts ORDER BY path")],
                    [tuple(row) for row in conn.execute("SELECT id, doc, line FROM memories ORDER BY id")],
                )

        update_index(self.vault)
        self.notes[3].write_bytes(b"- edited\n")
        self.notes[4].unlink()
        result, reads, _ = self._refresh_with_read_count(force=True)
        self.assertEqual(result["changed_docs"], 1)
        self.assertEqual(
            [path.resolve() for path in reads],
            [path.resolve() for path in indexed_files(self.vault)],
        )
        verified = snapshot()
        with closing(get_conn(self.vault)) as conn, conn:
            conn.execute("DELETE FROM index_meta WHERE key = 'logic_version'")
        result, reads, _ = self._refresh_with_read_count()
        self.assertEqual(result["changed_docs"], self.NOTE_COUNT - 1)
        self.assertEqual(
            [path.resolve() for path in reads],
            [path.resolve() for path in indexed_files(self.vault)],
        )
        self.assertEqual(snapshot(), verified)


def _refresh_in_child(vault, database):
    with mock.patch.object(memory, "INDEX_DB", database):
        update_index(vault)


class IndexScanRaceTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.database = index_db_for(self.vault)
        directory = canonical_dir(self.vault)
        self.first = directory / "cc03-a.md"
        self.second = directory / "cc03-b.md"
        self.added = directory / "cc03-c.md"
        self.first.write_bytes(b"- cc03old\n")
        self.second.write_bytes(b"- cc03second\n")
        update_index(self.vault)
        self.committed = self._snapshot()
        self.first.write_bytes(b"- cc03new\n")
        self.second.write_bytes(b"- cc03second-edited\n")

    def _snapshot(self):
        with closing(sqlite3.connect(self.database)) as conn:
            return {
                table: sorted(conn.execute(f"SELECT * FROM {table}"))
                for table in ("docs", "doc_versions", "fts", "memories", "fts_lex", "embeddings")
            }

    def _assert_matches_disk(self):
        with closing(sqlite3.connect(self.database)) as conn:
            for path in (self.first, self.second, self.added):
                raw = path.read_bytes() if path.exists() else None
                args = _path_forms(path)
                self.assertEqual(
                    conn.execute("SELECT digest FROM docs WHERE path IN (?, ?)", args).fetchall(),
                    [(hashlib.sha256(raw).hexdigest(),)] if raw else [], str(path),
                )
                self.assertEqual(
                    conn.execute("SELECT content FROM fts WHERE path IN (?, ?)", args).fetchall(),
                    [(raw.decode(),)] if raw else [], str(path),
                )
                self.assertEqual(
                    conn.execute("SELECT line FROM memories WHERE doc IN (?, ?)", args).fetchall(),
                    [(raw.decode().removeprefix("- ").strip(),)] if raw else [], str(path),
                )
            self.assertCountEqual(
                conn.execute("SELECT memory_id FROM fts_lex"), conn.execute("SELECT id FROM memories"),
            )

    def _refresh_with_change(self, target, change):
        read_bytes = Path.read_bytes
        hook = mock.Mock(side_effect=change)

        def read(path):
            if os.path.realpath(path) == os.path.realpath(target) and not hook.called:
                for attempt in range(25):
                    try:
                        hook()
                        break
                    except PermissionError:
                        # Windows can briefly refuse replace/delete while an
                        # index read or antivirus scanner still holds the file;
                        # retry the injected race itself instead of mistaking
                        # the fixture's sharing violation for a core error.
                        if attempt == 24:
                            raise
                        hook.reset_mock()
                        time.sleep(0.02)
            return read_bytes(path)

        with mock.patch.object(Path, "read_bytes", read):
            try:
                update_index(self.vault)
            finally:
                hook.assert_called_once()

    def _check_race(self, target, change):
        with self.subTest(phase="concurrent refresh"):
            try:
                self._refresh_with_change(target, change)
            except (RuntimeError, OSError) as exc:
                self.assertEqual(self._snapshot(), self.committed)
                if not getattr(exc, "retryable", False):
                    self.assertRegex(f"{type(exc).__name__}: {exc}", r"(?i)retry|try again|重试")
            else:
                self._assert_matches_disk()
        with self.subTest(phase="stable refresh"):
            update_index(self.vault)
            self._assert_matches_disk()
            self.assertEqual(update_index(self.vault)["changed_docs"], 0)
            self._assert_matches_disk()

    def test_delete_after_enumeration_before_read(self):
        self._check_race(self.second, self.second.unlink)

    def test_replace_unread_note_with_already_scanned_note(self):
        self._check_race(self.second, lambda: self.first.replace(self.second))

    def test_repeated_same_path_replacement_exhausts_retries_without_committing(self):
        read_bytes = Path.read_bytes
        replacements = 0

        def read(path):
            nonlocal replacements
            raw = read_bytes(path)
            if os.path.realpath(path) == os.path.realpath(self.first):
                replacements += 1
                self.assertLessEqual(replacements, 3)
                temp = path.with_suffix(".tmp")
                temp.write_bytes(f"- cc03v{replacements:02d}\n".encode())
                temp.replace(path)
            return raw

        with mock.patch.object(Path, "read_bytes", read):
            with self.assertRaisesRegex(RuntimeError, "retry"):
                update_index(self.vault)
        self.assertEqual(replacements, 3)
        self.assertEqual(self._snapshot(), self.committed)
        update_index(self.vault)
        self._assert_matches_disk()

    def test_older_scan_keeps_new_note_committed_by_another_process(self):
        def publish_new_note():
            self.added.write_bytes(b"- cc03added\n")
            worker = multiprocessing.get_context("spawn").Process(
                target=_refresh_in_child, args=(self.vault, self.database),
            )
            worker.start()
            try:
                worker.join(timeout=15)
                self.assertEqual(worker.exitcode, 0)
            finally:
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=5)
            self._assert_matches_disk()
            self.committed = self._snapshot()

        self._check_race(self.first, publish_new_note)

    def test_older_scan_keeps_note_from_new_knowledge_root(self):
        added_root = self.vault / "20-Knowledge" / "new-root"
        added = added_root / "cc03-root-note.md"

        def publish_new_root():
            added_root.mkdir(parents=True)
            added.write_bytes(b"- cc03rootadded\n")
            worker = multiprocessing.get_context("spawn").Process(
                target=_refresh_in_child, args=(self.vault, self.database),
            )
            worker.start()
            try:
                worker.join(timeout=15)
                self.assertEqual(worker.exitcode, 0)
            finally:
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=5)
            with closing(sqlite3.connect(self.database)) as conn:
                self.assertIsNotNone(
                    conn.execute(
                        "SELECT 1 FROM docs WHERE path IN (?, ?)", _path_forms(added)
                    ).fetchone()
                )
            self.committed = self._snapshot()

        self._check_race(self.first, publish_new_root)

    def test_metadata_permission_error_keeps_last_commit(self):
        target = self.second
        real_stat = Path.stat

        def deny_target(path, *args, **kwargs):
            if os.path.realpath(path) == os.path.realpath(target):
                raise PermissionError("metadata denied")
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", deny_target):
            with self.assertRaises(PermissionError):
                update_index(self.vault)
        self.assertEqual(self._snapshot(), self.committed)

    def test_permission_error_keeps_last_commit(self):
        with self.assertRaises(PermissionError):
            self._refresh_with_change(self.second, PermissionError("denied"))
        self.assertEqual(self._snapshot(), self.committed)

    def test_database_error_keeps_last_commit(self):
        self.second.write_bytes(b"- cc03broken\n")
        with closing(sqlite3.connect(self.database)) as conn:
            conn.execute("""CREATE TRIGGER reject_insert BEFORE INSERT ON memories
                         WHEN NEW.line = 'cc03broken' BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "rejected"):
            update_index(self.vault)
        self.assertEqual(self._snapshot(), self.committed)


class UnclassifiedNoteTest(unittest.TestCase):
    """`情境信息/未归类事实.md` is a fact note, not workflow state.

    The promoter writes every fact its classifier could not place into this
    one note. `indexed_files` globbed `50-Agent-Context/*.md` only, so those
    facts were written, stamped and locked — and permanently unsearchable.
    """

    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def target(self):
        return situation_dir(self.vault) / "未归类事实.md"

    def test_unclassified_note_is_indexed(self):
        self.target().write_text(
            "# 未归类事实\n\n- 备用域名指向 mirror 节点（写入 2026-08-16｜来源：Agent提交区/x.md）\n",
            encoding="utf-8",
        )
        update_index(self.vault)
        rows = [m["line"] for m in active_memories(self.vault)]
        self.assertTrue(
            any("备用域名指向 mirror 节点" in line for line in rows),
            "the note the promoter writes to is not in the index",
        )

    def test_unclassified_note_is_searchable_through_every_stream(self):
        self.target().write_text(
            "# 未归类事实\n\n- 备用域名指向 mirror 节点\n", encoding="utf-8"
        )
        update_index(self.vault)
        self.assertTrue(lexical_search(self.vault, "备用域名", limit=5))
        self.assertTrue(fts_search(self.vault, "备用域名", 5)["results"])

    def test_workflow_notes_are_not_indexed(self):
        # 待晋升 / 事实冲突待裁决 / 已裁决 are queues: they duplicate facts that
        # are already indexed, or hold claims that were rejected. Indexing them
        # would put rejected values back into recall.
        (situation_dir(self.vault) / PENDING_FILE).write_text(
            "# 待晋升\n\n- queued-fact-token\n", encoding="utf-8"
        )
        (situation_dir(self.vault) / ADJUDICATED_FILE).write_text(
            "# 事实冲突已裁决\n\n- rejected-fact-token\n", encoding="utf-8"
        )
        update_index(self.vault)
        rows = [m["line"] for m in active_memories(self.vault)]
        self.assertFalse(any("queued-fact-token" in line for line in rows))
        self.assertFalse(any("rejected-fact-token" in line for line in rows))


class SubVolumeIndexTest(unittest.TestCase):
    """Canonical notes split into sub-volume folders must stay searchable.

    Large notes such as 工程执行规则.md / 常用路径与环境.md are sometimes
    split into ``50-Agent-Context/<note>/*.md``. A top-level-only glob left
    those files out of docs / memories / FTS, which is the unindexed-notes
    blind spot doctor reports.
    """

    def setUp(self):
        self.vault = make_scratch_vault()
        self.ctx = canonical_dir(self.vault)

    def tearDown(self):
        destroy_scratch(self.vault)

    def _write(self, rel, body):
        path = self.ctx / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def test_sub_volume_notes_are_indexed_and_searchable(self):
        rules = self._write(
            "工程执行规则/DSH 与插件.md",
            "# DSH 与插件\n\n- 子卷规则令牌 subvol-rules-token 必须先验证\n",
        )
        env = self._write(
            "常用路径与环境/本机路径.md",
            "# 本机路径\n\n- 子卷路径令牌 subvol-env-token 指向 D:/Projects\n",
        )
        names = {p.resolve() for p in indexed_files(self.vault)}
        self.assertIn(rules.resolve(), names)
        self.assertIn(env.resolve(), names)
        update_index(self.vault)
        rows = [m["line"] for m in active_memories(self.vault)]
        self.assertTrue(any("subvol-rules-token" in line for line in rows))
        self.assertTrue(any("subvol-env-token" in line for line in rows))
        self.assertTrue(lexical_search(self.vault, "subvol-rules-token", limit=5))
        self.assertTrue(fts_search(self.vault, "subvol-env-token", 5)["results"])
        with get_conn(self.vault) as conn:
            docs = {
                row["path"]
                for row in conn.execute("SELECT path FROM docs").fetchall()
            }
        self.assertIn(str(rules), docs)
        self.assertIn(str(env), docs)
        report = unindexed_notes(self.vault)
        self.assertFalse(any("DSH 与插件" in f for f in report["files"]))
        self.assertFalse(any("本机路径" in f for f in report["files"]))

    def test_non_indexed_areas_and_hidden_paths_stay_out(self):
        excluded = {
            "Agent提交区/inbox-note.md": "inbox-exclude-token",
            "Agent提交区/已处理/done-note.md": "processed-exclude-token",
            "会话归档/2026-12-01.md": "session-exclude-token",
            "Hermes会话自动归档/2026-12-01.md": "hermes-exclude-token",
            "记忆遗忘区/2026-12/old.md": "forget-exclude-token",
            "情境信息/待晋升.md": "pending-exclude-token",
            "知识库周报/week.md": "weekly-exclude-token",
            "_drafts/hidden.md": "underscore-dir-token",
            ".obsidian/secret.md": "dot-dir-token",
            "工程执行规则/_scratch.md": "underscore-file-token",
            "工程执行规则/.hidden.md": "dot-file-token",
            "工程执行规则/rules.bak.md": "bak-file-token",
            "工程执行规则/README.md": "readme-exclude-token",
            "工程执行规则/note 2.md": "conflict-copy-token",
        }
        for rel, token in excluded.items():
            self._write(rel, f"# skip\n\n- {token}\n")
        kept = self._write(
            "工程执行规则/kept.md",
            "# kept\n\n- kept-subvol-token stays indexed\n",
        )
        indexed = {p.resolve() for p in indexed_files(self.vault)}
        self.assertIn(kept.resolve(), indexed)
        for rel in excluded:
            self.assertNotIn((self.ctx / rel).resolve(), indexed, rel)
        update_index(self.vault)
        rows = [m["line"] for m in active_memories(self.vault)]
        self.assertTrue(any("kept-subvol-token" in line for line in rows))
        for token in excluded.values():
            self.assertFalse(any(token in line for line in rows), token)


class DocFallbackTest(unittest.TestCase):
    """The whole-document fallback must not hand back retired values.

    The doc-level FTS table indexes the entire file, history section included,
    so a note whose only mention of the query sits under 已取代 used to come
    back as a hit with an empty snippet — indistinguishable from a live fact.
    """

    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def _write(self, doc_id, body):
        path = canonical_path(self.vault, doc_id)
        path.write_text(path.read_text(encoding="utf-8") + body, encoding="utf-8")
        return path

    def test_history_only_doc_is_not_returned(self):
        # The only occurrence of the token is retired. Nothing active matches,
        # so the answer is "no result", not "here is the note".
        self._write("env", "\n## 已取代\n- zqxwv-portal retired on 2026-07-01\n")
        update_index(self.vault)
        result = fts_search(self.vault, "zqxwv", 5, include_inactive=False)
        self.assertEqual(result["results"], [], "a retired value was returned as a hit")

    def test_snippet_comes_from_the_active_line(self):
        # Unit-level: the line-level streams answer most queries before this
        # fallback runs, so the boundary is asserted directly rather than
        # through a query that may never reach it.
        path = self._write(
            "env",
            "\n- zqxwv-portal lives on host alpha\n\n## 已取代\n- zqxwv-portal lived on host beta\n",
        )
        snippet, kind = _doc_match(path, "zqxwv")
        self.assertIn("alpha", snippet)
        self.assertNotIn("beta", snippet)
        self.assertEqual(kind, "line")

    def test_doc_match_refuses_a_history_only_hit(self):
        path = self._write("env", "\n## 已取代\n- zqxwv-portal retired\n")
        self.assertIsNone(_doc_match(path, "zqxwv"))

    def test_title_match_quotes_the_first_active_line(self):
        # No fact line contains the token, but the note is *about* it. Return
        # the note with real context instead of an empty snippet.
        path = self._write("env", "\n- pkghost runs on the lab machine\n")
        path.rename(path.with_name("pkghost-notes.md"))
        canonical_path(self.vault, "env").write_text("# env\n", encoding="utf-8")
        update_index(self.vault)
        result = fts_search(self.vault, "pkghost", 5)
        self.assertTrue(result["results"])
        self.assertTrue(result["results"][0]["snippet"])

def hashlib_hex(vault):
    import hashlib
    return hashlib.sha256(str(vault.resolve()).encode("utf-8")).hexdigest()

if __name__ == "__main__":
    unittest.main()
