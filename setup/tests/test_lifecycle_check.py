# -*- coding: utf-8 -*-
"""P2 preview: the independent lifecycle check is read-only and registers nothing."""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "setup" / "lifecycle_check.py"
FAKE_CORE = Path(__file__).resolve().parent / "fixtures" / "fake_core"

sys.path.insert(0, str(SCRIPT.parent))
import lifecycle_check  # noqa: E402


class LifecycleCheckTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="p2-lifecycle-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.vault = self.root / "vault"
        shutil.copytree(REPO / "vault-template", self.vault)
        self.home = self.root / "home"
        self.workdir = self.root / "work"
        self.home.mkdir()
        self.workdir.mkdir()
        self.hermes_state = self.root / "hermes_state.json"
        self.env = {
            **os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home),
            "UNIFIED_MEMORY_JOURNAL_DIR": str(self.home / "journal"),
            "UNIFIED_MEMORY_INDEX_DB": str(self.home / "index.db"),
            "PYTHONIOENCODING": "utf-8",
        }

    def _snapshot(self):
        return {
            str(p.relative_to(self.root)): p.read_bytes()
            for p in self.root.rglob("*") if p.is_file()
        }

    def _check(self, *extra, timeout="60", python=sys.executable):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--python", python, "--vault", str(self.vault),
             "--workdir", str(self.workdir), "--timeout", timeout, *extra],
            capture_output=True, text=True, encoding="utf-8", env=self.env, cwd=str(self.workdir),
            timeout=120,
        )
        return proc.returncode, json.loads(proc.stdout)

    def test_fresh_vault_reports_due_and_writes_nothing(self):
        before = self._snapshot()
        code, out = self._check("--preview-tasks")
        self.assertEqual(code, 10)
        self.assertTrue(out["check"]["promote"])
        self.assertEqual(self._snapshot(), before, "the check must not write anything")
        jobs = {t["job"]: t for t in out["task_preview"]}
        self.assertEqual(set(jobs), {"promote", "forget"})
        self.assertIn("-m unified_memory.promoter --auto", jobs["promote"]["bat_text"])
        self.assertEqual(jobs["promote"]["schtasks_argv"][:4], ["schtasks", "/Create", "/TN", "UnifiedMemoryPromote"])
        self.assertFalse(Path(jobs["promote"]["bat_path"]).exists(), "preview must not write the .bat")

    def test_stamped_vault_is_not_due(self):
        today = dt.date.today().isoformat()
        (self.vault / "50-Agent-Context" / "调度状态.json").write_text(
            json.dumps({"last_promote": today, "last_forget": today}), encoding="utf-8")
        code, out = self._check()
        self.assertEqual(code, 0)
        self.assertFalse(out["check"]["promote"])

    def test_hermes_run_today_flags_the_double_writer_risk(self):
        self.hermes_state.write_text(json.dumps({
            "processed_event_ids": [], "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}),
            encoding="utf-8")
        before = self.hermes_state.read_bytes()
        code, out = self._check("--hermes-state", str(self.hermes_state))
        self.assertEqual(code, 10)
        self.assertTrue(out["double_writer_risk"])
        self.assertEqual(self.hermes_state.read_bytes(), before)

    def test_timeout_and_broken_interpreter_fail_explicitly(self):
        code, out = self._check(timeout="0.001")
        self.assertEqual(code, 2)
        self.assertIn("timed out", out["check"]["error"])
        code, out = self._check(python=str(self.root / "missing-python.exe"))
        self.assertEqual(code, 2)


class ReportSchemaTest(unittest.TestCase):
    """``catchup --check`` output is trusted only if it has exactly the right types."""

    GOOD = {"promote": False, "forget": False, "anchor": "2026-12-21",
            "last_promote": "2026-12-22", "last_forget": None}

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="p2-check-schema-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.vault = self.root / "vault"
        self.vault.mkdir()

    def run_fake(self, raw: str):
        (self.root / "fake_mode.json").write_text(json.dumps({"check_raw": raw}), encoding="utf-8")
        return lifecycle_check.run_check(sys.executable, self.vault, self.root, 60, core=FAKE_CORE)

    def test_string_false_is_untrusted_not_due(self):
        code, out = self.run_fake(json.dumps({**self.GOOD, "promote": "false"}))
        self.assertEqual(code, lifecycle_check.EXIT_UNTRUSTED, out)
        self.assertIn("promote must be true or false", out["error"])

    def test_malformed_or_mistyped_reports_are_untrusted(self):
        cases = {
            "not json": "promote=false",
            "truncated": '{"promote": false, "forget":',
            "array": "[false, false]",
            "missing forget": json.dumps({k: v for k, v in self.GOOD.items() if k != "forget"}),
            "missing anchor": json.dumps({k: v for k, v in self.GOOD.items() if k != "anchor"}),
            "missing last_forget": json.dumps({k: v for k, v in self.GOOD.items() if k != "last_forget"}),
            "null promote": json.dumps({**self.GOOD, "promote": None}),
            "number promote": json.dumps({**self.GOOD, "promote": 0}),
            "number forget": json.dumps({**self.GOOD, "forget": 1}),
            "string true forget": json.dumps({**self.GOOD, "forget": "true"}),
            "bad anchor": json.dumps({**self.GOOD, "anchor": "2026-13-01"}),
            "timestamp last_promote": json.dumps({**self.GOOD, "last_promote": "2026-12-22T03:00:00"}),
        }
        for name, raw in cases.items():
            with self.subTest(case=name):
                code, out = self.run_fake(raw)
                self.assertEqual(code, lifecycle_check.EXIT_UNTRUSTED, out)
                self.assertIn("error", out)

    def test_well_typed_reports_are_trusted(self):
        self.assertEqual(self.run_fake(json.dumps(self.GOOD))[0], lifecycle_check.EXIT_NOTHING_DUE)
        code, out = self.run_fake(json.dumps({**self.GOOD, "forget": True}))
        self.assertEqual((code, out["forget"]), (lifecycle_check.EXIT_DUE, True))

    def test_validate_report_unit(self):
        self.assertEqual(lifecycle_check.validate_report(self.GOOD), [])
        self.assertEqual(lifecycle_check.validate_report("x"), ["report is not a JSON object"])
        problems = lifecycle_check.validate_report({"promote": "false", "forget": 0, "anchor": None})
        self.assertEqual(len(problems), 5, problems)


if __name__ == "__main__":
    unittest.main()
