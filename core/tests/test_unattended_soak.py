import datetime as dt
import io
import os
import time
import unittest
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import test_inventory_snapshot as inventory
from unified_memory import catchup
from unified_memory.app import system
from unified_memory.app.govern import queue, report
from unified_memory.app.maintain.findings import REVIEWS
from unified_memory.domain.markdown import write_stamp
from unified_memory.infra import taskqueue
from unified_memory.infra.providers import embed
from unified_memory.infra.store import audit_rows, index_counts
from unified_memory.infra.store.search_index import fts_search
from unified_memory.infra.vault import canonical_dir, canonical_path


class UnattendedSoakTest(unittest.TestCase):
    def test_review_has_no_operator_gate(self):
        output = io.StringIO()
        with redirect_stdout(output):
            report.print_conflict_warning({'conflicts': 1})
        self.assertIn('automatic review; original retained', output.getvalue())
        self.assertEqual(REVIEWS['review-classification'], 'reviewed')
        self.assertEqual(REVIEWS['review-scope'], 'restricted')

    def set_clock(self):
        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(self.clock.timestamp(), tz)

        class Day(dt.date):
            @classmethod
            def today(cls):
                return cls.fromtimestamp(self.clock.timestamp())

        self.enterContext(patch.object(dt, 'datetime', Clock))
        self.enterContext(patch.object(dt, 'date', Day))
        self.enterContext(patch.object(time, 'time', lambda: self.clock.timestamp()))

    def test_fortnight(self):
        fixture = inventory.InventorySnapshotTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.empty_queues()
        vault = fixture.vault
        root = canonical_dir(vault)
        inbox = root / 'Agent提交区'
        note = canonical_path(vault, 'env')
        start = dt.datetime(2026, 12, 28, 12)
        self.clock = start
        self.set_clock()
        requests = []
        outages = {1, 6}
        failed = []

        def vectors(texts, timeout_s=None):
            requests.append(len(texts))
            current = (self.clock - start).days
            if current in outages and current not in failed:
                failed.append(current)
                raise TimeoutError('simulated outage')
            return [[1.0] * embed.EMBED_DIMS for text in texts]

        self.enterContext(patch.object(embed, 'configured', return_value=True))
        self.enterContext(patch.object(embed, 'circuit_open', return_value=False))
        self.enterContext(patch.object(embed, 'embed_texts', vectors))
        self.addCleanup(embed.reset_circuit)
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('offline')))
        old = '【项目：甲】同步端口：8443（自2026-12-01起）'
        new = '【项目：甲】同步端口改为 9443（自2026-12-21起）'
        weak = '【待证】【项目：乙】封面字体：宋体（自2026-12-01起）'
        low = '【低置信】【项目：丙】主题颜色：紫罗兰（自2026-12-01起）'
        reliable = {0: '环境路径是 C:/example/new-path', 4: '构建产物必须经过 typecheck 才能合并'}
        external = root / 'field.md'
        sources = {}
        baseline = set(inbox.glob('*.md'))
        samples = []
        promoted = 0
        retries = 0
        for day in range(15):
            self.clock = start + dt.timedelta(days=day)
            if day in reliable or day == 9:
                source = inbox / f'tester-{self.clock:%Y%m%d}-01.md'
                text = f'- {weak}\n- {low}\n' if day == 9 else f'- {reliable[day]}\n'
                source.write_text(text, encoding='utf-8')
                sources[source.name] = source.read_bytes()
            if day == 0:
                note.write_text(f'- {old}{write_stamp("prior.md", "2026-12-01")} ^c-0123456789abcdef\n', encoding='utf-8')
                (inbox / 'revision.md').write_text(f'- {new}\n', encoding='utf-8')
                queue.append_conflict(vault, new, old, 'revision.md', 'env')
            if day == 1:
                external.write_text('- violet meadow deployment（写入 2026-12-28｜来源：seed） ^c-2123456789abcdef\n'
                                    '- cedar temporary orchid（写入 2026-12-28｜来源：seed｜有效至 2026-12-31） ^c-1123456789abcdef\n',
                                    encoding='utf-8')
            if day == 6:
                changed = external.read_text(encoding='utf-8').replace('violet meadow', 'golden garden')
                external.write_text(changed, encoding='utf-8')
            for minute in ((0, 6) if day in (1, 6, 7, 14) else (0,)):
                self.clock = self.clock.replace(minute=minute)
                jobs = catchup.run(vault, now=self.clock, config={'digest.enabled': 'false'})['jobs']
                promoted += jobs['promote'].get('promoted', 0)
                snapshot = system.inventory_snapshot(vault)
                counts = index_counts(vault)
                items = taskqueue.load(vault)['items']
                actions = Counter(row['action'] for row in audit_rows(vault))
                pending = set(inbox.glob('*.md')) - baseline
                conflicts = queue.read_conflicts(vault)
                handles = len(os.listdir('/proc/self/fd')) if Path('/proc/self/fd').is_dir() else None
                files = sum(path.is_file() for path in vault.rglob('*'))
                samples.append((files, handles, sum(actions.values()), len(items), len(pending), len(conflicts)))
                stock = [snapshot[key] for key in ('effectiveFacts', 'dormant', 'disputed', 'isolated')]
                with self.subTest(day=day, minute=minute):
                    self.assertTrue(jobs['doctor']['published'])
                    self.assertTrue(snapshot['comparable'])
                    self.assertLessEqual(len(items), 6)
                    self.assertLessEqual(len(pending), 2)
                    self.assertLessEqual(len(conflicts), 1)
                    self.assertLessEqual(files, samples[0][0] + 24)
                    if handles is not None:
                        self.assertLessEqual(handles, samples[0][1] + 2)
                    self.assertLessEqual(sum(actions.values()), 16 + 5 * len(samples))
                    if day in outages and minute == 0:
                        self.assertGreater(counts['missingVectors'], 0)
                        self.assertEqual(jobs['vectors']['status'], 'degraded')
                    elif day in outages:
                        self.assertEqual(jobs['retry']['status'], 'ok')
                        self.assertEqual(counts['missingVectors'], 0)
                        retries += 1
                    if day == 5:
                        self.assertEqual(fts_search(vault, 'violet', 3)['count'], 1)
                    if day >= 7:
                        self.assertFalse(conflicts)
                    if day >= 9:
                        self.assertNotIn(old, queue.disputed_facts(vault))
                        self.assertCountEqual([item['key'] for item in queue.pending_facts(vault)],
                                              [queue.fact_key(text.split('】', 1)[1]) for text in (weak, low)])
                        self.assertEqual(stock, [4, 0, 0, 2])
        body = '\n'.join(path.read_text(encoding='utf-8') for path in root.glob('*.md'))
        facts = [body.count(fact) for fact in (*reliable.values(), old, 'golden garden', 'cedar temporary orchid')]
        peaks = []
        for column in zip(*samples):
            values = [value for value in column if value is not None]
            if values:
                peaks.append(max(values))
        decisions = {key: count for key, count in actions.items() if key.startswith('decide:')}
        print(f'C3 rounds={len(samples)} stock={stock} facts={facts} promoted={promoted} decisions={decisions} '
              f'calls={len(requests)} rows={sum(requests)} batches={requests} outages={failed} retry={retries} '
              f'vectors={counts["vectors"]} missing={counts["missingVectors"]} backlog={snapshot["backlogState"]} '
              f'first={samples[0]} peak={peaks} final={samples[-1]}')
        self.assertEqual(failed, [1, 6])
        self.assertEqual(retries, 2)
        self.assertLessEqual(len(requests), 10)
        self.assertLessEqual(sum(requests), 16)
        self.assertEqual(promoted, len(reliable))
        self.assertEqual({key: count for key, count in decisions.items() if key != 'decide:暂缓'}, {'decide:保留旧': 1})
        self.assertLessEqual(actions['decide:暂缓'], 2)
        self.assertEqual(facts, [1] * 5)
        for excluded in (new, '封面字体：宋体', '主题颜色：紫罗兰', 'violet meadow'):
            self.assertNotIn(excluded, body)
        self.assertEqual(fts_search(vault, 'violet', 3)['count'], 0)
        self.assertEqual(fts_search(vault, 'golden', 3)['count'], 1)
        self.assertEqual(counts['missingVectors'], 0)
        self.assertEqual(snapshot['backlogState'], 'empty')
        self.assertFalse(conflicts)
        self.assertEqual(pending, {source})
        for name, original in sources.items():
            copies = [path for path in (inbox / name, inbox / '已处理' / name) if path.is_file()]
            self.assertEqual([path.read_bytes() for path in copies], [original])
        self.assertLessEqual(samples[-1][0], samples[-3][0] + 1)
        self.assertLessEqual(samples[-1][2] - samples[-3][2], 4)
        self.assertEqual(stock, [4, 0, 0, 2])
