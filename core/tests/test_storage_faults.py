import datetime as dt
import errno
import json
import os
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import test_inventory_snapshot as inventory
from unified_memory import catchup
from unified_memory.app import system
from unified_memory.app.lifecycle import progress
from unified_memory.infra import taskqueue
from unified_memory.infra.schedule import completed_periods, mark_schedule_run, read_schedule_state, schedule_state_path
from unified_memory.infra.store import update_index
from unified_memory.infra.store.search_index import fts_search
from unified_memory.infra.vault import canonical_dir, canonical_path


class StorageFaultTest(unittest.TestCase):
    def setUp(self):
        fixture = inventory.InventorySnapshotTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.empty_queues()
        self.vault = fixture.vault
        self.root = canonical_dir(self.vault)
        self.now = dt.datetime(2026, 10, 28, 12)

    def patrol(self, now=None):
        return catchup.run(self.vault, now=now or self.now, config={'digest.enabled': 'false'})

    def check_write_failure(self, code):
        source = self.root / 'Agent提交区' / 'tester-20261028-01.md'
        source.write_text('- 环境路径是 C:/example/new-path\n', encoding='utf-8')
        original = source.read_bytes()
        destination = canonical_path(self.vault, 'env')
        prior = destination.read_bytes()
        replace = os.replace

        def reject(origin, target, *args, **kwargs):
            if os.fspath(target) == str(destination):
                raise OSError(code, os.strerror(code))
            return replace(origin, target, *args, **kwargs)

        with patch.object(os, 'replace', reject):
            failed = self.patrol()['jobs']['promote']
        self.assertEqual(failed['status'], 'failed')
        self.assertIn(os.strerror(code), failed['detail'])
        self.assertEqual(json.loads(progress.state_path(self.vault).read_text(encoding='utf-8'))['status'], 'failed')
        self.assertNotIn('last_promote', read_schedule_state(self.vault))
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(destination.read_bytes(), prior)
        self.assertEqual(self.patrol()['jobs']['promote']['status'], 'ran')
        self.assertFalse(source.exists())
        self.assertEqual((source.parent / '已处理' / source.name).read_bytes(), original)
        self.assertEqual(self.patrol()['jobs']['promote']['status'], 'skipped')
        self.assertEqual(destination.read_bytes().count(b'new-path'), 1)
        self.assertEqual(fts_search(self.vault, 'new-path', 5)['count'], 1)

    def test_disk_full(self):
        self.check_write_failure(errno.ENOSPC)

    def test_read_only(self):
        self.check_write_failure(errno.EROFS)

    def test_patrol_cannot_open_writer(self):
        source = self.root / 'Agent提交区' / 'tester-20261028-01.md'
        source.write_text('- 环境路径是 C:/example/new-path\n', encoding='utf-8')
        original = source.read_bytes()
        open_file = os.open
        for code in (errno.EROFS, errno.ENOSPC):
            def deny(path, flags, *args, **kwargs):
                if flags & (os.O_CREAT | os.O_RDWR | os.O_WRONLY) and str(path).startswith(str(self.vault)):
                    raise OSError(code, os.strerror(code))
                return open_file(path, flags, *args, **kwargs)

            with self.subTest(code=code), patch.object(os, 'open', deny):
                report = self.patrol()
                self.assertIsNone(report['check'])
                self.assertEqual(report['jobs']['doctor']['status'], 'failed')
                self.assertEqual(report['jobs']['doctor']['detail'], errno.errorcode[code])
                self.assertEqual(report['jobs']['promote']['status'], 'skipped')
                self.assertNotIn('last_promote', read_schedule_state(self.vault))
                self.assertEqual(source.read_bytes(), original)
        self.assertEqual(self.patrol()['jobs']['promote']['status'], 'ran')
        self.assertEqual((source.parent / '已处理' / source.name).read_bytes(), original)

    def test_legacy_schedule_and_bounded_receipts(self):
        legacy = {'last_promote': '2026-10-28', 'last_forget': '2026-10-28'}
        schedule_state_path(self.vault).write_text(json.dumps(legacy), encoding='utf-8')
        due = catchup.due(self.vault, self.now)
        self.assertFalse(due['promote'])
        self.assertFalse(due['forget'])
        self.assertEqual(read_schedule_state(self.vault), legacy)
        for offset in range(1, 70):
            day = (self.now.date() + dt.timedelta(days=offset)).isoformat()
            mark_schedule_run(self.vault, 'promote', day)
        mark_schedule_run(self.vault, 'promote', day)
        state = read_schedule_state(self.vault)
        self.assertEqual(len(completed_periods(state, 'promote')), 64)
        self.assertEqual(state['last_forget'], legacy['last_forget'])
        self.assertFalse(catchup.due(self.vault, self.now + dt.timedelta(days=6))['promote'])

    def test_jump_and_return_to_completed_periods(self):
        def statuses(offset):
            report = self.patrol(self.now + dt.timedelta(days=offset))
            return tuple(report['jobs'][name]['status'] for name in ('promote', 'forget')) + (report['drift']['status'],)

        ran = ('ran',) * 3
        skipped = ('skipped',) * 3
        self.assertEqual(statuses(0), ran)
        self.assertEqual(statuses(28), ran)
        self.assertEqual(statuses(0), skipped)
        self.assertEqual(statuses(1), ('ran', 'skipped', 'ran'))
        self.assertEqual(statuses(7), ran)
        self.assertEqual(statuses(28), skipped)
        self.assertEqual(statuses(35), ran)

    def test_cross_zone_midnight_and_repeated_hour(self):
        east = ZoneInfo('America/New_York')
        west = ZoneInfo('America/Denver')
        first = dt.datetime(2026, 11, 1, 1, 30, tzinfo=east)
        second = first.replace(fold=1)
        self.assertEqual(second.timestamp() - first.timestamp(), 3600)
        self.assertNotEqual(first.date(), first.astimezone(west).date())
        for instant, expected in ((first, 'ran'), (first.astimezone(west), 'ran'), (second, 'skipped')):
            self.assertEqual(self.patrol(instant)['jobs']['promote']['status'], expected)
        self.assertTrue(catchup.due(self.vault, first + dt.timedelta(days=1, hours=3))['forget'])

    def test_empty_vault(self):
        report = self.patrol()
        self.assertTrue(report['jobs']['doctor']['published'])
        self.assertEqual(fts_search(self.vault, 'missing', 3)['count'], 0)
        snapshot = system.inventory_snapshot(self.vault)
        self.assertTrue(snapshot['comparable'])
        self.assertEqual([snapshot[name] for name in ('effectiveFacts', 'dormant', 'disputed', 'isolated')], [0] * 4)
        self.assertEqual(snapshot['backlogState'], 'empty')
        self.assertEqual(self.patrol()['jobs']['promote']['status'], 'skipped')

    def test_large_vault_repeated_patrol(self):
        for batch in range(12):
            start = batch * 250
            lines = [f'- warehouse rack{number:05} region{number * 17} node{number * 33}\n'
                     for number in range(start, start + 250)]
            (self.root / f'racks-{batch}.md').write_text('# Racks\n' + ''.join(lines), encoding='utf-8')
        for iteration in range(2):
            report = self.patrol()
            self.assertTrue(report['jobs']['doctor']['published'])
            self.assertEqual(report['jobs']['promote']['status'], 'skipped' if iteration else 'ran')
            hits = fts_search(self.vault, 'warehouse', 4)
            self.assertEqual(hits['count'], 4)
            self.assertEqual(len({hit['doc'] for hit in hits['results']}), 4)
            self.assertEqual(fts_search(self.vault, 'rack02999', 4)['results'][0]['doc'], 'racks-11.md')
            self.assertEqual(update_index(self.vault)['changed_docs'], 0)
            self.assertEqual(system.inventory_snapshot(self.vault)['effectiveFacts'], 3000)
            self.assertEqual(len(taskqueue.load(self.vault)['items']), 0)
