# -*- coding: utf-8 -*-
"""submit is idempotent: identical fact text never creates a second file.

The promoter's exact-text dedup (the `prior` set in promote.py) runs only at
review time, so every retry of the same fact minted another `dsh-*.md` and a
second `submit` audit row, and the caller heard nothing until review day.
The submission entry is where the caller is listening, so that is where the
idempotency lives: same exact normalized text, in the inbox or already in
已处理/, answers with the existing file instead of a new one.
"""
import contextlib
import errno
import io
import multiprocessing
import os
import tempfile
import unittest
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory.app.ingest import commands as ingest
from unified_memory.infra import lock as lock_mod
from unified_memory.infra.store import audit_rows, audit_verify
from unified_memory.domain.policy import NON_SUBMISSION_FILES
from unified_memory.infra.vault import atomic_create, canonical_dir


class AtomicCreateTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.inbox = Path(scratch.name)
        self.target = self.inbox / "dsh-20260815-000000-01.md"
        self.body = "- first fact\n- second fact\n"

    def _check_publication_without_links(self, *, observe=None, fail_write=False):
        real_open = Path.open
        failure_injected = False

        def unsupported_link(source, destination):
            if observe:
                observe()
            raise OSError(errno.ENOTSUP, "hard links unsupported")

        def split_open(path, *args, **kwargs):
            mode = args[0] if args else kwargs.get("mode", "r")
            stream = real_open(path, *args, **kwargs)
            if not any(flag in mode for flag in ("w", "x", "a", "+")):
                return stream
            write = stream.write

            def write_in_parts(text):
                nonlocal failure_injected
                count = write(text[:len(text) // 2])
                stream.flush()
                if observe:
                    observe()
                if fail_write:
                    failure_injected = True
                    raise OSError(errno.ENOSPC, "disk full after prefix")
                return count + write(text[count:])

            stream.write = write_in_parts
            return stream

        with patch("unified_memory.infra.vault.os.link", unsupported_link), patch(
            "unified_memory.infra.vault.Path.open", split_open
        ):
            try:
                created = atomic_create(self.target, self.body)
            except OSError as error:
                if failure_injected:
                    self.assertEqual(error.errno, errno.ENOSPC)
                else:
                    self.assertIn(error.errno, (errno.ENOTSUP, errno.ENOSYS))
                self.assertEqual(list(self.inbox.iterdir()), [])
            else:
                self.assertFalse(failure_injected)
                self.assertIs(created, True)
                self.assertEqual(self.target.read_bytes(), self.body.encode())
                self.assertEqual(list(self.inbox.iterdir()), [self.target])
        return failure_injected

    def test_no_links_reader_never_sees_partial_submission(self):
        snapshots = []

        def observe():
            try:
                visible = reader.submit(self.target.read_bytes).result(timeout=5)
            except FileNotFoundError:
                visible = None
            snapshots.append(visible)

        with ThreadPoolExecutor(max_workers=1) as reader:
            self._check_publication_without_links(observe=observe)
        self.assertTrue(snapshots)
        for snapshot in snapshots:
            self.assertIn(snapshot, (None, self.body.encode()))

    def test_no_links_write_failure_leaves_no_submission_or_temp(self):
        self.assertTrue(self._check_publication_without_links(fail_write=True))

        denied_target = self.inbox / "denied" / self.target.name
        with patch("unified_memory.infra.vault.os", wraps=os) as publisher:
            publisher.name = "nt"
            publisher.link.side_effect = PermissionError(errno.EPERM, "link denied")
            publisher.rename.side_effect = OSError(errno.ENOSYS, "rename unavailable")
            with self.assertRaises(PermissionError) as caught:
                atomic_create(denied_target, self.body)
        self.assertEqual(caught.exception.errno, errno.EPERM)
        self.assertEqual(list(denied_target.parent.iterdir()), [])

    def test_staging_failure_cleans_only_own_temp(self):
        def fail_sync(descriptor):
            self.target.write_bytes(b"other publisher\n")
            raise OSError(errno.ENOSPC, "staging failed")

        with patch("unified_memory.infra.vault.os.fsync", fail_sync):
            with self.assertRaises(OSError) as caught:
                atomic_create(self.target, self.body)
        self.assertEqual(caught.exception.errno, errno.ENOSPC)
        self.assertEqual(self.target.read_bytes(), b"other publisher\n")
        self.assertEqual(list(self.inbox.iterdir()), [self.target])

    def test_no_links_preserves_existing_submission(self):
        self.target.write_bytes(b"existing submission\n")
        unsupported = OSError(errno.ENOTSUP, "hard links unsupported")
        with patch("unified_memory.infra.vault.os.link", side_effect=unsupported):
            self.assertIs(atomic_create(self.target, self.body), False)
        self.assertEqual(self.target.read_bytes(), b"existing submission\n")
        self.assertEqual(list(self.inbox.iterdir()), [self.target])

    def test_no_links_preserves_concurrent_publishers_files(self):
        other_temp = self.inbox / f".{self.target.name}.deadbeef.tmp"

        def concurrent_publish(source, destination):
            other_temp.write_bytes(b"other work in progress")
            destination.write_bytes(b"other publisher\n")
            raise OSError(errno.ENOTSUP, "hard links unsupported")

        with patch("unified_memory.infra.vault.os.link", side_effect=concurrent_publish):
            self.assertIs(atomic_create(self.target, self.body), False)
        self.assertEqual(self.target.read_bytes(), b"other publisher\n")
        self.assertEqual(other_temp.read_bytes(), b"other work in progress")
        self.assertCountEqual(self.inbox.iterdir(), [self.target, other_temp])

        late_target = self.inbox / "late.md"

        def unavailable_rename(source, destination):
            destination.write_bytes(b"late publisher\n")
            raise OSError(errno.ENOSYS, "rename unavailable")

        with patch("unified_memory.infra.vault.os", wraps=os) as publisher:
            publisher.name = "nt"
            publisher.link.side_effect = OSError(errno.ENOTSUP, "hard links unsupported")
            publisher.rename.side_effect = unavailable_rename
            self.assertIs(atomic_create(late_target, self.body), False)
        self.assertEqual(late_target.read_bytes(), b"late publisher\n")
        self.assertCountEqual(self.inbox.iterdir(), [self.target, other_temp, late_target])


def _submit(agent: str, fact: str) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ingest.cmd_submit(Namespace(agent=agent, fact=fact))
    return buf.getvalue()


def _submit_worker(agent, fact, start, ready, peer_ready, results):
    """Hold publication until the peer also missed the fact or met the vault lock."""
    wait_notice = lock_mod._wait_notice

    def on_contention(*args):
        ready.set()
        return wait_notice(*args)

    def publish(path, text):
        ready.set()
        if not peer_ready.wait(timeout=10):
            raise TimeoutError("peer neither reached publication nor contended for the lock")
        return atomic_create(path, text)

    with patch.object(lock_mod, "_wait_notice", on_contention), patch.object(ingest, "atomic_create", publish):
        start.wait(timeout=10)
        results.put(_submit(agent, fact))


class SubmitIdempotentTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def _submissions(self) -> list:
        inbox = canonical_dir(self.vault) / "Agent提交区"
        return sorted(
            p.name
            for layer in (inbox, inbox / "已处理")
            if layer.is_dir()
            for p in layer.glob("*.md")
            if p.name not in NON_SUBMISSION_FILES
        )

    def _submit_concurrently(self, first, second):
        ctx = multiprocessing.get_context("spawn")
        start = ctx.Barrier(2)
        ready = [ctx.Event(), ctx.Event()]
        results = ctx.Queue()
        workers = [
            ctx.Process(target=_submit_worker, args=(agent, fact, start, ready[index], ready[1 - index], results))
            for index, (agent, fact) in enumerate((("dsh", first), ("codex", second)))
        ]
        try:
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=20)
                self.assertEqual(worker.exitcode, 0, worker)
            return [results.get(timeout=5) for worker in workers]
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.terminate()
                    worker.join()
            results.close()

    def test_concurrent_agents_submit_same_fact_once(self):
        fact = "部署脚本是 scripts/deploy.py"
        outputs = self._submit_concurrently(fact, fact)
        names = self._submissions()
        self.assertEqual(len(names), 1, (names, outputs))
        path = canonical_dir(self.vault) / "Agent提交区" / names[0]
        self.assertEqual(path.read_text(encoding="utf-8"), f"- {fact}\n")
        self.assertEqual(sum("submitted 1 fact line(s)" in output for output in outputs), 1)
        self.assertIn(f"duplicate submission: {path.name} (already in {path.parent.name})\n", outputs)

    def test_concurrent_agents_keep_distinct_facts(self):
        facts = ("部署脚本是 scripts/deploy.py", "部署脚本是 D:/scripts/deploy.py")
        outputs = self._submit_concurrently(*facts)
        for output in outputs:
            self.assertIn("submitted 1 fact line(s)", output)
        inbox = canonical_dir(self.vault) / "Agent提交区"
        self.assertCountEqual(
            [(inbox / name).read_text(encoding="utf-8") for name in self._submissions()],
            [f"- {fact}\n" for fact in facts],
        )

    def test_failed_publication_allows_retry(self):
        fact = "备份目录是 C:/backups"
        with patch.object(ingest, "atomic_create", side_effect=OSError(errno.ENOSPC, "disk full")):
            with self.assertRaises(OSError) as caught:
                _submit("dsh", fact)
        self.assertEqual(caught.exception.errno, errno.ENOSPC)
        self.assertEqual(self._submissions(), [])

        self.assertIn("submitted 1 fact line(s)", _submit("dsh", fact))
        self.assertIn("duplicate submission", _submit("dsh", fact))
        self.assertEqual(len(self._submissions()), 1)

    def test_resubmitting_the_same_fact_writes_no_second_file(self):
        first = _submit("dsh", "备份目录是 C:/backups")
        self.assertIn("submitted 1 fact line(s)", first)

        second = _submit("dsh", "备份目录是 C:/backups")
        self.assertIn("duplicate submission", second)

        names = self._submissions()
        self.assertEqual(len(names), 1, names)
        # The duplicate answers with the existing file, by name.
        self.assertIn(names[0], second)

        # Audit carries the idempotency: one submit row, one
        # submit-duplicate row, and the chain still verifies end to end.
        actions = [r["action"] for r in audit_rows(self.vault)]
        self.assertEqual(actions.count("submit"), 1)
        self.assertEqual(actions.count("submit-duplicate"), 1)
        ok, broken = audit_verify(self.vault)
        self.assertTrue(ok, broken)

    def test_duplicate_after_five_hundred_existing_submissions_is_found(self):
        inbox = canonical_dir(self.vault) / "Agent提交区"
        inbox.mkdir(parents=True, exist_ok=True)
        for index in range(500):
            (inbox / f"legacy-{index:04d}.md").write_text(
                f"- 历史事实 {index}\n", encoding="utf-8"
            )
        target = "- 目录迁移到 D:/archive\n"
        (inbox / "legacy-9999.md").write_text(target, encoding="utf-8")

        output = _submit("dsh", target.removesuffix("\n").removeprefix("- "))

        self.assertIn("duplicate submission: legacy-9999.md", output)
        self.assertEqual(len(self._submissions()), 501)

    def test_a_different_agent_gets_the_same_answer(self):
        _submit("dsh", "部署脚本是 scripts/deploy.py")
        second = _submit("codex", "部署脚本是 scripts/deploy.py")
        self.assertIn("duplicate submission", second)
        self.assertEqual(len(self._submissions()), 1)

    def test_a_genuinely_new_fact_still_gets_its_own_file(self):
        # Negative control: the dedup is exact text, not "anything similar".
        _submit("dsh", "部署脚本是 scripts/deploy.py")
        second = _submit("dsh", "部署脚本是 D:/scripts/deploy.py")
        self.assertIn("submitted 1 fact line(s)", second)
        self.assertEqual(len(self._submissions()), 2)

if __name__ == "__main__":
    unittest.main()
