# -*- coding: utf-8 -*-
"""P3: interruption, journal-commit, archive and permission failures recover.

The hard-crash case kills a child process with ``os._exit`` between the
canonical writes and the journal commit — the worst moment — and checks the
next ordinary ``promote --apply`` rolls the residue back and re-applies it
exactly once.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p3_support as s  # noqa: E402

from unified_memory.app.govern import promote as promote_mod  # noqa: E402
from unified_memory.infra import journal as infra_journal  # noqa: E402
from unified_memory.infra import vault as infra_vault  # noqa: E402

CRASH_AT_COMMIT = """
import os, sys
from unified_memory.infra import vault as v
def _die(*_a, **_k):
    os._exit(9)
v._journal_write_commit = _die
from unified_memory.surface import cli
cli.main(sys.argv[1:])
"""


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.root = s.Root()
        self.addCleanup(self.root.cleanup)
        self.root.pin_in_process(self)
        self.root.seed()
        self.cfg = str(self.root.write_config())
        self.ctx = self.root.vault / s.CTX
        self.prefs = self.ctx / "我的偏好摘要.md"

    def apply(self, *extra):
        code, out, err = s.run_main("--config", self.cfg, "promote", "--apply", *extra, "--json")
        return code, s.envelope(out), err

    def journal_kinds(self):
        return [r["kind"] for r in infra_journal._read(infra_journal.journal_path(self.root.vault))]

    def test_hard_crash_before_commit_is_rolled_back_then_reapplied_once(self):
        original = self.prefs.read_bytes()
        code, _out, err = self.root.run_script(CRASH_AT_COMMIT, "--config", self.cfg, "promote", "--apply", "--json")
        self.assertEqual(code, 9, err[-500:])
        self.assertIn(s.NEW_FACTS[0], self.prefs.read_text(encoding="utf-8"), "uncommitted residue on disk")
        self.assertIsNotNone(infra_journal.pending_intent(self.root.vault))

        code, out, _ = s.run_main("--config", self.cfg, "validate", "--json")
        warn = [p["code"] for p in s.envelope(out)["data"]["problems"]]
        self.assertIn("journal-pending-intent", warn)

        code, env, err = self.apply()
        self.assertEqual(code, 4, (env, err))
        self.assertIsNone(infra_journal.pending_intent(self.root.vault))
        self.assertIn("rollback", self.journal_kinds())
        self.assertEqual(self.journal_kinds()[-1], "commit")
        text = self.prefs.read_text(encoding="utf-8")
        self.assertEqual(text.count(s.NEW_FACTS[0]), 1)
        self.assertTrue(text.startswith(original.decode("utf-8").rstrip("\n")))
        self.assertTrue((self.ctx / "Agent提交区" / "已处理" / "codex-20261222-100000-01.md").is_file())
        code, out, _ = s.run_main("--config", self.cfg, "queue", "--json")
        self.assertEqual(s.envelope(out)["data"]["interrupted_claims"], 0)

    def test_journal_rollback_restores_exact_bytes(self):
        original = {p.name: p.read_bytes() for p in self.ctx.glob("*.md")}
        with mock.patch.object(infra_vault, "_journal_write_commit", side_effect=OSError("commit lost")):
            code, env, _ = self.apply()
        self.assertEqual((code, env["status"]), (1, "failed"))
        self.assertEqual(env["errors"][0]["type"], "OSError")
        infra_journal.recover(self.root.vault)
        self.assertEqual({p.name: p.read_bytes() for p in self.ctx.glob("*.md")}, original)

    def test_journal_commit_failure_recovers_on_the_next_run(self):
        with mock.patch.object(infra_vault, "_journal_write_commit", side_effect=OSError("commit lost")):
            code, env, _ = self.apply()
        self.assertEqual(code, 1)
        self.assertIsNotNone(infra_journal.pending_intent(self.root.vault))
        code, env, err = self.apply()
        self.assertEqual(code, 4, (env, err))
        self.assertTrue(env["data"]["journal_recovered"])
        # Before P3 the review planned against the uncommitted residue: every
        # fact looked like a duplicate, the rollback then removed them and the
        # source was archived anyway — promoted 0, facts gone.
        self.assertEqual(env["data"]["promoted"], 3)
        self.assertEqual(self.prefs.read_text(encoding="utf-8").count(s.NEW_FACTS[0]), 1)
        self.assertIsNone(infra_journal.pending_intent(self.root.vault))

    def test_archive_move_failure_is_partial_and_the_rerun_finishes_it(self):
        real_move = shutil.move
        state = {"failed": False}

        def fail_once(src, dst, *a, **k):
            if not state["failed"]:
                state["failed"] = True
                raise PermissionError("file in use")
            return real_move(src, dst, *a, **k)

        with mock.patch.object(promote_mod.shutil, "move", side_effect=fail_once):
            code, env, _ = self.apply()
        self.assertEqual((code, env["status"]), (4, "partial"))
        self.assertTrue(env["data"]["archive_failed"])
        self.assertTrue((self.ctx / "Agent提交区" / "codex-20261222-100000-01.md").is_file())
        code, env, _ = self.apply()
        self.assertEqual(env["data"]["promoted"], 0)
        self.assertEqual(env["data"]["archive_failed"], [])
        self.assertTrue((self.ctx / "Agent提交区" / "已处理" / "codex-20261222-100000-01.md").is_file())
        self.assertEqual(self.prefs.read_text(encoding="utf-8").count(s.NEW_FACTS[0]), 1)

    def test_permission_error_on_write_is_observable_and_leaves_no_residue(self):
        original = self.prefs.read_bytes()
        with mock.patch("unified_memory.infra.vault.os.replace", side_effect=PermissionError("access denied")):
            code, env, _ = self.apply()
        self.assertEqual((code, env["status"]), (1, "failed"))
        self.assertEqual(env["errors"][0]["type"], "PermissionError")
        self.assertEqual(self.prefs.read_bytes(), original)
        self.assertEqual([p for p in self.root.vault.rglob("*.tmp")], [])
        code, env, _ = self.apply()
        self.assertEqual(env["data"]["promoted"], 3)

    def test_lock_held_elsewhere_reports_locked_and_writes_nothing(self):
        before = s.snapshot(self.root.vault)
        with mock.patch("unified_memory.app.govern.promote.file_lock",
                        side_effect=TimeoutError("could not acquire the vault lock")):
            code, env, _ = self.apply()
        self.assertEqual((code, env["status"]), (5, "locked"))
        self.assertEqual(s.diff(before, s.snapshot(self.root.vault)), [])

    def test_lock_left_by_a_dead_process_is_recovered(self):
        child = subprocess.Popen([sys.executable, "-S", "-c", "pass"])
        child.wait(60)
        dead_pid = child.pid
        del child
        (self.root.vault / ".lock").write_text(f"pid={dead_pid} token=crashed\n", encoding="utf-8")
        started = time.monotonic()
        code, env, err = self.apply()
        self.assertEqual(code, 4, (env, err))
        self.assertLess(time.monotonic() - started, 20, "no 30 s wait on a dead owner")
        self.assertFalse((self.root.vault / ".lock").exists())

    def test_lock_of_a_live_process_is_respected_and_not_signalled(self):
        from unified_memory.infra.lock import file_lock
        sleeper = subprocess.Popen([sys.executable, "-S", "-c", "import time; time.sleep(60)"])
        self.addCleanup(sleeper.wait, 60)
        self.addCleanup(sleeper.kill)
        lock = self.root.vault / ".lock"
        lock.write_text(f"pid={sleeper.pid} token=alive\n", encoding="utf-8")
        no_kill = mock.patch("unified_memory.infra.lock.os.kill", side_effect=AssertionError("os.kill used as a probe"))
        with no_kill if os.name == "nt" else contextlib.nullcontext():
            with self.assertRaises(TimeoutError):
                with s.redirect_stderr(s.io.StringIO()):
                    with file_lock(self.root.vault, timeout_s=1.0, poll_s=0.1):
                        pass
        self.assertIsNone(sleeper.poll(), "the live owner was not touched")
        self.assertTrue(lock.exists())

    def test_repair_backup_restores_the_original_bytes(self):
        self.prefs.write_text(self.prefs.read_text(encoding="utf-8") + s.SEED_PREF, encoding="utf-8", newline="\n")
        original = self.prefs.read_bytes()
        from unified_memory.app.maintain.repair import repair_existing
        with s.redirect_stdout(s.io.StringIO()):
            report = repair_existing(self.root.vault)
        self.assertNotEqual(self.prefs.read_bytes(), original)
        backups = list((self.ctx / "情境信息").glob("_repair_backup_*/我的偏好摘要.md"))
        self.assertEqual(len(backups), 1, report)
        self.assertEqual(backups[0].read_bytes(), original)
        shutil.copyfile(backups[0], self.prefs)
        self.assertEqual(self.prefs.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
