# -*- coding: utf-8 -*-
"""The three canonical writers, and the lock that makes them safe.

`core` has exactly three functions that rewrite 50-Agent-Context notes:
`promoter.promote`, `forgetter.demote` and `maintenance.repair_existing`.
Since batch B they PLAN a ChangeSet and hand it to `infra.vault.apply` — the
one executor that takes the vault's file lock, journals intent/commit and
recovers an uncommitted predecessor. That — not a declaration file naming an
owner — is the whole of the coordination story.

This file replaces `test_owner.py`, which pinned a different design: a
`hermes-owner.lock` declaration naming a single writer, with a claim/release CLI
and a refusal in all three paths. That design was removed (2026-10-19) because
it encoded a deployment the shipped plugin cannot be in: the plugin ships with
dsh and *is* the writer. For everyone else the declaration file was absent (so
it did nothing) or present by accident (so it refused every promotion with a
message about a product the user never installed). The race it claimed to
prevent is prevented by the lock, which these tests check.

Two kinds of check, because each catches what the other misses:

  * structural — each of the three functions reaches the lock. Cheap, covers
    all three, and fails the moment someone routes a writer around the
    executor. It patches the lock where it is TAKEN: `infra.vault.file_lock`.
  * behavioural — a second writer really waits for the first. Only exercised
    through `promote`, but it is the only one that would catch a lock
    that is taken and then ignored.
"""
import argparse
import multiprocessing
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, nullcontext
from pathlib import Path
from unittest import mock

from test_common import destroy_scratch, make_scratch_vault
from unified_memory.infra.lock import file_lock
from unified_memory.infra.vault import canonical_path, read_maybe
from unified_memory import forgetter, promoter
from unified_memory.app.maintain import repair as maintenance
from unified_memory.app.maintain import recovery
from unified_memory import memory as mem_mod
from unified_memory.infra import lock as lock_mod
from unified_memory.infra import vault as vault_mod


def _agent_process(vault, paths, worker, args, sender):
    from contextlib import redirect_stdout
    from io import StringIO
    from unified_memory.infra import journal, taskqueue

    index, log, state = paths
    mem_mod.INDEX_DB = Path(index)
    journal.JOURNAL_BASE = Path(log)
    taskqueue.STATE_BASE = Path(state)
    os.environ.update(UNIFIED_MEMORY_VAULT=str(vault), UNIFIED_MEMORY_INDEX_DB=index,
                      UNIFIED_MEMORY_JOURNAL_DIR=log, UNIFIED_MEMORY_STATE_DIR=state)
    with sender, redirect_stdout(StringIO()):
        sender.send(worker(vault, *args))


class LocalAgents:
    context = multiprocessing.get_context('spawn')

    def start_agent(self, vault, worker, *args):
        paths = tuple(os.environ[name] for name in (
            'UNIFIED_MEMORY_INDEX_DB', 'UNIFIED_MEMORY_JOURNAL_DIR', 'UNIFIED_MEMORY_STATE_DIR'))
        receiver, sender = self.context.Pipe(duplex=False)
        process = self.context.Process(target=_agent_process, args=(vault, paths, worker, args, sender))
        process.start()
        sender.close()
        self.addCleanup(receiver.close)
        self.addCleanup(process.join, 15)
        return process, receiver

    def finish_agent(self, agent, expected=0):
        process, receiver = agent
        process.join(15)
        self.assertEqual(process.exitcode, expected)
        if not expected:
            self.assertTrue(receiver.poll(1))
            return receiver.recv()


def _submit_agent(vault, agent, text, entered, release, contended):
    from unified_memory.app.ingest import commands

    create = commands.atomic_create
    wait = lock_mod._wait_for_retry

    def pause(*args, **kwargs):
        entered.set()
        if not release.wait(10):
            raise TimeoutError('submission gate')
        return create(*args, **kwargs)

    def signal(*args, **kwargs):
        contended.set()
        return wait(*args, **kwargs)

    with mock.patch.object(commands, 'atomic_create', pause), mock.patch.object(lock_mod, '_wait_for_retry', signal):
        commands.cmd_submit(argparse.Namespace(agent=agent, fact=text))
    return True


class MultiAgentSubmissionTest(LocalAgents, unittest.TestCase):
    def test_two_agents_share_one_submission_claim_but_not_a_different_vault(self):
        from unified_memory.infra.store import audit

        for mode in ('duplicate', 'distinct', 'independent'):
            with self.subTest(mode=mode):
                first = make_scratch_vault()
                self.addCleanup(destroy_scratch, first)
                second = make_scratch_vault() if mode == 'independent' else first
                if second != first:
                    self.addCleanup(destroy_scratch, second)
                entered, release, other, ready, waiting = (self.context.Event() for _ in range(5))
                ready.set()
                original = 'first local observation'
                newer = original if mode == 'duplicate' else 'second local observation'
                owner = self.start_agent(first, _submit_agent, 'alpha', original, entered, release, waiting)
                try:
                    self.assertTrue(entered.wait(10))
                    contender = self.start_agent(second, _submit_agent, 'beta', newer, other, ready, waiting)
                    if second == first:
                        self.assertTrue(waiting.wait(10))
                        self.assertFalse(other.is_set())
                    else:
                        self.assertTrue(other.wait(10))
                        self.assertFalse(waiting.is_set())
                finally:
                    release.set()
                self.assertTrue(self.finish_agent(owner))
                self.assertTrue(self.finish_agent(contender))
                for vault in {first, second}:
                    expected = {original, newer} if first == second else {original if vault == first else newer}
                    files = [path for path in vault_mod.submission_dir(vault).glob('*.md')
                             if path.name.startswith(('alpha-', 'beta-'))]
                    self.assertCountEqual([path.read_text(encoding='utf-8') for path in files],
                                          [f'- {text}\n' for text in expected])
                    rows = [row for row in audit.audit_rows(vault) if row['action'].startswith('submit')]
                    actions = ['submit'] * len(expected) + (['submit-duplicate'] if mode == 'duplicate' else [])
                    self.assertCountEqual([row['action'] for row in rows], actions)
                    self.assertEqual({row['target'] for row in rows}, {path.name for path in files})
                    self.assertTrue(audit.audit_verify(vault)[0])


def _recording_lock(recorded, label):
    """A stand-in for `file_lock` that records that it was entered."""

    class _Probe:
        def __enter__(self):
            recorded.append(label)
            return None

        def __exit__(self, *exc_info):
            return False

    def factory(vault=None, **kwargs):  # accepts the same positional vault
        return _Probe()

    return factory


class EveryCanonicalWriterTakesTheLockTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def test_promote_takes_the_lock(self):
        recorded = []
        # Batch B: the lock lives in the ONE executor (infra.vault.apply), so
        # the patch moved from the writer modules to where the lock is taken.
        with mock.patch.object(vault_mod, "file_lock", _recording_lock(recorded, "lock")):
            promoter.promote(self.vault, [{"分类": "prefs", "内容": "锁内写入的事实", "来源": "test"}])
        self.assertEqual(recorded, ["lock"])

    def test_demote_takes_the_lock(self):
        recorded = []
        with mock.patch.object(vault_mod, "file_lock", _recording_lock(recorded, "lock")):
            forgetter.demote(self.vault, dry_run=False)
        self.assertEqual(recorded, ["lock"])

    def test_repair_existing_takes_the_lock(self):
        recorded = []
        with mock.patch.object(vault_mod, "file_lock", _recording_lock(recorded, "lock")):
            maintenance.repair_existing(self.vault, dry_run=False)
        self.assertEqual(recorded, ["lock"])

    def test_restore_rechecks_the_entire_group_after_waiting_for_a_writer(self):
        first = canonical_path(self.vault, 'prefs')
        second = canonical_path(self.vault, 'env')
        for path in (first, second):
            path.write_bytes(b'- two copies\n- two copies\n')
        operation = maintenance.repair_existing(self.vault)['operation']
        before = first.read_bytes()
        waiting = threading.Event()
        results = []

        @contextmanager
        def delayed(vault):
            waiting.set()
            with file_lock(vault):
                yield

        def restore():
            results.append(recovery.recover(self.vault, operation, confirm=True)['status'])

        with mock.patch.object(vault_mod, 'file_lock', delayed):
            with file_lock(self.vault):
                thread = threading.Thread(target=restore)
                thread.start()
                self.assertTrue(waiting.wait(5))
                second.write_bytes(b'- later edit\n')
            thread.join(5)
        self.assertEqual(results, ['conflict'])
        self.assertEqual(first.read_bytes(), before)
        self.assertEqual(second.read_bytes(), b'- later edit\n')

    def test_late_edit_after_reverse_snapshot_prevents_group_write(self):
        first = canonical_path(self.vault, 'prefs')
        second = canonical_path(self.vault, 'env')
        for path in (first, second):
            path.write_bytes(b'- repeated\n- repeated\n')
        operation = maintenance.repair_existing(self.vault)['operation']
        before = first.read_bytes()
        prepare = recovery.prepare

        def race(*args):
            receipt = prepare(*args)
            second.write_bytes(b'- newer edit\n')
            return receipt

        with mock.patch.object(recovery, 'prepare', side_effect=race), self.assertRaises(RuntimeError):
            recovery.recover(self.vault, operation, confirm=True)
        self.assertEqual(first.read_bytes(), before)
        self.assertEqual(second.read_bytes(), b'- newer edit\n')


def _reclaim_lock(role, vault, dead_pid, checked, a_contended_or_entered, b_entered, counts, lost_lock):
    owner_alive = lock_mod._owner_alive
    guard_method = "locking" if os.name == "nt" else "flock"
    acquire_guard = getattr(lock_mod._guard_api, guard_method)

    def observe_guard(*args):
        try:
            return acquire_guard(*args)
        except (BlockingIOError, PermissionError):
            if role == "A":
                a_contended_or_entered.set()
            raise

    def pause_after_check(pid):
        alive = owner_alive(pid)
        if role == "B" and pid == dead_pid and not alive:
            checked.wait()
            if not a_contended_or_entered.wait(10):
                raise AssertionError("A neither contended for the guard nor entered")
        return alive

    if role == "A":
        checked.wait()
    with (
        mock.patch.object(lock_mod, "_owner_alive", pause_after_check),
        mock.patch.object(lock_mod._guard_api, guard_method, observe_guard),
    ):
        with file_lock(vault, timeout_s=10, poll_s=0.02):
            with counts.get_lock():
                counts[0] += 1
                counts[1] = max(counts[1], counts[0])
            try:
                lock_path = vault / lock_mod.LOCK_FILE
                original = lock_path.read_bytes()
                if role == "A":
                    a_contended_or_entered.set()
                    if not b_entered.wait(10):
                        raise AssertionError("B did not enter after checking the dead owner")
                else:
                    b_entered.set()
                try:
                    if lock_path.read_bytes() != original:
                        lost_lock.set()
                except FileNotFoundError:
                    lost_lock.set()
            finally:
                with counts.get_lock():
                    counts[0] -= 1


def _hold_guard(vault, ready, release):
    with lock_mod._handoff_lock(vault / lock_mod.LOCK_FILE, time.monotonic() + 5, 5, 0.02):
        ready.set()
        if not release.wait(30):
            raise AssertionError("guard holder was not released")


class StaleLockRecoveryTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.vault = Path(scratch.name)

    def test_corrupt_lock_is_recovered_only_when_stale(self):
        lock_path = self.vault / lock_mod.LOCK_FILE
        for content in (b"", b"pid=invalid\n", b"pid=0\n", b"pid=-1\n", b"pid=99999999999999999999\n"):
            with self.subTest(content=content):
                lock_path.write_bytes(content)
                with self.assertRaises(TimeoutError):
                    with file_lock(self.vault, timeout_s=0):
                        self.fail("fresh lock was reclaimed")
                self.assertEqual(lock_path.read_bytes(), content)
                stale = time.time() - 601
                os.utime(lock_path, (stale, stale))
                with file_lock(self.vault, timeout_s=1):
                    self.assertNotEqual(lock_path.read_bytes(), content)
                self.assertFalse(lock_path.exists())

    def test_old_live_owner_is_not_a_corrupt_lock(self):
        lock_path = self.vault / lock_mod.LOCK_FILE
        original = f"pid={os.getpid()}\n".encode()
        lock_path.write_bytes(original)
        stale = time.time() - 601
        os.utime(lock_path, (stale, stale))
        with self.assertRaises(TimeoutError):
            with file_lock(self.vault, timeout_s=0):
                self.fail("live owner was displaced")
        self.assertEqual(lock_path.read_bytes(), original)

    def test_guard_timeout_and_release_on_process_termination(self):
        context = multiprocessing.get_context("spawn")
        ready, release = context.Event(), context.Event()
        holder = context.Process(target=_hold_guard, args=(self.vault, ready, release))
        holder.start()
        try:
            self.assertTrue(ready.wait(10))
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                with file_lock(self.vault, timeout_s=0.1, poll_s=5):
                    self.fail("entered while guard was held")
            self.assertLess(time.monotonic() - started, 2)
            self.assertFalse((self.vault / lock_mod.LOCK_FILE).exists())
        finally:
            holder.terminate()
            holder.join(timeout=5)
        self.assertFalse(holder.is_alive())
        with file_lock(self.vault, timeout_s=1, poll_s=0.02):
            self.assertTrue((self.vault / lock_mod.LOCK_FILE).exists())
        self.assertEqual([path.name for path in self.vault.iterdir()], [".lock.guard"])

    def test_release_timeout_allows_immediate_reacquisition(self):
        context = multiprocessing.get_context("spawn")
        for fails in (False, True):
            with self.subTest(writer_fails=fails):
                vault = self.vault / str(fails)
                vault.mkdir()
                lock_path = vault / lock_mod.LOCK_FILE
                ready, release = context.Event(), context.Event()
                holder = context.Process(target=_hold_guard, args=(vault, ready, release))
                outcome = self.assertRaisesRegex(RuntimeError, "writer failed") if fails else nullcontext()
                try:
                    with outcome:
                        with file_lock(vault, timeout_s=0.06, poll_s=0.01):
                            holder.start()
                            self.assertTrue(ready.wait(10))
                            if fails:
                                raise RuntimeError("writer failed")
                finally:
                    if holder.pid is not None:
                        release.set()
                        holder.join(timeout=5)
                self.assertEqual(holder.exitcode, 0)
                self.assertFalse(lock_path.exists())
                with file_lock(vault, timeout_s=0):
                    self.assertTrue(lock_path.exists())
                self.assertFalse(lock_path.exists())

    def test_release_timeout_preserves_writer_error(self):
        with mock.patch.object(lock_mod, "_handoff_lock", wraps=lock_mod._handoff_lock) as guard:
            with self.assertRaisesRegex(RuntimeError, "writer failed"):
                with file_lock(self.vault):
                    guard.side_effect = TimeoutError("guard busy")
                    raise RuntimeError("writer failed")
            self.assertEqual(guard.call_count, 2)
        self.assertFalse((self.vault / lock_mod.LOCK_FILE).exists())

    def test_release_timeout_preserves_replacement_owner(self):
        lock_path = self.vault / lock_mod.LOCK_FILE
        with mock.patch.object(lock_mod, "_handoff_lock", wraps=lock_mod._handoff_lock) as guard:
            with file_lock(self.vault):
                lock_path.unlink()
                self.assertTrue(lock_mod._try_acquire(lock_path, "replacement"))
                replacement = lock_path.read_bytes()
                guard.side_effect = TimeoutError("guard busy")
        self.assertEqual(lock_path.read_bytes(), replacement)

    def test_release_retry_rechecks_ownership_after_sharing_violation(self):
        lock_path = self.vault / lock_mod.LOCK_FILE
        self.assertTrue(lock_mod._try_acquire(lock_path, "original"))
        unlink = Path.unlink

        def replace_before_retry(path, **kwargs):
            unlink(path, **kwargs)
            self.assertTrue(lock_mod._try_acquire(path, "replacement"))
            raise PermissionError("sharing violation")

        with mock.patch.object(Path, "unlink", autospec=True, side_effect=replace_before_retry) as remove:
            lock_mod._remove_lock(lock_path, "original", retries=1, delay=0)
        self.assertEqual(remove.call_count, 1)
        self.assertIn("replacement", lock_mod._read_lock_fields(lock_path).values())

    def test_compensation_failure_preserves_writer_error(self):
        failure = RuntimeError("writer failed")
        with mock.patch.object(lock_mod, "_handoff_lock", wraps=lock_mod._handoff_lock) as guard:
            with mock.patch.object(lock_mod, "_remove_lock", side_effect=OSError("cleanup failed")) as remove:
                with self.assertRaises(RuntimeError) as raised:
                    with file_lock(self.vault):
                        guard.side_effect = TimeoutError("guard busy")
                        raise failure
                self.assertIs(raised.exception, failure)
                remove.assert_called_once()

    def test_concurrent_reclaimers_preserve_new_owner(self):
        vault = self.vault
        with subprocess.Popen([sys.executable, "-S", "-c", "pass"]) as child:
            child.wait(timeout=10)
        (vault / lock_mod.LOCK_FILE).write_text(f"pid={child.pid} token=crashed\n", encoding="utf-8")

        context = multiprocessing.get_context("spawn")
        checked = context.Barrier(2, timeout=10)
        a_contended_or_entered, b_entered = context.Event(), context.Event()
        counts = context.Array("i", 2)
        lost_lock = context.Event()
        workers = []
        try:
            for role in ("A", "B"):
                worker = context.Process(target=_reclaim_lock, args=(
                    role, vault, child.pid, checked, a_contended_or_entered, b_entered, counts, lost_lock,
                ))
                worker.start()
                workers.append(worker)
            for worker in workers:
                worker.join(timeout=20)
                self.assertEqual(worker.exitcode, 0)
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=5)

        self.assertEqual(
            {"peak": counts[1], "new_lock_lost": lost_lock.is_set()},
            {"peak": 1, "new_lock_lost": False},
        )


class TheLockActuallyExcludesTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def test_a_second_writer_waits_for_the_first(self):
        """The second writer must reach the lock but not enter while A holds it."""
        order = self._run_writers(bypass_lock=False)
        self.assertEqual(order, ["A-in", "B-attempt", "A-out", "B-enter", "B-done"])

    def test_bypassing_the_lock_enters_before_release(self):
        order = self._run_writers(bypass_lock=True)
        self.assertLess(order.index("B-enter"), order.index("A-out"))

    def _run_writers(self, *, bypass_lock):
        """Normally A waits for attempt before releasing its lock. The probe
        signals attempt just before calling file_lock, not as proof of blocking.
        In the bypass control A waits for entered instead, signaled after the
        context manager successfully enters. Timeouts only guard against hangs.
        """
        order = []
        attempt = threading.Event()
        entered = threading.Event()
        ready_or_error = entered if bypass_lock else attempt
        done = threading.Event()
        errors = []

        @contextmanager
        def probing_lock(vault, **kwargs):
            order.append("B-attempt")
            attempt.set()
            lock = nullcontext() if bypass_lock else file_lock(vault, **kwargs)
            with lock:
                order.append("B-enter")
                entered.set()
                yield

        def writer():
            try:
                promoter.promote(self.vault, [{"分类": "prefs", "内容": "并发写入的事实", "来源": "test"}])
                order.append("B-done")
                done.set()
            except BaseException as exc:
                errors.append(exc)
                ready_or_error.set()

        thread = threading.Thread(target=writer, daemon=True)
        with mock.patch.object(vault_mod, "file_lock", probing_lock):
            try:
                with file_lock(self.vault):
                    order.append("A-in")
                    thread.start()
                    self.assertTrue(ready_or_error.wait(10), "writer did not reach the expected lock event")
                    if not errors:
                        if not bypass_lock:
                            self.assertFalse(entered.is_set(), "writer entered while A held the lock")
                            self.assertFalse(done.is_set(), "writer finished while A held the lock")
                        order.append("A-out")
            finally:
                if thread.ident is not None:
                    thread.join(10)
                    self.assertFalse(thread.is_alive(), "writer did not exit")
                if errors:
                    raise errors[0]

        self.assertIn("并发写入的事实", read_maybe(canonical_path(self.vault, "prefs")))
        return order


class NoDeclaredOwnerTest(unittest.TestCase):
    """The removed design must not creep back by reflex."""

    def test_the_cli_has_no_owner_verb(self):
        # `memory owner --claim hermes` is in somebody's cron or notes; if the
        # verb ever comes back it has to be a deliberate decision with a
        # migration, not an accidental one.
        parser = mem_mod.build_parser()
        verbs = set()
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                verbs.update(action.choices)
        self.assertNotIn("owner", verbs)
        self.assertIn("search", verbs)  # the parser was actually inspected


if __name__ == "__main__":
    unittest.main()
