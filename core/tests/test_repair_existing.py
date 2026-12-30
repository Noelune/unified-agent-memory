# -*- coding: utf-8 -*-
import unittest
from pathlib import Path

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import promoter
from unified_memory.app.maintain import recovery
from unified_memory.app.govern import queue
from unified_memory.infra.vault import canonical_path, read_maybe

class RepairExistingTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def seed(self, doc, facts):
        path = canonical_path(self.vault, doc)
        path.write_text(path.read_text(encoding="utf-8") + "".join(f"- {f}\n" for f in facts), encoding="utf-8")

    def test_dry_run_changes_nothing(self):
        self.seed("rules", ["verify builds before claiming success（示例）"])
        before = read_maybe(canonical_path(self.vault, "rules"))
        promoter.repair_existing(self.vault, dry_run=True)
        self.assertEqual(read_maybe(canonical_path(self.vault, "rules")), before)

    def test_preserves_different_sources_and_removes_exact_duplicates_and_placeholders(self):
        self.seed("ui", [
            "prefers dark theme in the UI（写入 2026-08-01｜来源：Agent提交区/x.md）",
            "prefers dark theme in the UI（写入 2026-08-01｜来源：Agent提交区/x.md）",
            "prefers dark theme in the UI（写入 2026-08-02｜来源：Agent提交区/y.md）",
            "示例：a placeholder（示例，替换为你的内容）",
        ])
        result = promoter.repair_existing(self.vault, dry_run=False, templates=True)
        text = read_maybe(canonical_path(self.vault, "ui"))
        self.assertIn("prefers dark theme in the UI（写入 2026-08-01｜来源：Agent提交区/x.md）", text)
        self.assertEqual(text.count("（写入 2026-08-01｜来源：Agent提交区/x.md）"), 1)
        self.assertIn("（写入 2026-08-02｜来源：Agent提交区/y.md）", text)
        self.assertNotIn("示例：a placeholder", text)
        self.assertGreaterEqual(result["removed_items"], 2)
        backup = Path(result["backup_root"])
        self.assertTrue(backup.is_dir())
        self.assertGreaterEqual(len(list(backup.glob("*.md"))), 1)

    def test_keeps_real_urls_with_example(self):
        self.seed("env", ["the docs mirror lives at https://example.com/docs"])
        promoter.repair_existing(self.vault, dry_run=False)
        self.assertIn("https://example.com/docs", read_maybe(canonical_path(self.vault, "env")))

    def test_templates_are_opt_in_and_manual_repair_restores_the_original_group(self):
        path = canonical_path(self.vault, 'ui')
        protected = ('- 示例：placeholder\n' * 2 + '- proposed\n' * 2 + '- previous\n' * 2
                     + '- same（写入 2020-01-01｜来源：one）\n- same（写入 2020-01-01｜来源：two）\n'
                     + '## 已取代\n' + '- historic\n' * 2)
        original = ('- same line\n- same line ^c-1234567890abcdef\n' + protected).encode()
        path.write_bytes(original)
        queue.append_conflict(self.vault, 'proposed', 'previous', 'test')
        preview = promoter.repair_existing(self.vault, dry_run=True)
        self.assertEqual((preview['changed'], preview['removed_items']), (0, 0))
        self.assertEqual(path.read_bytes(), original)
        result = promoter.repair_existing(self.vault)
        self.assertEqual(result['status'], 'verified')
        self.assertEqual(path.read_bytes(), ('- same line ^c-1234567890abcdef\n' + protected).encode())
        self.assertEqual((Path(result['backup_root']) / path.name).read_bytes(), original)
        self.assertEqual(recovery.recover(self.vault, result['operation'], confirm=True)['status'], 'restored')
        self.assertEqual(path.read_bytes(), original)

if __name__ == "__main__":
    unittest.main()
