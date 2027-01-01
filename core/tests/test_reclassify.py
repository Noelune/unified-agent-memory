import unittest
from test_common import destroy_scratch, make_scratch_vault
from unified_memory.app.maintain import repair
from unified_memory.infra.vault import canonical_path, situation_dir


class ReclassifyTest(unittest.TestCase):
    def test_moves_unclassified_bullets_to_canonical_or_tools(self):
        vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, vault)
        path = situation_dir(vault) / '未归类事实.md'
        path.write_text('# 未归类事实\n\n- 用户偏好：回复保持简洁 ^c-aaaaaaaaaaaaaaaa\n- 随机杂项 ^c-bbbbbbbbbbbbbbbb\n', encoding='utf-8')
        moved = repair.reclassify_unclassified(vault)
        self.assertEqual(moved, 2)
        remaining = path.read_text(encoding='utf-8')
        self.assertNotIn('- 用户偏好', remaining)
        self.assertNotIn('- 随机杂项', remaining)
        self.assertIn('用户偏好：回复保持简洁', canonical_path(vault, 'prefs').read_text(encoding='utf-8'))
        self.assertIn('随机杂项', canonical_path(vault, 'tools').read_text(encoding='utf-8'))
        self.assertEqual(repair.reclassify_unclassified(vault), 0)


if __name__ == '__main__':
    unittest.main()
