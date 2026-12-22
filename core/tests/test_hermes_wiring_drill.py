# -*- coding: utf-8 -*-
"""Repeatable switch/rollback drill on a temporary promoter copy.

legacy entry -> ``promoter_wiring.py apply`` -> wired entry -> ``rollback``
-> legacy entry, driving the promoter CLI as a child process (real argument
parsing, module loading from the script directory, adapter import through
the wiring, exit codes).  Each wiring step is fingerprint-gated; mismatches
must stop without changing anything.

Default layer: the synthetic fixture, with its default arguments (digest
included).  With ``UNIFIED_MEMORY_HERMES_PROMOTER`` set, the same drill runs
on a real-script copy with ``--no-digest`` (the real digest is a networked
LLM step); TDAI points at a closed local port.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "core"))
sys.path.insert(0, str(REPO / "integrations" / "hermes"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_promoter_fixture as fixture  # noqa: E402
import hermes_run_adapter as adapter  # noqa: E402
import promoter_wiring  # noqa: E402

WIRING_CLI = REPO / "integrations" / "hermes" / "promoter_wiring.py"
DIGEST_FACT = "长期配置：digest 产出的提交目录固定在 Agent提交区 根目录。"
UNCLASSIFIED_FACT = "长期保留：跨会话里对同一对象的称呼保持一致，避免每次重新询问。"


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class WiringDrillTest(unittest.TestCase):
    def setUp(self):
        self.root = fixture.make_root("p1-drill-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.env = {
            **os.environ, **fixture.isolated_env(self.root),
            "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
        }
        self.real = fixture.layer() != "synthetic fixture"
        if not self.real:
            self.env["HERMES_FIXTURE_DIGEST_FACT"] = DIGEST_FACT
        self.script = fixture.install_promoter(self.root, wired=False)
        self.vault = self.root / "vault"
        self.state = self.root / "hermes" / "dream_memory_promoter_state.json"
        self.submissions = self.vault / "50-Agent-Context" / "Agent提交区"
        self.archive = self.vault / "50-Agent-Context" / "会话归档"
        self.archive.mkdir(parents=True, exist_ok=True)
        self.fallback = self.vault / "50-Agent-Context" / "情境信息" / "未归类事实.md"
        self.backups = self.root / "wiring-backups"

    def _cli(self, *args):
        argv = list(args) + (["--no-digest"] if self.real else [])
        proc = subprocess.run(
            [sys.executable, str(self.script), *argv], capture_output=True, text=True,
            encoding="utf-8", env=self.env, cwd=str(self.root), timeout=120,
        )
        try:
            out = json.loads(proc.stdout)
        except ValueError:
            out = {"raw_stdout": proc.stdout[-500:], "stderr": proc.stderr[-2000:]}
        return proc.returncode, out

    def _wiring(self, *args):
        proc = subprocess.run(
            [sys.executable, str(WIRING_CLI), *args], capture_output=True, text=True,
            encoding="utf-8", env=self.env, cwd=str(self.root), timeout=60,
        )
        return proc.returncode, json.loads(proc.stdout)

    def _digest_ran(self):
        return any(p.name.startswith("hermes-digest-") for p in self.submissions.glob("*.md")) or any(
            p.name.startswith("hermes-digest-") for p in (self.submissions / "已处理").glob("*.md"))

    def _clear_digest(self):
        for folder in (self.submissions, self.submissions / "已处理"):
            for p in folder.glob("hermes-digest-*.md"):
                p.unlink()

    def _aged_pending_daily(self, name, event):
        daily = self.archive / name
        daily.write_text(
            f"# Hermes 自动会话归档 {daily.stem}\n\n## 12:00:00 turn `{event}`\n"
            f"### 候选长期事实 / 待整理重点\n- {UNCLASSIFIED_FACT}\n",
            encoding="utf-8",
        )
        old = time.time() - 10 * 86400
        os.utime(daily, (old, old))
        return f"{self.archive.name}/{daily.name}"

    def test_legacy_to_wired_to_rollback(self):
        original_sha = _sha(self.script)
        self.assertEqual(self._wiring("status", "--script", str(self.script))[1]["status"], "legacy")

        # 1. legacy entry: a corrupt state does not stop the digest or the run
        self.state.write_text("{broken", encoding="utf-8")
        code, out = self._cli()
        self.assertEqual(code, 0, out)
        if not self.real:
            self.assertTrue(self._digest_ran(), "legacy main runs the digest first")
        self.state.unlink()
        self._clear_digest()

        # 2. fingerprint gate: a wrong expected hash changes nothing
        code, out = self._wiring("apply", "--script", str(self.script),
                                 "--expected-sha256", "0" * 64, "--backup-dir", str(self.backups))
        self.assertEqual(code, 2)
        self.assertIn("fingerprint mismatch", out["error"])
        self.assertEqual(_sha(self.script), original_sha)

        # 3. apply
        code, out = self._wiring("apply", "--script", str(self.script),
                                 "--expected-sha256", original_sha, "--backup-dir", str(self.backups))
        self.assertEqual(code, 0, out)
        manifest = Path(out["manifest"])
        recorded = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(recorded["original_sha256"], original_sha)
        self.assertEqual(_sha(self.script), recorded["wired_sha256"])
        wired_text = self.script.read_text(encoding="utf-8")
        self.assertEqual(promoter_wiring.status(wired_text), "wired")
        for marker in ("def _legacy_run(", "def _legacy_main(", "run_with_handoff(", "main_with_handoff("):
            self.assertIn(marker, wired_text)

        # 4. wired entry: precheck before digest, exit code 3, state untouched
        self.state.write_text("{broken", encoding="utf-8")
        code, out = self._cli()
        self.assertEqual(code, adapter.EXIT_STATE_ERROR, out)
        self.assertEqual(out["aborted"], "state_error")
        self.assertFalse(self._digest_ran())
        self.assertEqual(self.state.read_text(encoding="utf-8"), "{broken")
        self.state.unlink()

        # 5. wired entry reads a pending daily outside the window (whole entry delegated)
        key = self._aged_pending_daily("2026-12-05.md", "ab" * 8)
        self.state.write_text(json.dumps({"processed_event_ids": [],
                                          "pending_daily_sources": {key: {"reason": "held"}}}),
                              encoding="utf-8")
        code, out = self._cli()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["pending_daily_retried"], [key])
        self.assertIn("ab" * 8, out["processed_event_ids"])
        self.assertNotIn("pending_daily_sources", json.loads(self.state.read_text(encoding="utf-8")))

        # 6. rollback refuses a script that drifted from the recorded wired version
        wired_bytes = self.script.read_bytes()
        self.script.write_bytes(wired_bytes + b"\n# local edit\n")
        code, out = self._wiring("rollback", "--manifest", str(manifest))
        self.assertEqual(code, 2)
        self.assertIn("not the wired version", out["error"])
        self.script.write_bytes(wired_bytes)

        # 7. rollback restores the exact original bytes
        key2 = self._aged_pending_daily("2026-12-06.md", "cd" * 8)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        state["pending_daily_sources"] = {key2: {"reason": "held"}}
        self.state.write_text(json.dumps(state), encoding="utf-8")
        code, out = self._wiring("rollback", "--manifest", str(manifest))
        self.assertEqual(code, 0, out)
        self.assertEqual(_sha(self.script), original_sha)
        self.assertEqual(self._wiring("status", "--script", str(self.script))[1]["status"], "legacy")

        # 8. legacy entry after rollback keeps -- but no longer consumes -- pending
        self._clear_digest()
        code, out = self._cli()
        self.assertEqual(code, 0, out)
        after = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(list(after.get("pending_daily_sources", {})), [key2])
        self.assertNotIn("cd" * 8, after["processed_event_ids"])

    def test_apply_refuses_unknown_or_already_wired_scripts(self):
        sha = _sha(self.script)
        code, out = self._wiring("apply", "--script", str(self.script),
                                 "--expected-sha256", sha, "--backup-dir", str(self.backups))
        self.assertEqual(code, 0, out)
        wired_sha = _sha(self.script)
        code, out = self._wiring("apply", "--script", str(self.script),
                                 "--expected-sha256", wired_sha, "--backup-dir", str(self.backups))
        self.assertEqual(code, 2)
        self.assertIn("not a recognizable legacy promoter", out["error"])
        self.assertEqual(_sha(self.script), wired_sha)

    def test_rollback_refuses_a_tampered_backup(self):
        sha = _sha(self.script)
        code, out = self._wiring("apply", "--script", str(self.script),
                                 "--expected-sha256", sha, "--backup-dir", str(self.backups))
        manifest = Path(out["manifest"])
        backup = Path(json.loads(manifest.read_text(encoding="utf-8"))["backup_path"])
        backup.write_bytes(backup.read_bytes() + b"#")
        wired = self.script.read_bytes()
        code, out = self._wiring("rollback", "--manifest", str(manifest))
        self.assertEqual(code, 2)
        self.assertIn("backup no longer matches", out["error"])
        self.assertEqual(self.script.read_bytes(), wired)

    def test_render_rejects_scripts_without_the_expected_entry_points(self):
        text = self.script.read_text(encoding="utf-8")
        for broken in (
            text.replace("\ndef run(", "\ndef run_v2("),
            text.replace("\ndef main(argv=None) -> int:\n", "\ndef main():\n"),
            text.replace('\nif __name__ == "__main__":\n', "\n"),
        ):
            with self.assertRaises(promoter_wiring.WiringError):
                promoter_wiring.render_wired(broken)


if __name__ == "__main__":
    unittest.main()
