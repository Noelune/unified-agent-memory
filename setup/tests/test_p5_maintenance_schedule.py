# -*- coding: utf-8 -*-
"""P5: zero-resident maintenance scheduling through the existing lifecycle runner."""
from __future__ import annotations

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
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
RUNNER = REPO / "setup" / "lifecycle_runner.py"
REAL_CORE = REPO / "core"
FAKE_CORE = Path(__file__).resolve().parent / "fixtures" / "fake_core"
ARCHIVE_FACT = "用户偏好：默认使用简体中文回答技术问题"


class MaintenanceScheduleTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="p5-maintain-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.vault = self.root / "vault"
        shutil.copytree(REPO / "vault-template", self.vault)
        for note in self.vault.rglob("*.md"):
            raw = note.read_bytes()
            if b"\r\n" in raw:
                note.write_bytes(raw.replace(b"\r\n", b"\n"))
        self.home = self.root / "home"
        self.work = self.root / "work"
        self.logs = self.root / "logs"
        self.state = self.root / "runner-state"
        self.home.mkdir()
        self.work.mkdir()
        self.config = self.home / ".unified-memory.yaml"
        self.config.write_text(f"vault: {self.vault}\n", encoding="utf-8", newline="\n")
        self.hermes_state = self.root / "hermes_state.json"
        self.hermes_state.write_text(json.dumps({"updated_at": "2020-01-01T00:00:00+0800"}), encoding="utf-8")
        self.env = {
            "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
            "WINDIR": os.environ.get("SystemRoot", r"C:\Windows"),
            "PATH": os.pathsep.join([str(Path(sys.executable).parent),
                                     str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32")]),
            "TEMP": str(self.root / "tmp"), "TMP": str(self.root / "tmp"),
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "APPDATA": str(self.home), "LOCALAPPDATA": str(self.home),
            "HOMEDRIVE": Path(str(self.home)).drive,
            "HOMEPATH": str(self.home)[len(Path(str(self.home)).drive):],
            "USERNAME": os.environ.get("USERNAME", "tester"),
            "USERDOMAIN": os.environ.get("USERDOMAIN", ""),
            "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
            "UNIFIED_MEMORY_JOURNAL_DIR": str(self.root / "journal"),
            "UNIFIED_MEMORY_INDEX_DB": str(self.root / "index" / "index.db"),
        }
        (self.root / "tmp").mkdir()

    def run_runner(self, *extra, core=REAL_CORE):
        argv = [sys.executable, str(RUNNER), "--run-maintenance", "--python", sys.executable,
                "--core", str(core), "--vault", str(self.vault), "--config", str(self.config),
                "--workdir", str(self.work), "--log-dir", str(self.logs),
                "--state-dir", str(self.state), "--hermes-state", str(self.hermes_state),
                "--timeout", "60", "--lock-timeout", "5", *extra]
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                              env=self.env, cwd=str(self.work), timeout=180)
        return proc.returncode, json.loads(proc.stdout), proc

    def _archive(self):
        path = self.vault / "50-Agent-Context" / "会话归档" / "2026-12-22.md"
        path.write_text(
            "# Hermes 自动会话归档 2026-12-22\n\n"
            "## 12:00:00 turn `0123456789abcdef0123`\n"
            "### 候选长期事实 / 待整理重点\n"
            f"- {ARCHIVE_FACT}\n", encoding="utf-8", newline="\n",
        )
        return path

    def test_actual_core_runs_handoff_backfill_and_reports_no_key_unavailable(self):
        self._archive()
        code, out, proc = self.run_runner()
        self.assertEqual(code, 0, (out, proc.stderr))
        self.assertEqual(out["result"], "ok", out)
        self.assertEqual(set(out["owned_jobs"]),
                         {"archive-handoff", "backfill", "queue-digest", "drift"})
        self.assertEqual({job: rec["status"] for job, rec in out["jobs"].items()},
                         {job: "ok" for job in out["owned_jobs"]})
        inbox = self.vault / "50-Agent-Context" / "Agent提交区"
        self.assertEqual(len(list(inbox.glob("hermes-archive-*.md"))), 1)
        state = json.loads((self.state / "lifecycle_runner_state.json").read_text(encoding="utf-8"))
        self.assertEqual(set(state["attempts"]), set(out["owned_jobs"]))
        self.assertTrue(all(rec["count"] == 1 and rec["last_ok"] is True
                            for rec in state["attempts"].values()))

        # No LLM key: queue-digest/drift report unavailable and consume nothing.
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] / "core"), *sys.path]):
            from unified_memory.infra import hookstate

        hooks = self.home / ".unified-memory" / "hooks"
        with patch.dict(os.environ, {hookstate.STATE_ENV: str(hooks)}):
            queue = hookstate.queue_path(self.vault)
        queue.parent.mkdir(parents=True, exist_ok=True)
        queue.write_text(json.dumps({
            "path": str(self.root / "missing.jsonl"),
            "vault_id": hookstate.vault_id(self.vault),
        }) + "\n", encoding="utf-8")
        env_note = self.vault / "50-Agent-Context" / "常用路径与环境.md"
        env_note.write_text(env_note.read_text(encoding="utf-8")
                            + "- 默认端口为 7000（溯源：会话归档/2026-12-22.md）\n", encoding="utf-8", newline="\n")
        queue_before = queue.read_bytes()
        schedule_before = (self.vault / "50-Agent-Context" / "调度状态.json").read_bytes() \
            if (self.vault / "50-Agent-Context" / "调度状态.json").exists() else None
        code, out, proc = self.run_runner("--manual")
        self.assertEqual(code, 6, (out, proc.stderr))
        self.assertEqual(out["result"], "partial", out)
        self.assertEqual(out["jobs"]["queue-digest"]["status"], "unavailable")
        self.assertEqual(out["jobs"]["drift"]["status"], "unavailable")
        self.assertEqual(queue.read_bytes(), queue_before)
        if schedule_before is None:
            self.assertFalse((self.vault / "50-Agent-Context" / "调度状态.json").exists())
        else:
            self.assertEqual((self.vault / "50-Agent-Context" / "调度状态.json").read_bytes(), schedule_before)

    def test_hermes_ran_today_blocks_maintenance_before_children(self):
        self._archive()
        self.hermes_state.write_text(json.dumps({"updated_at": dt.datetime.now().isoformat()}), encoding="utf-8")
        before = (self.vault / "50-Agent-Context" / "Agent提交区").iterdir()
        code, out, _ = self.run_runner()
        self.assertEqual((code, out["result"]), (5, "blocked"), out)
        self.assertEqual(list((self.vault / "50-Agent-Context" / "Agent提交区").glob("hermes-archive-*.md")), [])

    def test_failure_backoff_and_manual_retry_use_per_job_budget(self):
        fake_mode = self.root / "fake_mode.json"
        fake_mode.write_text(json.dumps({"maintain_backfill": "fail"}), encoding="utf-8")
        code, out, _ = self.run_runner(core=FAKE_CORE)
        self.assertEqual((code, out["result"]), (1, "partial"), out)
        self.assertEqual(out["jobs"]["backfill"]["status"], "failed")
        self.assertEqual(out["jobs"]["archive-handoff"]["status"], "ok")
        state = json.loads((self.state / "lifecycle_runner_state.json").read_text(encoding="utf-8"))
        self.assertEqual((state["attempts"]["backfill"]["count"], state["attempts"]["backfill"]["last_ok"]),
                         (1, False))
        calls = (self.root / "fake_calls.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(sum(1 for line in calls if line.startswith("maintain:backfill ")), 1)

        code, out, _ = self.run_runner(core=FAKE_CORE)
        self.assertEqual(code, 6, out)
        self.assertEqual(out["jobs"]["backfill"]["status"], "capped")
        calls = (self.root / "fake_calls.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(sum(1 for line in calls if line.startswith("maintain:backfill ")), 1)

        fake_mode.write_text(json.dumps({"maintain_backfill": "ok"}), encoding="utf-8")
        code, out, _ = self.run_runner("--manual", core=FAKE_CORE)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["result"], "ok", out)
        self.assertEqual(out["jobs"]["backfill"]["status"], "ok")
        state = json.loads((self.state / "lifecycle_runner_state.json").read_text(encoding="utf-8"))
        self.assertEqual((state["attempts"]["backfill"]["count"], state["attempts"]["backfill"]["last_ok"]),
                         (2, True))


if __name__ == "__main__":
    unittest.main()
