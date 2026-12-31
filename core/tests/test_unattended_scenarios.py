"""Unattended acceptance: the only mutating entry points are events and startup."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest


CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
END = dt.datetime.now(dt.timezone.utc).replace(microsecond=0) - dt.timedelta(minutes=2)
MIDNIGHT = END.replace(hour=0, minute=0, second=0)
START = (END - dt.timedelta(hours=2)).isoformat()
BEFORE = (MIDNIGHT - dt.timedelta(seconds=1)).isoformat()
BOUNDARY = MIDNIGHT.isoformat()
EARLIER = (END.date() - dt.timedelta(days=28)).isoformat()
LATER = (END.date() - dt.timedelta(days=10)).isoformat()
OLD = f'【项目：甲】同步端口：8443（自{EARLIER}起）'
NEW = f'【项目：甲】同步端口改为 9443（自{LATER}起）'
RULE = '构建产物必须经过 typecheck 才能合并'
WEAK = f'【项目：甲】上传端口：8011（自{EARLIER}起）'
OTHER = f'【项目：乙】下载端口：8022（自{EARLIER}起）'
CONTROL = 'cedar durable control'
EXPIRES = 'cedar temporary orchid'
HELD = 'cedar quiet blossom'
FOREIGN = '外部项目必须运行 cedar foreign orchard 校验'
CHECK = '发布前必须运行 pytest 验证单元测试'
VIOLET = 'violet sample'
RESTORABLE = f'# Notes\r\n- {VIOLET}（写入 2020-01-01｜来源：old.md） ^c-3333333333333333\r\n'.encode()


def wait_for(path):
    deadline = time.monotonic() + 12
    while not path.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(path.name)
        time.sleep(.02)


def install_simulation():
    root = Path(os.environ['B22_ROOT'])
    if not (root / '.unattended-fixture').is_file():
        raise SystemExit('no sandbox')

    def local_only(event, _args):
        if event in ('socket.connect', 'socket.getaddrinfo'):
            raise OSError('external services disabled')
        if event == 'open' and _args[0] == str(root / 'vault' / 'outside.md'):
            (root / 'outside-read').touch()
            raise PermissionError('outside authorized notes')

    sys.addaudithook(local_only)
    instant = dt.datetime.fromisoformat(os.environ['B22_CLOCK'].replace('Z', '+00:00'))
    stamp = instant.timestamp()
    original_format = time.strftime

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(stamp, tz)

    class Day(dt.date):
        @classmethod
        def today(cls):
            return cls.fromtimestamp(stamp)

    dt.datetime = Clock
    dt.date = Day
    time.time = lambda: stamp
    time.strftime = lambda fmt, *args: original_format(fmt, *(args or (time.localtime(stamp),)))

    from unified_memory.infra.providers import embed
    from unified_memory.app.ingest import digest
    from unified_memory.app.lifecycle import adapters

    def log(name):
        with (root / 'provider.log').open('a', encoding='utf-8', newline='\n') as stream:
            stream.write(name + '\n')

    def vectors(texts, timeout_s=None):
        log('query' if timeout_s == embed.QUERY_TIMEOUT_S else 'batch')
        return [[1.0] * embed.EMBED_DIMS for _ in texts]

    def extract(transcript):
        log('extract')
        return [RULE] if RULE in transcript else []

    def deliver(_vault, _request):
        log('delivery')
        raise TimeoutError('host acknowledgement lost')

    embed.configured = lambda: os.environ.get('B22_PROVIDER') == 'local'
    embed.embed_texts = vectors
    digest.chat_extract_facts = extract
    adapters.register(adapters.AdapterSpec('local-host', '1', 'post_commit', 2, ('event',), ('ack',), True,
                                           'isolated host'), deliver, probe=lambda _vault: True)
    writer = os.environ.get('B22_WRITER')
    if writer:
        (root / writer).touch()
        for agent in ('alpha', 'beta', 'gamma'):
            wait_for(root / agent)
    fault = os.environ.get('B22_INTERRUPT')
    if fault == 'fail-index':
        from unified_memory.app.maintain import dispatch

        def unavailable(*args, **kwargs):
            raise OSError('temporary index outage')

        dispatch.update_index = unavailable
    elif fault == 'claim':
        from unified_memory.app.govern import source_tx
        mark = source_tx.mark_claim

        def pause(vault, claim, status):
            if status == 'claimed':
                (root / 'moved').touch()
                wait_for(root / 'release')
                os._exit(48)
            return mark(vault, claim, status)

        source_tx.mark_claim = pause
    elif fault == 'short-wait':
        from unified_memory.infra import lock
        retry = lock._wait_for_retry
        lock._wait_for_retry = lambda path, deadline, timeout, poll: retry(path, time.monotonic(), timeout, poll)
    elif fault == 'after-create':
        audit = digest.record_audit

        def interrupt(vault, agent, action, target, *args, **kwargs):
            if action == 'digest' and target.startswith('digest-archive-'):
                os._exit(47)
            return audit(vault, agent, action, target, *args, **kwargs)

        digest.record_audit = interrupt


class Sandbox:
    def __init__(self, root: Path, scenario: int):
        self.root = root.resolve()
        self.vault = self.root / 'vault'
        self.context = self.vault / '50-Agent-Context'
        self.inbox = self.context / 'Agent提交区'
        self.note = self.context / '常用路径与环境.md'
        self.evidence = self.context / '情境信息' / '裁决证据'
        self.scope = hashlib.sha256(str(self.vault).encode()).hexdigest()[:16]
        self.database = self.root / f'index-{self.scope}.db'
        self.config = self.root / 'local.yaml'
        from unified_memory.infra.hookstate import vault_id
        self.hook_id = vault_id(self.vault)
        self.hooks = self.root / 'hooks' / 'vaults' / self.hook_id
        self.env = {
            'HOME': str(self.root), 'USERPROFILE': str(self.root), 'TZ': 'UTC', 'PYTHONUTF8': '1',
            'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONNOUSERSITE': '1',
            'PYTHONPATH': os.pathsep.join(map(str, [self.root, CORE, CORE / 'tests'])),
            'UNIFIED_MEMORY_CONFIG': str(self.config), 'UNIFIED_MEMORY_VAULT': str(self.vault),
            'UNIFIED_MEMORY_INDEX_DB': str(self.root / 'index.db'), 'UNIFIED_MEMORY_CATCHUP_MODE': 'write',
            'UNIFIED_MEMORY_STATE_DIR': str(self.root / 'state'), 'UNIFIED_MEMORY_HOOK_STATE': str(self.root / 'hooks'),
            'UNIFIED_MEMORY_JOURNAL_DIR': str(self.root / 'journal'), 'B22_ROOT': str(self.root),
            'B22_CLOCK': {3: BEFORE, 4: (END - dt.timedelta(days=9)).isoformat()}.get(scenario, START),
            'B22_PROVIDER': 'local' if scenario in (2, 3) else 'off',
        }

    def child(self, *args, stdin=None, expected=0, **overrides):
        base = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'TEMP', 'TMP') if key in os.environ}
        result = subprocess.run([sys.executable, '-B', *args], cwd=CORE, env={**base, **self.env, **overrides},
                                input=stdin, capture_output=True, encoding='utf-8', timeout=25)
        if result.returncode != expected:
            import re
            frames = re.findall(r'File "[^"\n]*/(\w+\.py)", line (\d+)', result.stderr)
            failures = re.findall(r'^(\w+Error):', result.stderr, re.MULTILINE)
            raise AssertionError(f'{args[1]} exited {result.returncode}, expected {expected}: {frames[-4:]}, {failures}')
        return result.stdout

    def memory(self, *args, **options):
        return self.child('-m', 'unified_memory.memory', *args, **options)

    def wake(self, clock=None, *, interrupt=False, fail_index=False):
        if clock:
            self.env['B22_CLOCK'] = clock
        fault = 'after-create' if interrupt else 'fail-index' if fail_index else ''
        output = self.child('-m', 'unified_memory.catchup', '--json', expected=47 if interrupt else int(fail_index),
                            B22_INTERRUPT=fault)
        return None if interrupt else json.loads(output)

    def rows(self, query, *args):
        mode = 'mode=ro' if Path(str(self.database) + '-wal').exists() else 'immutable=1'
        conn = sqlite3.connect(self.database.as_uri() + '?' + mode, uri=True)
        try:
            return conn.execute(query, args).fetchall()
        finally:
            conn.close()

    def calls(self, kind):
        path = self.root / 'provider.log'
        return path.read_text(encoding='utf-8').splitlines().count(kind) if path.exists() else 0

    def evidence_file(self, name, *lines):
        self.evidence.mkdir(parents=True, exist_ok=True)
        (self.evidence / name).write_text(''.join(f'- {line}\n' for line in lines), encoding='utf-8')

    def event(self):
        payload = {'source': 'clear', 'session_id': 'local-turn', 'transcript_path': str(self.root / 'session.jsonl')}
        self.child(str(CORE.parent / 'integrations/hooks/memory_hook.py'), 'session-end', stdin=json.dumps(payload))

    def prepare(self, scenario):
        if any(self.root.iterdir()):
            raise ValueError('scenario requires a fresh temporary directory')
        (self.root / '.unattended-fixture').touch(exist_ok=False)
        self.config.write_text('digest.enabled: false\n', encoding='utf-8')
        (self.root / 'sitecustomize.py').write_text(
            'from test_unattended_scenarios import install_simulation\ninstall_simulation()\n', encoding='utf-8')
        self.memory('init', '--vault', str(self.vault), '--no-config')
        for path in self.context.glob('*.md'):
            path.write_text('# Local fixture\n', encoding='utf-8')
        if scenario == 1:
            self.note.write_text(f'- {OLD}（写入 {EARLIER}｜来源：Agent提交区/prior.md） ^c-0123456789abcdef\n', encoding='utf-8')
            self.memory('submit', NEW, '--agent', 'alpha')
            self.evidence_file('revision.md', '来源：原始记录', f'原件：{OLD}', f'更正：{OLD} → {NEW}')
            self.evidence_file('copy.md', '来源：原始记录', f'实测：{NEW}')
        elif scenario == 2:
            transcript = {'type': 'user', 'message': {'content': RULE}}
            (self.root / 'session.jsonl').write_text(json.dumps(transcript) + '\n', encoding='utf-8')
            self.event()
            self.event()
            marker = json.loads((self.hooks / 'queue.jsonl').read_text(encoding='utf-8'))['capture_id']
            archive = self.context / '会话归档' / f'{END.date()}.md'
            archive.parent.mkdir(exist_ok=True)
            archive.write_text(f'# Local meeting\n- {RULE}\n', encoding='utf-8')
            from unified_memory.infra.hookstate import transcript_version
            manifest = {'vaultId': self.hook_id, 'complete': True, 'from': (END - dt.timedelta(hours=3)).isoformat(), 'to': START,
                        'archives': [{'path': archive.relative_to(self.context).as_posix(),
                                      'version': transcript_version(archive), 'captureId': marker}]}
            self.config.write_text('digest.enabled: true\narchive.manifest: ' + json.dumps(manifest) + '\n', encoding='utf-8')
        elif scenario == 3:
            self.note.write_text(f'- {EXPIRES}（写入 {LATER}｜来源：seed｜有效至 {END.date()}） ^c-0123456789abcdef\n'
                                 f'- {CONTROL}（写入 {LATER}｜来源：seed） ^c-1123456789abcdef\n', encoding='utf-8')
        elif scenario == 4:
            self.memory('submit', f'【待证】{WEAK}\n【待证】{OTHER}\n{RULE}', '--agent', 'alpha')
        elif scenario == 5:
            (self.vault / 'outside.md').write_text(f'- {FOREIGN}\n', encoding='utf-8')
        elif scenario == 6:
            self.note.write_text(f'- {OLD}（写入 {EARLIER}｜来源：Agent提交区/prior.md） ^c-0123456789abcdef\n'
                                 f'- {HELD}（写入 {LATER}｜来源：seed） ^c-2123456789abcdef\n'
                                 f'- {CONTROL}（写入 {LATER}｜来源：seed） ^c-1123456789abcdef\n', encoding='utf-8')
        elif scenario in (7, 8):
            (self.context / '情境信息' / '事实冲突待裁决.md').write_text('# Local queue\n', encoding='utf-8')
            if scenario == 7:
                self.note.write_bytes(RESTORABLE)
        else:
            raise ValueError('unsupported scenario')

    def missed_note(self):
        self.note.write_text(f'- {CONTROL}（写入 {LATER}｜来源：seed） ^c-1123456789abcdef\n', encoding='utf-8')

    def peer(self):
        folder = self.root / 'peer'
        folder.mkdir()
        peer = Sandbox(folder, 8)
        peer.env['B22_CLOCK'] = self.env['B22_CLOCK']
        peer.prepare(8)
        peer.memory('submit', FOREIGN, '--agent', 'peer')
        peer.wake()
        return peer

    def contaminate(self):
        peer = self.peer()
        proposal = json.loads(peer.memory('search', '--hybrid', '--recall', 'prepare', '--', 'cedar'))
        foreign, = proposal['items']
        self.memory('submit', NEW, '--agent', 'alpha')
        self.memory('submit', f'【待证】{HELD}', '--agent', 'beta')
        return foreign

    def restore(self, *, confirm=False, conflict=False):
        backup, = self.context.glob('情境信息/_repair_backup_forget-*')
        operation = backup.name.removeprefix('_repair_backup_')
        args = ['recover', '--operation', operation, '--json']
        if confirm:
            args.append('--confirm')
        return json.loads(self.memory(*args, expected=int(conflict)))['data']

    def contention(self):
        with ThreadPoolExecutor(max_workers=3) as workers:
            writers = [workers.submit(self.memory, 'submit', fact, '--agent', agent, B22_WRITER=agent)
                       for agent, fact in [('alpha', RULE), ('beta', CHECK), ('gamma', RULE)]]
            for writer in writers:
                writer.result()
            owner = workers.submit(self.child, '-m', 'unified_memory.catchup', '--json', expected=48,
                                   B22_INTERRUPT='claim')
            try:
                wait_for(self.root / 'moved')
                loser = json.loads(self.child('-m', 'unified_memory.catchup', '--json', expected=1,
                                              B22_INTERRUPT='short-wait'))
                peer = self.peer()
                receipt = {'loser': loser['jobs']['doctor'], 'independent': peer.canonical(),
                           'peerWrites': len(peer.actions('submit')), 'peerScope': peer.scope}
            finally:
                (self.root / 'release').touch()
            owner.result()
        return receipt

    def in_flight(self):
        state = self.context / '情境信息' / '.govern-state'
        return {'intents': [json.loads(path.read_text(encoding='utf-8'))['status'] for path in state.glob('records/*.json')],
                'claims': [path.name for path in state.glob('claims/*/*.md')],
                'queued': [path.name for path in self.inbox.glob('*.md') if path.name != 'README.md'],
                'archived': [path.name for path in (self.inbox / '已处理').glob('*.md')]}

    def replay(self):
        self.event()
        self.memory('submit', RULE, '--agent', 'beta')

    def deliver(self):
        marker = json.loads((self.hooks / 'queue.jsonl').read_text(encoding='utf-8'))['capture_id']
        return json.loads(self.child('-c', 'import json,sys; from pathlib import Path; '
                                     'from unified_memory.app.lifecycle.adapters import run_post_commit; '
                                     'print(json.dumps(run_post_commit(Path(sys.argv[1]), ["local-host"], '
                                     '{"event":sys.argv[2]})[0]))', str(self.vault), marker))

    def recall(self, query, request, *, cross_boundary=False, during=None, confirm=False, adopted=None):
        trace = {'scopeId': self.scope, 'agentId': 'a' * 64, 'requestId': hashlib.sha256(request.encode()).hexdigest(),
                 'startedAt': self.env['B22_CLOCK']}
        options = {'UNIFIED_MEMORY_RECALL_MODE': 'write', 'UNIFIED_MEMORY_RECALL_TRACE': json.dumps(trace)}
        proposal = self.memory('search', '--hybrid', '--recall', 'prepare', '--', query, **options)
        if cross_boundary:
            if len(json.loads(proposal)['items']) != 2:
                raise AssertionError('both records must be eligible at preparation')
            self.env['B22_CLOCK'] = BOUNDARY
        if during:
            candidates = json.loads(proposal)
            during(candidates['items'])
            proposal = json.dumps(candidates)
        received = self.memory('search', '--hybrid', '--recall', 'recheck', '--', proposal, **options)
        if confirm and received.strip():
            if adopted is not None:
                options['UNIFIED_MEMORY_RECALL_FEEDBACK'] = json.dumps({'adopted': adopted, 'injectedSources': ['canonical']})
            self.memory('search', '--hybrid', '--recall', 'receipt', '--', 'confirmed', **options)
        return received

    def canonical(self):
        return ''.join(path.read_text(encoding='utf-8') for path in sorted(self.context.glob('*.md')))

    def actions(self, action):
        return self.rows('SELECT operation_id,event_id,outcome FROM audit WHERE scope_id=? AND action=? ORDER BY id',
                         self.scope, action)

    def state(self):
        return {path.relative_to(self.root): (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).digest())
                for path in self.root.rglob('*') if path.is_file() and not path.name.endswith('-shm')}


class UnattendedScenarios(unittest.TestCase):
    def begin(self, scenario):
        root = self.enterContext(tempfile.TemporaryDirectory(prefix='unattended-'))
        sandbox = Sandbox(Path(root), scenario)
        sandbox.prepare(scenario)
        return sandbox

    def compare(self, sandbox, isolated, *, adopted=None):
        events = sandbox.rows("SELECT scope_id, operation_id, event_id FROM audit WHERE action LIKE 'recall:%'")
        self.assertTrue(events)
        self.assertTrue(all(scope == sandbox.scope and operation and event for scope, operation, event in events))
        self.assertEqual(len(events), len({row[2] for row in events}))

        before = sandbox.state()
        data = json.loads(sandbox.memory('status', '--snapshot', '--json'))['data']
        self.assertEqual(sandbox.state(), before)
        self.assertEqual(data['inventory']['scopeId'], sandbox.scope)
        self.assertEqual(data['inventory']['isolated'], isolated)
        self.assertEqual(data['memories']['count'], sandbox.rows('SELECT COUNT(*) FROM memories')[0][0])
        window = data['index']['recallWindow']
        self.assertEqual(window['scopeId'], sandbox.scope)
        self.assertEqual(window['adopted'], adopted)
        self.assertIsNone(window['feedbackCoverage'])
        return data

    def test_1_correction_requires_independent_evidence_and_preserves_history(self):
        sandbox = self.begin(1)
        original = sandbox.note.read_bytes()
        self.assertIn(OLD.encode(), original)
        self.assertNotIn(NEW.encode(), original)
        first = sandbox.wake()['jobs']['adjudicate']
        self.assertEqual(first['暂缓'], 1)
        self.assertEqual(sandbox.note.read_bytes(), original)
        self.assertNotRegex(sandbox.recall('同步端口', 'pending'), '8443|9443')
        self.assertFalse(sandbox.actions('decide:用新'))
        sandbox.evidence_file('probe.md', f'实测：{NEW}')
        settled = sandbox.wake((END - dt.timedelta(hours=1)).isoformat())['jobs']['adjudicate']
        self.assertEqual(settled['用新'], 1)
        current, _, history = sandbox.note.read_text(encoding='utf-8').partition('## 已取代')
        self.assertEqual(current.count(NEW), 1)
        self.assertNotIn(OLD, current)
        self.assertIn(OLD, history)
        self.assertEqual(sandbox.rows('SELECT valid_to FROM claims WHERE text=?', OLD), [(LATER,)])
        self.assertEqual(sandbox.rows('SELECT valid_from FROM claims WHERE text=?', NEW), [(LATER,)])
        decision, = sandbox.actions('decide:用新')
        self.assertEqual(decision[0], sandbox.actions('decide:暂缓')[0][0])
        self.assertEqual(sandbox.wake(END.isoformat())['jobs']['adjudicate']['checked'], 0)
        self.assertEqual(sandbox.actions('decide:用新'), [decision])
        recalled = sandbox.recall('同步端口', 'settled')
        self.assertIn('9443', recalled)
        self.assertNotIn('8443', recalled)
        sandbox.env['B22_CLOCK'] = (END + dt.timedelta(seconds=1)).isoformat()
        self.compare(sandbox, 0)

    def test_2_replay_resumes_receipt_without_resending_an_unknown_delivery(self):
        sandbox = self.begin(2)
        self.assertNotIn(RULE, sandbox.canonical())
        sandbox.wake(interrupt=True)
        candidate, = sandbox.inbox.glob('digest-archive-*.md')
        before = candidate.read_bytes()
        self.assertIn(RULE.encode(), before)
        self.assertFalse(sandbox.actions('digest'))
        self.assertFalse(sandbox.actions('promote'))
        recovered = sandbox.wake((END - dt.timedelta(hours=1)).isoformat())
        self.assertEqual(recovered['archive']['chunks'], 0)
        self.assertEqual(recovered['jobs']['promote']['promoted'], 1)
        self.assertEqual((sandbox.inbox / '已处理' / candidate.name).read_bytes(), before)
        self.assertEqual(sandbox.deliver()['queued'], 'quarantined')
        sandbox.replay()
        replayed = sandbox.wake(END.isoformat())
        self.assertTrue(replayed['coverage']['complete'])
        self.assertEqual((replayed['coverage']['closed'], replayed['coverage']['expected']), (1, 1))
        self.assertEqual(sandbox.deliver()['queued'], 'quarantined')
        self.assertEqual((sandbox.calls('delivery'), sandbox.calls('extract')), (1, 1))
        self.assertEqual(sandbox.canonical().count(RULE), 1)
        self.assertEqual(len(sandbox.actions('promote')), 1)
        self.assertEqual(len(sandbox.actions('digest')) + len(sandbox.actions('submit')), 1)
        self.assertEqual(len(sandbox.actions('submit-duplicate')), 1)
        self.assertEqual(sandbox.rows("SELECT target FROM audit WHERE action IN ('digest','submit-duplicate')"),
                         [(candidate.name,), (candidate.name,)])
        self.assertEqual((sandbox.hooks / 'queue.done').read_text().splitlines(),
                         [json.loads((sandbox.hooks / 'queue.jsonl').read_text())['capture_id']])
        self.assertIn('typecheck', sandbox.recall('typecheck', 'replayed'))
        sandbox.env['B22_CLOCK'] = (END + dt.timedelta(seconds=1)).isoformat()
        self.compare(sandbox, 0)

    def test_3_expiry_during_delivery_and_cached_vector_and_degraded_recall(self):
        sandbox = self.begin(3)
        original = sandbox.note.read_bytes(), sandbox.note.stat().st_mtime_ns
        self.assertEqual(sandbox.wake()['jobs']['vectors']['eligible'], 2)
        initial = sandbox.recall('nimbus vector probe', 'vector-only')
        self.assertIn(EXPIRES, initial)
        self.assertIn(CONTROL, initial)
        calls = sandbox.calls('query')
        self.assertGreater(calls, 0)
        crossed = sandbox.recall('nimbus vector probe', 'boundary', cross_boundary=True)
        self.assertNotIn(EXPIRES, crossed)
        self.assertIn(CONTROL, crossed)
        self.assertEqual(sandbox.wake()['jobs']['vectors']['eligible'], 1)
        cached = sandbox.recall('nimbus vector probe', 'cached')
        self.assertEqual(sandbox.calls('query'), calls)
        self.assertIn(CONTROL, cached)
        self.assertNotIn(EXPIRES, cached)
        self.assertEqual(sandbox.wake(END.isoformat())['jobs']['vectors']['eligible'], 1)
        sandbox.env['B22_PROVIDER'] = 'off'
        fallback = sandbox.recall('cedar', 'degraded')
        self.assertIn(CONTROL, fallback)
        self.assertNotIn(EXPIRES, fallback)
        self.assertEqual(len(sandbox.actions('recall:degraded')), 1)
        self.assertEqual(sandbox.rows('SELECT line FROM memories WHERE status=?', 'active'), [(CONTROL,)])
        self.assertEqual(sandbox.rows('SELECT line FROM memories WHERE line=?', EXPIRES), [(EXPIRES,)])
        self.assertEqual((sandbox.note.read_bytes(), sandbox.note.stat().st_mtime_ns), original)
        sandbox.env['B22_CLOCK'] = (END + dt.timedelta(seconds=1)).isoformat()
        self.assertTrue(self.compare(sandbox, 0)['index']['recallWindow']['degraded'])

    def test_4_weak_facts_remain_isolated_across_deadlines_and_recheck(self):
        sandbox = self.begin(4)
        source, = sandbox.inbox.glob('alpha-*.md')
        before = source.read_bytes()
        first = sandbox.wake()['jobs']
        self.assertEqual(first['promote']['quarantined'], 2)
        self.assertEqual(first['adjudicate']['tasks'], [])
        self.assertEqual([item['status'] for item in first['adjudicate']['fact_reviews']], ['held', 'held'])
        for days in (7, 1):
            jobs = sandbox.wake((END - dt.timedelta(days=days)).isoformat())['jobs']
            self.assertEqual(jobs['adjudicate']['fact_reviews'], [])
            self.assertNotRegex(sandbox.canonical(), '8011|8022')
        sandbox.evidence_file('same-origin.md', f'原件：{WEAK}', f'实测：{WEAK}')
        reviewed = sandbox.wake((END - dt.timedelta(hours=1)).isoformat())['jobs']['adjudicate']
        self.assertEqual([item['status'] for item in reviewed['fact_reviews']], ['held'])
        self.assertEqual(sandbox.wake(END.isoformat())['jobs']['adjudicate']['checked'], 0)
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(sandbox.canonical().count(RULE), 1)
        self.assertNotRegex(sandbox.canonical(), '8011|8022')
        self.assertNotRegex(sandbox.recall('上传端口 下载端口', 'held'), '8011|8022')
        self.assertIn('typecheck', sandbox.recall('typecheck', 'sibling'))
        self.assertEqual(len(sandbox.actions('promote')), 1)
        self.assertEqual(len(sandbox.actions('fact:review')), 3)
        self.assertEqual({row[0] for row in sandbox.actions('fact:hold')},
                         {row[0] for row in sandbox.actions('fact:review')})
        sandbox.env['B22_CLOCK'] = (END + dt.timedelta(seconds=1)).isoformat()
        from unified_memory.domain.policy import CONFLICT_FILE
        self.assertFalse((sandbox.context / '情境信息' / CONFLICT_FILE).exists())
        self.assertFalse(sandbox.actions('decide:暂缓'))
        held = sandbox.context / '情境信息' / '.govern-state' / 'pending-facts'
        receipts = [json.loads(path.read_text(encoding='utf-8')) for path in held.glob('*.json')]
        self.assertEqual(len({row['key'] for row in receipts if row['status'] == 'held'}), 2)
        self.assertTrue(all(list(row['sources']) == [source.name] for row in receipts))
        self.assertIsNone(self.compare(sandbox, 2)['inventory']['disputed'])


    def test_5_missed_note_requires_same_version_retry_and_verified_receipt(self):
        def gap_and_restriction(records, verdict):
            restricted, = [row for row in records if row['code'] == 'unindexed-notes']
            self.assertEqual((restricted['action'], restricted[verdict]), ('review-scope', 'restricted'))
            gap, = [row for row in records if row['code'] == 'index-stale']
            return gap

        sandbox = self.begin(5)
        sandbox.wake()
        sandbox.missed_note()
        original = sandbox.note.read_bytes()
        self.assertEqual(sandbox.rows('SELECT line FROM memories'), [])
        failed = sandbox.wake((END - dt.timedelta(hours=1)).isoformat(), fail_index=True)
        gap = gap_and_restriction(failed['jobs']['doctor']['cases'], 'status')
        self.assertEqual((gap['code'], gap['status'], gap['before'], gap['after']), ('index-stale', 'failed', 1, 1))
        operation, _, outcome = sandbox.actions('repair')[-1]
        self.assertEqual(outcome, 'failed')
        self.assertNotIn(operation, [row[0] for row in sandbox.actions('recover')])
        self.assertEqual(sandbox.rows('SELECT line FROM memories'), [])
        projection, = sandbox.root.glob('doctor-*.json')
        incident = gap_and_restriction(json.loads(projection.read_text(encoding='utf-8'))['data']['incidents'], 'verdict')
        self.assertEqual((incident['incidentId'], incident['verdict']), (gap['incidentId'], 'failed'))

        restarted = sandbox.wake(END.isoformat())
        repaired = gap_and_restriction(restarted['jobs']['doctor']['cases'], 'status')
        self.assertEqual((repaired['status'], repaired['after'], repaired['added']), ('verified', 0, []))
        for field in ('incidentId', 'attemptId', 'version'):
            self.assertTrue(gap[field])
            self.assertEqual(repaired['receipt'][field], gap[field])
        self.assertEqual(repaired['recheckedAttempt'], gap['attemptId'])
        self.assertEqual(repaired['receipt']['action'], 'refresh-index')
        self.assertEqual([row[2] for row in sandbox.actions('recover') if row[0] == operation], ['recovered', 'verified'])
        self.assertEqual(sandbox.rows('SELECT doc,line FROM memories'), [(str(sandbox.note), CONTROL)])
        received = sandbox.recall('cedar', 'refreshed')
        self.assertIn(CONTROL, received)
        self.assertNotIn(FOREIGN, received)
        self.assertEqual(sandbox.note.read_bytes(), original)
        sandbox.env['B22_CLOCK'] = (END + dt.timedelta(seconds=1)).isoformat()
        data = self.compare(sandbox, 0)
        self.assertEqual((data['index']['staleFiles'], data['index']['missingFiles']), (0, 0))
        patrol = json.loads(projection.read_text(encoding='utf-8'))['data']
        self.assertEqual(patrol['runId'], restarted['check']['runId'])
        incident = gap_and_restriction(patrol['incidents'], 'verdict')
        self.assertEqual((incident['incidentId'], incident['verdict']), (gap['incidentId'], 'verified'))
        self.assertTrue(incident['receiptId'])
        self.assertEqual(incident['receiptId'], incident['recheckId'])
        self.assertFalse((sandbox.root / 'outside-read').exists())

    def test_6_dispute_isolation_and_foreign_candidate_during_fallback_delivery(self):
        sandbox = self.begin(6)
        sandbox.wake()
        original = sandbox.note.read_bytes()

        def during(items):
            self.assertEqual(len(items), 3)
            foreign = sandbox.contaminate()
            self.assertNotIn(foreign, items)
            items.append(foreign)
            changes = sandbox.wake()['jobs']['promote']
            self.assertEqual((changes['conflicts'], changes['quarantined']), (1, 1))

        query = '同步端口 cedar'
        received = sandbox.recall(query, 'during', during=during, confirm=True)
        self.assertIn(CONTROL, received)
        self.assertNotRegex(received, '8443|9443|quiet blossom|foreign orchard')
        self.assertEqual(len(sandbox.actions('fact:hold')), 1)
        self.assertEqual(len(sandbox.actions('decide:暂缓')), 1)
        sandbox.env['B22_CLOCK'] = (END - dt.timedelta(hours=1)).isoformat()
        window = self.compare(sandbox, 3)['index']['recallWindow']
        self.assertEqual((window['initiated'], window['injected'], window['feedbackRequests']), (1, 1, None))
        sandbox.wake(END.isoformat())
        replay = sandbox.recall(query, 'after', confirm=True, adopted=True)
        self.assertIn(CONTROL, replay)
        self.assertNotRegex(replay, '8443|9443|quiet blossom|foreign orchard')
        self.assertEqual(sandbox.note.read_bytes(), original)
        requests = [row[0] for row in sandbox.actions('recall:initiated')]
        self.assertEqual(len(set(requests)), 2)
        for stage in ('degraded', 'admitted', 'confirmed'):
            self.assertEqual([row[0] for row in sandbox.actions('recall:' + stage)], requests)
        for stage in ('adopted', 'source:canonical'):
            self.assertEqual([row[0] for row in sandbox.actions('recall:' + stage)], requests[1:])
        sandbox.env['B22_CLOCK'] = (END + dt.timedelta(seconds=1)).isoformat()
        window = self.compare(sandbox, 3, adopted=1)['index']['recallWindow']
        self.assertEqual((window['initiated'], window['injected'], window['feedbackRequests']), (2, 2, 1))
        self.assertTrue(window['degraded'])

    def test_7_explicit_recovery_preserves_snapshots_and_refuses_concurrent_edit(self):
        sandbox = self.begin(7)
        self.assertEqual(sandbox.note.read_bytes(), RESTORABLE)
        sandbox.wake()
        archive = sandbox.context / '记忆遗忘区' / sandbox.note.name
        self.assertIn(VIOLET, archive.read_text(encoding='utf-8'))
        self.assertNotIn(VIOLET.encode(), sandbox.note.read_bytes())
        self.assertNotIn(VIOLET, sandbox.recall('violet', 'dormant'))
        self.assertEqual(sandbox.rows('SELECT line FROM memories'), [])
        sandbox.env['B22_CLOCK'] = (END - dt.timedelta(hours=1)).isoformat()
        self.assertEqual(self.compare(sandbox, 0)['inventory']['dormant'], 1)
        before = sandbox.state()
        preview = sandbox.restore()
        self.assertEqual(preview['status'], 'preview')
        self.assertEqual(sandbox.state(), before)
        backup = sandbox.context / '情境信息' / ('_repair_backup_' + preview['operation'])
        self.assertEqual((backup / sandbox.note.name).read_bytes(), RESTORABLE)
        demoted = sandbox.note.read_bytes()
        sandbox.note.write_bytes(demoted + b'concurrent edit\n')
        edited = sandbox.state()
        self.assertEqual(sandbox.restore(confirm=True, conflict=True)['status'], 'conflict')
        self.assertEqual(sandbox.state(), edited)
        sandbox.note.write_bytes(demoted)
        restored = sandbox.restore(confirm=True)
        self.assertEqual((restored['operation'], restored['status']), (preview['operation'], 'restored'))
        snapshots = {path: stamp for path, stamp in sandbox.state().items() if '_repair_backup_' in str(path)}
        self.assertEqual(len([path for path in snapshots if path.name == 'manifest.json']), 2)
        self.assertTrue(all(snapshots[path] == stamp for path, stamp in before.items() if '_repair_backup_' in str(path)))
        sandbox.wake(END.isoformat())
        self.assertEqual(sandbox.note.read_bytes(), RESTORABLE)
        self.assertEqual(sandbox.rows('SELECT claim_id,line FROM occurrences'), [('3333333333333333', 2)])
        self.assertEqual(sandbox.rows('SELECT doc,line,status FROM memories'), [(str(sandbox.note), VIOLET, 'active')])
        self.assertIn(VIOLET, sandbox.recall('violet', 'restored'))
        self.assertEqual([row[0] for row in sandbox.actions('recover') if row[2] == 'recovered'],
                         [sandbox.actions('demote')[0][0]])
        sandbox.env['B22_CLOCK'] = (END + dt.timedelta(seconds=1)).isoformat()
        inventory = self.compare(sandbox, 0)['inventory']
        self.assertEqual((inventory['dormant'], inventory['effectiveFacts']), (0, 1))
        self.assertEqual({path: stamp for path, stamp in sandbox.state().items() if '_repair_backup_' in str(path)}, snapshots)

    def test_8_concurrent_submits_resume_interrupted_claim_without_cross_vault_writes(self):
        sandbox = self.begin(8)
        self.assertEqual(sandbox.in_flight()['queued'], [])
        race = sandbox.contention()
        self.assertEqual(race['loser'], {'status': 'failed', 'detail': 'TimeoutError'})
        self.assertNotEqual(race['peerScope'], sandbox.scope)
        self.assertEqual(race['peerWrites'], 1)
        self.assertIn(FOREIGN, race['independent'])
        self.assertNotRegex(race['independent'], 'typecheck|pytest')
        pending = sandbox.in_flight()
        self.assertEqual(pending['intents'], ['preparing'])
        self.assertEqual((len(pending['claims']), len(pending['queued']), pending['archived']), (1, 1, []))
        self.assertNotRegex(sandbox.canonical(), 'typecheck|pytest|foreign orchard')
        self.assertEqual(sandbox.actions('promote'), [])
        submitted = sandbox.actions('submit')
        self.assertEqual(len(submitted), 2)
        duplicate, = sandbox.actions('submit-duplicate')
        self.assertIn(duplicate[0], [row[0] for row in submitted])
        sandbox.wake((END - dt.timedelta(hours=1)).isoformat())
        written = sandbox.canonical()
        self.assertEqual((written.count(RULE), written.count(CHECK)), (1, 1))
        self.assertNotIn(FOREIGN, written)
        promoted = sandbox.actions('promote')
        self.assertEqual(len(promoted), 2)
        self.assertTrue(all(row[2] == 'executed' for row in submitted + promoted))
        sandbox.wake(END.isoformat())
        self.assertEqual(sandbox.canonical(), written)
        self.assertEqual(sandbox.actions('promote'), promoted)
        self.assertEqual(sandbox.actions('submit'), submitted)
        settled = sandbox.in_flight()
        self.assertCountEqual(settled.pop('archived'), pending['claims'] + pending['queued'])
        self.assertEqual(settled, {'intents': [], 'claims': [], 'queued': []})
        self.assertCountEqual(sandbox.rows("SELECT line FROM memories WHERE status='active'"), [(RULE,), (CHECK,)])
        self.assertIn(RULE, sandbox.recall('typecheck', 'first'))
        self.assertIn(CHECK, sandbox.recall('pytest', 'second'))
        sandbox.env['B22_CLOCK'] = (END + dt.timedelta(seconds=1)).isoformat()
        self.assertEqual(self.compare(sandbox, 0)['inventory']['effectiveFacts'], 2)


def fixture(action, root, number, clock=''):
    sandbox = Sandbox(Path(root), int(number))
    if action == 'prepare':
        sandbox.prepare(int(number))
        return {'env': sandbox.env, 'boundary': BOUNDARY, 'end': END.isoformat(), 'note': str(sandbox.note),
                'database': str(sandbox.database), 'scope': sandbox.scope}
    if not (sandbox.root / '.unattended-fixture').is_file():
        raise ValueError('not a scenario sandbox')
    if clock:
        sandbox.env['B22_CLOCK'] = clock
    if action == 'proof':
        sandbox.evidence_file('probe.md', f'实测：{NEW}')
    elif action == 'witness':
        sandbox.evidence_file('same-origin.md', f'原件：{WEAK}', f'实测：{WEAK}')
    elif action == 'replay':
        sandbox.replay()
    elif action == 'deliver':
        return sandbox.deliver()
    elif action == 'missed':
        sandbox.missed_note()
    elif action == 'pollute':
        return sandbox.contaminate()
    elif action in ('preview', 'conflict', 'confirm'):
        return sandbox.restore(confirm=action != 'preview', conflict=action == 'conflict')
    elif action == 'race':
        return sandbox.contention()
    elif action == 'sources':
        return sandbox.in_flight()
    else:
        raise ValueError('unknown fixture event')
    return {}


if __name__ == '__main__':
    if sys.argv[1:2] == ['--fixture']:
        print(json.dumps(fixture(*sys.argv[2:])))
    else:
        unittest.main()
