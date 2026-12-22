# -*- coding: utf-8 -*-
"""P3: core runs with no Hermes, no DSH, no TDAI, no network and no LLM key.

Every command runs in a child process whose environment is minimal: HOME,
APPDATA and LOCALAPPDATA point into the temp root (so ``~/.hermes``,
``%LOCALAPPDATA%\\hermes`` and any DSH plugin dir do not exist there),
PYTHONPATH holds only ``core/`` and a sitecustomize that refuses every socket,
and no ``SILICONFLOW_API_KEY`` is set. The child records every module file it
loaded; the test checks none came from outside the stdlib and ``core/``.
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p3_support as s  # noqa: E402

FOREIGN_RE = re.compile(r"(?i)hermes|[\\/]\.dsh|dsh-|tdai|openclaw|site-packages|integrations")
HARDCODED_RE = re.compile(r"(?i)deskbox|obsidianvault|appdata[\\/]+local[\\/]+hermes|[\\/]\.hermes|dsh-desktop")


class IndependenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if "hermes" in sys.executable.lower():
            raise unittest.SkipTest("run these under a non-Hermes interpreter (e.g. Python 3.11)")

    def setUp(self):
        self.root = s.Root()
        self.addCleanup(self.root.cleanup)
        self.root.pin_in_process(self)
        self.root.seed()
        self.root.add_stale()
        self.cfg = str(self.root.write_config())

    def cli(self, *argv, expect):
        code, out, err = self.root.run_cli("--config", self.cfg, *argv, "--json")
        self.assertEqual(code, expect, (argv, out[-800:], err[-800:]))
        self.assertNotIn("Traceback", err, argv)
        return s.envelope(out)

    def assert_clean_modules(self):
        loaded = sorted({f for f in self.root.module_log.read_text(encoding="utf-8").splitlines() if f})
        stdlib = Path(sys.base_prefix).resolve()
        allowed = (stdlib, s.CORE.resolve(), (self.root.path / "net").resolve())
        foreign = [f for f in loaded if FOREIGN_RE.search(f)
                   or not any(Path(f).resolve().is_relative_to(a) for a in allowed)]
        self.assertEqual(foreign, [])
        self.assertTrue(any("unified_memory" in f for f in loaded))

    def test_full_local_lifecycle_without_external_systems(self):
        home = self.root.path / "home"
        for absent in (home / ".hermes", home / "hermes", home / ".dsh", home / ".unified-memory" / "secrets.yaml"):
            self.assertFalse(absent.exists())
        self.cli("validate", expect=0)
        preview = self.cli("promote", "--dry-run", expect=0)
        self.assertEqual(preview["data"]["candidates"], 3)
        applied = self.cli("promote", "--apply", expect=4)          # one source held for a human ruling
        self.assertEqual(applied["data"]["promoted"], 3)
        forget_preview = self.cli("forget", "--dry-run", expect=0)
        self.assertEqual(forget_preview["data"]["candidates"], 1)
        forgot = self.cli("forget", "--apply", expect=0)
        self.assertEqual(forgot["data"]["moved"], 1)
        queue = self.cli("queue", expect=0)
        self.assertEqual(queue["data"]["conflicts_waiting_human"]["count"], 1)
        self.cli("maintain", "backfill", expect=0)
        self.cli("adapters", "run", "session-archive-candidates", expect=0)
        drift = self.cli("maintain", "drift", expect=0)               # no provenance facts yet
        self.assertEqual(drift["status"], "nothing_due")
        self.cli("adapters", "run", "tdai-sync", expect=6)
        self.cli("adapters", "run", "openclaw-pull", expect=6)

        ctx = self.root.vault / s.CTX
        prefs = (ctx / "我的偏好摘要.md").read_text(encoding="utf-8")
        self.assertEqual(prefs.count(s.NEW_FACTS[0]), 1)
        self.assertNotIn(s.STALE_FACT, (ctx / "UI审美准则.md").read_text(encoding="utf-8"))
        self.assertTrue(any(s.STALE_FACT in p.read_text(encoding="utf-8")
                            for p in (ctx / "记忆遗忘区").glob("*.md")))
        self.assertFalse(self.root.net_log.exists(), "no socket was ever attempted")
        self.assert_clean_modules()

    def test_rerun_is_idempotent(self):
        self.cli("promote", "--apply", expect=4)
        self.cli("forget", "--apply", expect=0)
        notes = sorted((self.root.vault / s.CTX).glob("*.md"))
        before = {p.name: p.read_bytes() for p in notes}
        again = self.cli("promote", "--apply", expect=4)
        self.assertEqual((again["data"]["promoted"], again["data"]["archived"]), (0, []))
        self.assertEqual(self.cli("forget", "--apply", expect=0)["status"], "nothing_due")
        after = {p.name: p.read_bytes() for p in notes}
        self.assertEqual(before, after, "a second run rewrites no canonical note")

    def test_remote_adapter_failure_keeps_local_result(self):
        out = self.cli("promote", "--apply", "--sync", "tdai-sync", expect=4)
        self.assertEqual(out["data"]["adapters"][0]["status"], "unavailable")
        self.assertEqual(out["data"]["promoted"], 3)
        prefs = (self.root.vault / s.CTX / "我的偏好摘要.md").read_text(encoding="utf-8")
        self.assertIn(s.NEW_FACTS[0], prefs)

    def test_legacy_entry_points_also_run_standalone(self):
        for module, args in (("unified_memory.promoter", ["--dry-run"]),
                             ("unified_memory.forgetter", ["--dry-run"]),
                             ("unified_memory.catchup", ["--check", "--json"])):
            code, _out, err = self.root.run_cli("--config", self.cfg, *args, module=module)
            self.assertEqual(code, 0, (module, err[-600:]))
        self.assertFalse(self.root.net_log.exists())

    def test_core_source_has_no_hardcoded_production_paths(self):
        hits = []
        for path in (s.CORE / "unified_memory").rglob("*.py"):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if HARDCODED_RE.search(line):
                    hits.append(f"{path.name}:{number}")
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
