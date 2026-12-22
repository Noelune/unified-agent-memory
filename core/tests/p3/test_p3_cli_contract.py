# -*- coding: utf-8 -*-
"""P3: every status maps to its documented exit code; help and JSON are stable."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p3_support as s  # noqa: E402

from unified_memory.app.lifecycle import contract  # noqa: E402
from unified_memory.infra import taskqueue  # noqa: E402

VERBS = ("validate", "promote", "forget", "queue", "retry", "maintain", "adapters")


class ExitCodeTableTest(unittest.TestCase):
    def setUp(self):
        self.root = s.Root()
        self.addCleanup(self.root.cleanup)
        self.root.pin_in_process(self)
        self.root.seed()
        self.cfg = str(self.root.write_config())

    def run_verb(self, *argv):
        code, out, err = s.run_main("--config", self.cfg, *argv, "--json")
        env = s.envelope(out)
        self.assertEqual(env["exit_code"], code, (argv, env))
        return code, env

    def test_table_is_the_documented_one(self):
        self.assertEqual(contract.STATUS_EXIT, {"ok": 0, "nothing_due": 0, "failed": 1, "untrusted": 3,
                                                "partial": 4, "locked": 5, "unavailable": 6})
        self.assertEqual(contract.EXIT_USAGE, 2)

    def test_ok_and_nothing_due_exit_0(self):
        code, env = self.run_verb("promote")
        self.assertEqual((code, env["status"]), (0, "ok"))
        code, env = self.run_verb("forget")
        self.assertEqual((code, env["status"]), (0, "nothing_due"))

    def test_partial_exit_4_when_a_source_is_held_for_a_conflict(self):
        code, env = self.run_verb("promote", "--apply")
        self.assertEqual((code, env["status"]), (4, "partial"))
        self.assertEqual(env["data"]["held_conflict"], ["claude-20261222-100100-01.md"])

    def test_failed_exit_1_on_an_unexpected_error(self):
        with mock.patch("unified_memory.app.lifecycle.commands.auto_promote_outcome",
                        side_effect=RuntimeError(f"boom at {self.root.vault}")):
            code, env = self.run_verb("promote", "--apply")
        self.assertEqual((code, env["status"]), (1, "failed"))
        self.assertEqual(env["errors"][0]["type"], "RuntimeError")
        self.assertNotIn(str(self.root.vault), env["errors"][0]["message"])

    def test_untrusted_exit_3_for_vault_and_queue_problems(self):
        code, env = s.run_main("promote", "--vault", str(self.root.path / "nowhere"), "--json")[0], None
        self.assertEqual(code, 3)
        path = taskqueue.queue_path(self.root.vault)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[]", encoding="utf-8")
        code, env = self.run_verb("queue")
        self.assertEqual((code, env["status"]), (3, "untrusted"))
        self.assertEqual(path.read_text(encoding="utf-8"), "[]", "a corrupt queue is never rewritten")

    def test_locked_exit_5(self):
        def held(*_a, **_k):
            raise TimeoutError("could not acquire the vault lock within 30s")
        with mock.patch("unified_memory.app.govern.promote.file_lock", side_effect=held):
            code, env = self.run_verb("promote", "--apply")
        self.assertEqual((code, env["status"]), (5, "locked"))

    def test_unavailable_exit_6(self):
        code, env = self.run_verb("adapters", "run", "tdai-sync")
        self.assertEqual((code, env["status"]), (6, "unavailable"))
        ctx = self.root.vault / s.CTX
        note = ctx / "常用路径与环境.md"
        note.write_text(note.read_text(encoding="utf-8")
                        + "- 默认端口为 7000（溯源：会话归档/2026-12-22.md）\n", encoding="utf-8")
        code, env = self.run_verb("maintain", "drift")
        self.assertEqual((code, env["status"]), (6, "unavailable"))
        self.assertFalse(env["data"]["llm_configured"])

    def test_usage_exit_2(self):
        for argv in (("retry",), ("promote", "--sync", "tdai-sync"), ("adapters", "run"),
                     ("promote", "--dry-run", "--apply")):
            code, _out, _err = s.run_main("--config", self.cfg, *argv)
            self.assertEqual(code, 2, argv)

    def test_every_verb_has_help_with_the_exit_code_table(self):
        for verb in VERBS:
            code, out, _ = s.run_main(verb, "--help")
            self.assertEqual(code, 0, verb)
            self.assertIn("exit codes:", out, verb)
            self.assertIn("--json", out, verb)

    def test_human_output_has_no_absolute_paths_or_fact_text(self):
        for argv in (("promote",), ("validate",), ("queue",), ("forget",)):
            code, out, err = s.run_main("--config", self.cfg, *argv)
            self.assertEqual(code, 0, argv)
            self.assertNotIn(str(self.root.path), out + err, argv)
            for fact in s.NEW_FACTS:
                self.assertNotIn(fact, out + err, argv)


if __name__ == "__main__":
    unittest.main()
