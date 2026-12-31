# -*- coding: utf-8 -*-
import io
import os
import unittest
from argparse import Namespace
from contextlib import redirect_stdout

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import memory as mem_mod
from unified_memory.infra.vault import canonical_dir, canonical_path, situation_dir

class ShowArbitraryTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def test_show_custom_note(self):
        custom = canonical_dir(self.vault) / "实体.md"
        custom.write_text("- the staging server runs on 127.0.0.1:8080\n", encoding="utf-8")
        buf = io.StringIO()
        with redirect_stdout(buf):
            mem_mod.cmd_show(Namespace(doc="实体.md"))
        out = buf.getvalue()
        self.assertIn("实体.md", out)
        self.assertIn("staging server", out)

    def test_show_accepts_the_suffixless_wikilink_spelling(self):
        # `上下文索引.md` links notes the way Obsidian does — `[[实体]]`, no
        # suffix. Refusing that spelling rejected the one form the vault itself
        # writes, so a name copied straight out of the index did not resolve.
        custom = canonical_dir(self.vault) / "我的偏好摘要.md"
        custom.write_text("- prefers terse answers\n", encoding="utf-8")
        buf = io.StringIO()
        with redirect_stdout(buf):
            mem_mod.cmd_show(Namespace(doc="我的偏好摘要"))
        out = buf.getvalue()
        self.assertIn("我的偏好摘要.md", out)
        self.assertIn("terse answers", out)

    def test_show_names_an_unsuffixed_miss_not_found(self):
        # The refusal has to describe the name the caller typed. Before
        # `note_named` was normalized first, a bare name failed the `*.md`
        # shape check and was reported as an invalid name — the wrong reason,
        # and an unactionable one: the caller's spelling was never the problem.
        with self.assertRaises(SystemExit) as raised:
            mem_mod.cmd_show(Namespace(doc="不存在的笔记"))
        message = str(raised.exception)
        self.assertIn("no such canonical note", message)
        self.assertNotIn("invalid document name", message)

    def test_show_rejects_traversal(self):
        with self.assertRaises(SystemExit):
            mem_mod.cmd_show(Namespace(doc="../secret.md"))

    def test_show_rejects_unknown_note(self):
        with self.assertRaises(SystemExit):
            mem_mod.cmd_show(Namespace(doc="nope.md"))

    def test_show_opens_unique_indexed_subdir_note_by_basename(self):
        sub = canonical_dir(self.vault) / "常用路径与环境" / "其它经验-历史卷.md"
        sub.parent.mkdir()
        sub.write_text("- subdir sentinel\n", encoding="utf-8")
        buf = io.StringIO()
        with redirect_stdout(buf):
            mem_mod.cmd_show(Namespace(doc="其它经验-历史卷.md"))
        self.assertIn("subdir sentinel", buf.getvalue())

    def test_show_refuses_ambiguous_subdir_basenames(self):
        for folder, sentinel in (("卷甲", "sentinel-a"), ("卷乙", "sentinel-b")):
            sub = canonical_dir(self.vault) / folder / "同名笔记.md"
            sub.parent.mkdir()
            sub.write_text(f"- {sentinel}\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            mem_mod.cmd_show(Namespace(doc="同名笔记.md"))

class ShowNoteBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.ctx = canonical_dir(self.vault)
        self.outside = self.vault.parent / "outside.md"
        self.outside.write_text("- outsidesentinel\n", encoding="utf-8")

    def _assert_link_refused(self, note, target):
        try:
            note.symlink_to(target)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"Cannot create a file symlink: {exc}")
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as raised:
            mem_mod.cmd_show(Namespace(doc=note.name))
        self.assertNotIn("outsidesentinel", output.getvalue())
        self.assertNotIn("outsidesentinel", str(raised.exception))

    def test_show_rejects_external_broken_and_directory_fixed_ids(self):
        canonical = canonical_path(self.vault, "env")
        directory = self.vault.parent / "outside-dir"
        directory.mkdir()
        for target in (self.outside, self.vault.parent / "missing.md", directory):
            canonical.unlink(missing_ok=True)
            try:
                canonical.symlink_to(target, target_is_directory=target == directory)
            except (NotImplementedError, OSError) as exc:
                self.skipTest(f"Cannot create fixed-id link: {exc}")
            with self.subTest(target=target):
                with self.assertRaises(SystemExit):
                    mem_mod.cmd_show(Namespace(doc="env"))

    def test_show_refuses_external_link(self):
        self._assert_link_refused(self.ctx / "外部笔记.md", self.outside)

    def test_show_refuses_external_unclassified_link(self):
        note = situation_dir(self.vault) / "未归类事实.md"
        note.unlink(missing_ok=True)
        self._assert_link_refused(note, self.outside)

    def test_show_refuses_broken_and_cyclic_links(self):
        broken = self.ctx / "失效.md"
        cycle = self.ctx / "循环.md"
        for note, target in ((broken, self.vault.parent / "missing.md"), (cycle, cycle)):
            with self.subTest(note=note.name):
                self._assert_link_refused(note, target)

    def test_show_refuses_link_with_trailing_target_separator(self):
        target = self.ctx / "valid.md"
        target.write_text("- valid body\n", encoding="utf-8")
        note = self.ctx / "trailing.md"
        try:
            os.symlink(str(target) + "/", note)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"Cannot create trailing-target link: {exc}")
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            mem_mod.cmd_show(Namespace(doc=note.name))

    def test_show_rejects_nested_and_non_markdown_target_links(self):
        nested = self.ctx / "工程执行规则" / "nested.md"
        nested.parent.mkdir(exist_ok=True)
        nested.write_text("- nested body\n", encoding="utf-8")
        self._assert_link_refused(self.ctx / "nested-alias.md", nested)
        plain = self.ctx / "plain.txt"
        plain.write_text("- plain body\n", encoding="utf-8")
        self._assert_link_refused(self.ctx / "plain-alias.md", plain)

    def test_show_keeps_chinese_note_with_or_without_suffix(self):
        note = self.ctx / "中文对照.md"
        note.write_text("- 普通笔记 insidesentinel\n", encoding="utf-8")
        for name in (note.name, note.stem):
            with self.subTest(name=name):
                output = io.StringIO()
                with redirect_stdout(output):
                    mem_mod.cmd_show(Namespace(doc=name))
                self.assertIn("普通笔记 insidesentinel", output.getvalue())


if __name__ == "__main__":
    unittest.main()
