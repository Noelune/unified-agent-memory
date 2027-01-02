import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from unified_memory.infra.hookstate import transcript_version


class TranscriptVersionTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve(strict=True)
        self.folder = self.root / 'sessions'
        self.folder.mkdir()
        self.path = self.folder / 'session.jsonl'
        self.path.write_text('{}\n', encoding='utf-8')

    def make_link(self, target):
        link = self.root / 'alias'
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
        except OSError as error:
            if getattr(error, 'winerror', None) == 1314:
                self.skipTest('Windows symlink privilege unavailable')
            raise
        return link

    @unittest.skipUnless(os.name == 'posix', 'POSIX // alias; Windows 8.3 short names need real CI coverage')
    def test_same_file_with_different_spelling(self):
        alias = Path('/' + str(self.path))
        self.assertNotEqual(alias, alias.resolve(strict=True))
        self.assertEqual(transcript_version(alias), transcript_version(self.path))

    def test_different_resolved_file_rejected(self):
        other = self.root / 'other.jsonl'
        other.touch()
        with patch.object(Path, 'resolve', return_value=other):
            with self.assertRaisesRegex(ValueError, '^transcript redirected$'):
                transcript_version(self.path)

    @unittest.skipUnless(hasattr(os, 'symlink'), 'requires symlinks')
    def test_file_symlink_rejected(self):
        link = self.make_link(self.path)
        with self.assertRaisesRegex(ValueError, '^transcript redirected$'):
            transcript_version(link)

    @unittest.skipUnless(hasattr(os, 'symlink'), 'requires symlinks')
    def test_parent_symlink_rejected(self):
        link = self.make_link(self.folder)
        with self.assertRaisesRegex(ValueError, '^transcript redirected$'):
            transcript_version(link / self.path.name)

    @unittest.skipUnless(hasattr(os, 'symlink'), 'requires symlinks')
    def test_symlink_within_root_rejected(self):
        link = self.make_link(self.folder)
        with self.assertRaisesRegex(ValueError, '^transcript redirected$'):
            transcript_version(link / self.path.name, root=self.root)

    def test_relative_path_rejected(self):
        with self.assertRaisesRegex(ValueError, '^transcript redirected$'):
            transcript_version(self.path.relative_to(self.root))

    def test_parent_traversal_rejected(self):
        with self.assertRaisesRegex(ValueError, '^transcript redirected$'):
            transcript_version(self.folder / '..' / self.folder.name / self.path.name)

    def test_directory_rejected(self):
        with self.assertRaisesRegex(ValueError, '^not a transcript file$'):
            transcript_version(self.folder)
