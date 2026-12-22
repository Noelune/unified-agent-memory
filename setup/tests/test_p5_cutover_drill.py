# -*- coding: utf-8 -*-
"""P5 isolated cutover and rollback drill (temporary copies only).

The drill chains the existing P1/P2/P3 scripts on one throw-away root:

* P2 ``lifecycle_check.py`` / ``lifecycle_runner.py`` preflight, dry-run and
  double-writer failure stop;
* P1 ``promoter_wiring.py`` fingerprint-gated legacy -> wired switch,
  candidate handoff with an injected failure and retry, and rollback;
* P3 ``runtime_layout.py`` install / verify / switch / rollback.

Every vault, state, journal, promoter script, runtime root and task definition
lives under the test's temporary root.  Nothing outside that root is written,
no production path or credential is referenced, and no task is registered.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CORE = REPO / "core"
HERMES_INTEGRATION = REPO / "integrations" / "hermes"
FIXTURE_PROMOTER = REPO / "core" / "tests" / "fixtures" / "hermes_promoter" / "dream_memory_promoter.py"
RUNNER = REPO / "setup" / "lifecycle_runner.py"
CHECK = REPO / "setup" / "lifecycle_check.py"
LAYOUT = REPO / "setup" / "runtime_layout.py"
WIRING = HERMES_INTEGRATION / "promoter_wiring.py"
SIDE_DUTIES = HERMES_INTEGRATION / "side_duties.py"
CTX = "50-Agent-Context"
UNCLASSIFIED_SUBMISSION = "当前团队周会长期固定在每周三上午举行"
UNCLASSIFIED_DAILY = "当前团队周会长期固定在每周四上午举行"


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class P5CutoverDrillTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="p5-cutover-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        for name in ("home", "work", "logs", "runner-state", "journal", "index",
                     "state", "hook", "tmp", "backups", "tasks", "pre-switch"):
            (self.root / name).mkdir()

        self.vault = self.root / "vault"
        shutil.copytree(REPO / "vault-template", self.vault)
        for note in self.vault.rglob("*.md"):
            raw = note.read_bytes()
            if b"\r\n" in raw:
                note.write_bytes(raw.replace(b"\r\n", b"\n"))
        self.ctx = self.vault / CTX
        self.submissions = self.ctx / "Agent提交区"
        self.archive = self.ctx / "会话归档"
        self.fallback = self.ctx / "情境信息" / "未归类事实.md"

        self.home = self.root / "home"
        self.work = self.root / "work"
        self.logs = self.root / "logs"
        self.runner_state = self.root / "runner-state"
        self.journal = self.root / "journal"
        self.runtime = self.root / "runtime"
        self.config = self.home / ".unified-memory.yaml"
        self.config.write_text(f"vault: {self.vault}\n", encoding="utf-8", newline="\n")

        self.hermes = self.root / "hermes"
        (self.hermes / "scripts").mkdir(parents=True)
        self.script = self.hermes / "scripts" / "dream_memory_promoter.py"
        shutil.copy2(FIXTURE_PROMOTER, self.script)
        self.hermes_state = self.hermes / "dream_memory_promoter_state.json"

        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        home = str(self.home)
        drive = Path(home).drive
        self.env = {
            "SystemRoot": system_root,
            "WINDIR": system_root,
            "PATH": os.pathsep.join([str(Path(sys.executable).parent),
                                     str(Path(system_root) / "System32")]),
            "TEMP": str(self.root / "tmp"),
            "TMP": str(self.root / "tmp"),
            "HOME": home,
            "USERPROFILE": home,
            "APPDATA": home,
            "LOCALAPPDATA": home,
            "HOMEDRIVE": drive,
            "HOMEPATH": home[len(drive):],
            "USERNAME": os.environ.get("USERNAME", "tester"),
            "USERDOMAIN": os.environ.get("USERDOMAIN", ""),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "HERMES_HOME": str(self.hermes),
            "OBSIDIAN_VAULT_PATH": str(self.vault),
            "UNIFIED_MEMORY_VAULT": str(self.vault),
            "UNIFIED_MEMORY_JOURNAL_DIR": str(self.journal),
            "UNIFIED_MEMORY_INDEX_DB": str(self.root / "index" / "index.db"),
            "UNIFIED_MEMORY_STATE_DIR": str(self.root / "state"),
            "UNIFIED_MEMORY_HOOK_STATE": str(self.root / "hook"),
            "TDAI_GATEWAY_URL": "http://127.0.0.1:9",
        }

    # -- helpers ---------------------------------------------------------

    def _env(self, extra=None):
        return {**self.env, **(extra or {})}

    def _snapshot(self, *directories):
        out = {}
        for base in directories:
            for path in sorted(Path(base).rglob("*")):
                if path.is_file():
                    out[str(path.relative_to(self.root)).replace("\\", "/")] = path.read_bytes()
        return out

    def _copy_backup(self, source: Path, name: str) -> Path:
        target = self.root / "pre-switch" / name
        shutil.copytree(source, target)
        return target

    def _restore_backup(self, backup: Path, target: Path) -> None:
        assert backup.resolve().is_relative_to(self.root.resolve())
        assert target.resolve().is_relative_to(self.root.resolve())
        shutil.rmtree(target)
        shutil.copytree(backup, target)

    def _submit(self, name: str, facts: list[str]) -> Path:
        path = self.submissions / name
        path.write_text("".join(f"- {fact}\n" for fact in facts), encoding="utf-8", newline="\n")
        return path

    def _write_state(self, state: dict | str) -> None:
        text = state if isinstance(state, str) else json.dumps(state, ensure_ascii=False, indent=2)
        self.hermes_state.write_text(text, encoding="utf-8", newline="\n")

    def _run(self, argv, *, text=True, env_extra=None, timeout=180):
        return subprocess.run(
            [str(part) for part in argv],
            cwd=str(self.work),
            env=self._env(env_extra),
            capture_output=True,
            text=text,
            encoding="utf-8" if text else None,
            timeout=timeout,
        )

    def _check(self, *extra, env_extra=None):
        proc = self._run([
            sys.executable, CHECK, "--python", sys.executable,
            "--vault", self.vault, "--workdir", self.work, *extra,
        ], env_extra=env_extra)
        self.assertEqual(proc.returncode in (0, 10), True, proc.stderr)
        return proc.returncode, json.loads(proc.stdout)

    def _runner_argv(self, mode, core, *, hermes_state=None):
        argv = [
            sys.executable, RUNNER, mode, "--python", sys.executable,
            "--core", core, "--vault", self.vault, "--config", self.config,
            "--workdir", self.work, "--log-dir", self.logs,
            "--state-dir", self.runner_state, "--timeout", "120", "--lock-timeout", "5",
        ]
        if hermes_state is not None:
            argv += ["--hermes-state", hermes_state]
        return argv

    def _runner(self, mode, core, *, hermes_state=None):
        proc = self._run(self._runner_argv(mode, core, hermes_state=hermes_state))
        return proc.returncode, json.loads(proc.stdout)

    def _runner_raw(self, mode, core, *, hermes_state=None):
        return self._run(self._runner_argv(mode, core, hermes_state=hermes_state), text=False)

    def _wiring(self, *args):
        proc = self._run([sys.executable, WIRING, *args])
        return proc.returncode, json.loads(proc.stdout)

    def _layout(self, *args):
        proc = self._run([sys.executable, LAYOUT, *args, "--root", self.runtime, "--json"])
        return proc.returncode, json.loads(proc.stdout) if proc.stdout.strip() else {"stderr": proc.stderr}

    def _promoter(self, *args, env_extra=None):
        proc = self._run([sys.executable, self.script, *args], env_extra=env_extra)
        return proc.returncode, json.loads(proc.stdout)

    def _second_source(self) -> Path:
        source = self.root / "source-b"
        shutil.copytree(CORE / "unified_memory", source / "core" / "unified_memory",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy2(CORE / "pyproject.toml", source / "core" / "pyproject.toml")
        shutil.copytree(REPO / "vault-template", source / "vault-template")
        marker = source / "core" / "unified_memory" / "__init__.py"
        marker.write_text(marker.read_text(encoding="utf-8") + "# P5 drill release marker\n",
                          encoding="utf-8", newline="\n")
        return source

    def _aged_pending_daily(self, name: str, event: str, fact: str) -> str:
        daily = self.archive / name
        daily.write_text(
            f"# Hermes 自动会话归档 {daily.stem}\n\n## 12:00:00 turn `{event}`\n"
            f"### 候选长期事实 / 待整理重点\n- {fact}\n",
            encoding="utf-8", newline="\n",
        )
        old = time.time() - 10 * 86400
        os.utime(daily, (old, old))
        return f"{self.archive.name}/{daily.name}"

    def _core_cli(self, core: Path, *args):
        proc = self._run(
            [sys.executable, "-m", "unified_memory.memory", *args],
            env_extra={"PYTHONPATH": str(core)},
        )
        return proc.returncode, json.loads(proc.stdout), proc

    def _run_archive_failure_retry(self, core: Path) -> dict:
        helper = self.work / "inject_archive_failure.py"
        helper.write_text(
            "import json, sys, time\n"
            "from pathlib import Path\n"
            "from unittest import mock\n"
            "from unified_memory.app.lifecycle import archive_handoff, tasks\n"
            "from unified_memory.infra import taskqueue\n"
            "vault = Path(sys.argv[1])\n"
            "with mock.patch.object(archive_handoff, 'atomic_create', side_effect=OSError('simulated write failure')):\n"
            "    first = archive_handoff.handoff_archive_candidates(vault, dry_run=False)\n"
            "queue = taskqueue.load(vault)\n"
            "item = next(iter(queue['items'].values()))\n"
            "status, data = tasks.retry(vault, key=item['key'], all_due=False,\n"
            "    handlers=archive_handoff.retry_handlers(vault), now=time.time() + 3600)\n"
            "print(json.dumps({'first': list(first), 'retry': [status, data],\n"
            "    'queue_status': taskqueue.load(vault)['items'][item['key']]['status']}, ensure_ascii=False))\n",
            encoding="utf-8", newline="\n",
        )
        proc = self._run([sys.executable, helper, self.vault], env_extra={"PYTHONPATH": str(core)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def _run_handoff_failure(self) -> dict:
        helper = self.work / "inject_handoff_failure.py"
        helper.write_text(
            "import importlib.util, json, sys\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import hermes_run_adapter as adapter\n"
            "spec = importlib.util.spec_from_file_location('p5_promoter', sys.argv[2])\n"
            "dmp = importlib.util.module_from_spec(spec)\n"
            "sys.modules['p5_promoter'] = dmp\n"
            "spec.loader.exec_module(dmp)\n"
            "def fail(*_args, **_kwargs):\n"
            "    raise OSError('simulated handoff failure')\n"
            "adapter.handoff.handoff_unclassified = fail\n"
            "result = adapter.run_with_handoff(dmp, days=2, dry_run=False, limit=100)\n"
            "print(json.dumps(result, ensure_ascii=False))\n",
            encoding="utf-8", newline="\n",
        )
        proc = self._run([sys.executable, helper, HERMES_INTEGRATION, self.script])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    # -- tests -----------------------------------------------------------

    def test_preflight_blocks_second_writer_and_task_preview_is_temp_only(self):
        code, installed = self._layout("install", "--source-repo", str(REPO))
        self.assertEqual(code, 0, installed)
        core = self.runtime / "releases" / installed["release"] / "code"
        self._submit("codex-20261222-010000-01.md", ["用户偏好：默认使用简体中文回答技术问题"])
        self._write_state({
            "processed_event_ids": [],
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        })

        before = self._snapshot(self.vault, self.home, self.journal, self.hermes, self.work)
        code, checked = self._check("--hermes-state", self.hermes_state, "--preview-tasks")
        self.assertEqual(code, 10, checked)
        self.assertTrue(checked["double_writer_risk"])
        jobs = {item["job"]: item for item in checked["task_preview"]}
        self.assertEqual(set(jobs), {"promote", "forget"})
        for job in jobs.values():
            self.assertTrue(Path(job["bat_path"]).resolve().is_relative_to(self.vault.resolve()), job)
        self.assertEqual(list(self.root.rglob("*.bat")), [])
        self.assertEqual(self._snapshot(self.vault, self.home, self.journal, self.hermes, self.work), before)

        code, checked = self._runner("--check", core, hermes_state=self.hermes_state)
        self.assertEqual(code, 10, checked)
        self.assertTrue(checked["double_writer_risk"])
        self.assertEqual(self._snapshot(self.vault, self.home, self.journal, self.hermes, self.work), before)

        code, dry = self._runner("--dry-run", core, hermes_state=self.hermes_state)
        self.assertEqual(code, 10, dry)
        self.assertTrue(dry["scratch_removed"])
        self.assertTrue(dry["double_writer_risk"])
        self.assertEqual(self._snapshot(self.vault, self.home, self.journal, self.hermes, self.work), before)

        code, blocked = self._runner("--run", core, hermes_state=self.hermes_state)
        self.assertEqual((code, blocked["result"]), (5, "blocked"), blocked)
        self.assertEqual(self._snapshot(self.vault, self.home, self.journal, self.hermes, self.work), before)
        self.assertTrue((self.submissions / "codex-20261222-010000-01.md").exists())

        raw = self._runner_raw("--print-task-xml", core, hermes_state=self.hermes_state)
        self.assertEqual(raw.returncode, 0, raw.stderr)
        self.assertEqual(raw.stdout[:2], b"\xff\xfe")
        xml_text = raw.stdout.decode("utf-16")
        tree = ET.fromstring(raw.stdout)
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        arguments = tree.find("t:Actions/t:Exec/t:Arguments", ns).text
        for path in (self.vault, self.config, self.work, self.logs, self.runner_state,
                     self.hermes_state, core):
            self.assertIn(str(path.resolve()), arguments)
        for token in ("ObsidianVault", "secrets.yaml", "credential_vault", "Desktop"):
            self.assertNotIn(token, xml_text)
        task_xml = self.root / "tasks" / "UnifiedMemoryLifecycle.xml"
        task_xml.write_bytes(raw.stdout)
        self.assertEqual(task_xml.read_bytes()[:2], b"\xff\xfe")
        self.assertEqual(list(self.root.rglob("*.bat")), [])

    def test_isolated_switch_candidate_handoff_verify_failure_stop_and_rollback(self):
        # Runtime release switch and refused rollback on a tampered previous.
        code, first = self._layout("install", "--source-repo", str(REPO))
        self.assertEqual(code, 0, first)
        first_code = self.runtime / "releases" / first["release"] / "code"
        code, second = self._layout("install", "--source-repo", str(self._second_source()))
        self.assertEqual(code, 0, second)
        self.assertEqual(second["previous"], first["release"])
        victim = self.runtime / "releases" / first["release"] / "code" / "unified_memory" / "memory.py"
        saved = victim.read_bytes()
        victim.write_bytes(b"broken")
        code, refused = self._layout("rollback")
        self.assertEqual(code, 1, refused)
        self.assertIn("failed verification", refused["error"])
        self.assertEqual(json.loads((self.runtime / "runtime.json").read_text(encoding="utf-8"))["current"],
                         second["release"])
        victim.write_bytes(saved)
        code, back = self._layout("rollback")
        self.assertEqual((code, back["current"]), (0, first["release"]), back)
        code, verified = self._layout("verify")
        self.assertEqual((code, verified["ok"]), (0, True), verified)

        # Preflight on a temp copy where Hermes has not run today.
        self._submit("codex-20261222-010000-01.md", ["用户偏好：默认使用简体中文回答技术问题"])
        self._write_state({"processed_event_ids": [], "updated_at": "2020-01-01T00:00:00+0800"})
        before = self._snapshot(self.vault, self.home, self.journal, self.hermes, self.work)
        code, checked = self._check("--hermes-state", self.hermes_state)
        self.assertEqual(code, 10, checked)
        self.assertFalse(checked["double_writer_risk"])
        code, checked = self._runner("--check", first_code, hermes_state=self.hermes_state)
        self.assertEqual(code, 10, checked)
        self.assertFalse(checked["double_writer_risk"])
        code, dry = self._runner("--dry-run", first_code, hermes_state=self.hermes_state)
        self.assertEqual(code, 10, dry)
        self.assertTrue(dry["scratch_removed"])
        self.assertEqual(self._snapshot(self.vault, self.home, self.journal, self.hermes, self.work), before)

        # P2 launcher runs core from the temp runtime release; rerun is idempotent.
        code, ran = self._runner("--run", first_code, hermes_state=self.hermes_state)
        self.assertEqual(code, 0, ran)
        self.assertEqual(ran["jobs"]["promote"]["status"], "ok")
        self.assertIn(ran["jobs"]["forget"]["status"], ("ok", "not_due"))
        self.assertTrue((self.submissions / "已处理" / "codex-20261222-010000-01.md").is_file())
        vault_after_run = self._snapshot(self.vault)
        code, again = self._runner("--run", first_code, hermes_state=self.hermes_state)
        self.assertEqual((code, again["result"]), (0, "nothing_due"), again)
        self.assertEqual(self._snapshot(self.vault), vault_after_run)

        # Candidate handoff setup: one pending daily source and one submission.
        key = self._aged_pending_daily("2026-12-01.md", "ab" * 8, UNCLASSIFIED_DAILY)
        self._submit("codex-20261222-020000-01.md", [UNCLASSIFIED_SUBMISSION])
        self._write_state({
            "processed_event_ids": [],
            "pending_daily_sources": {key: {"since": "2026-12-01T00:00:00+0800", "reason": "held"}},
        })
        self._copy_backup(self.vault, "vault")
        self._copy_backup(self.hermes, "hermes")
        self._copy_backup(self.journal, "journal")
        snapshot_before = self._snapshot(self.vault, self.hermes, self.journal)

        original_bytes = self.script.read_bytes()
        original_sha = _sha256(self.script)
        code, status = self._wiring("status", "--script", self.script)
        self.assertEqual((code, status["status"]), (0, "legacy"), status)
        code, wrong = self._wiring("apply", "--script", self.script,
                                   "--expected-sha256", "0" * 64,
                                   "--backup-dir", self.root / "backups")
        self.assertEqual(code, 2, wrong)
        self.assertIn("fingerprint mismatch", wrong["error"])
        self.assertEqual(_sha256(self.script), original_sha)

        code, applied = self._wiring("apply", "--script", self.script,
                                     "--expected-sha256", original_sha,
                                     "--backup-dir", self.root / "backups")
        self.assertEqual(code, 0, applied)
        manifest = Path(applied["manifest"])
        recorded = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(recorded["original_sha256"], original_sha)
        self.assertEqual(_sha256(self.script), recorded["wired_sha256"])
        self.assertEqual(Path(recorded["backup_path"]).read_bytes(), original_bytes)
        code, status = self._wiring("status", "--script", self.script)
        self.assertEqual((code, status["status"]), (0, "wired"), status)

        # Corrupt state stops before digest or handoff and leaves the file as is.
        vault_before_abort = self._snapshot(self.vault)
        self._write_state("{broken")
        code, aborted = self._promoter(env_extra={"HERMES_FIXTURE_DIGEST_FACT": "digest must not run"})
        self.assertEqual((code, aborted["aborted"]), (3, "state_error"), aborted)
        self.assertEqual(self.hermes_state.read_text(encoding="utf-8"), "{broken")
        self.assertEqual(self._snapshot(self.vault), vault_before_abort)
        self.assertFalse(any(self.submissions.glob("hermes-digest-*.md")))
        self.assertFalse(self.fallback.exists())

        # Restore valid state, inject a handoff failure: sources stay, then retry succeeds.
        self._write_state({
            "processed_event_ids": [],
            "pending_daily_sources": {key: {"since": "2026-12-01T00:00:00+0800", "reason": "held"}},
        })
        failed = self._run_handoff_failure()
        self.assertTrue(failed["ok"])
        self.assertEqual(failed["handoff"]["handed_off"], 0)
        self.assertEqual(len(failed["handoff"]["failures"]), 2)
        self.assertEqual({item["status"] for item in failed["candidate_statuses"]},
                         {"held_handoff_failed"})
        self.assertTrue((self.submissions / "codex-20261222-020000-01.md").exists())
        self.assertTrue((self.archive / "2026-12-01.md").exists())
        fallback_after_failure = self.fallback.read_text(encoding='utf-8') if self.fallback.exists() else ''
        self.assertNotIn(UNCLASSIFIED_SUBMISSION, fallback_after_failure)
        self.assertNotIn(UNCLASSIFIED_DAILY, fallback_after_failure)
        failed_state = json.loads(self.hermes_state.read_text(encoding="utf-8"))
        self.assertIn(key, failed_state.get("pending_daily_sources", {}))
        self.assertEqual(failed_state.get("processed_event_ids", []), [])

        code, result = self._promoter("--no-digest")
        self.assertEqual(code, 0, result)
        self.assertTrue(result["ok"])
        self.assertEqual(result["pending_daily_retried"], [key])
        self.assertEqual(result["pending_daily_closed"], [key])
        self.assertEqual(result["handoff"]["handed_off"], 2)
        self.assertEqual({item["status"] for item in result["candidate_statuses"]}, {"handoff_done"})
        self.assertTrue((self.submissions / "已处理" / "codex-20261222-020000-01.md").is_file())
        self.assertTrue((self.archive / "2026-12-01.md").exists())
        fallback = self.fallback.read_text(encoding="utf-8")
        self.assertEqual(fallback.count(UNCLASSIFIED_SUBMISSION), 1)
        self.assertEqual(fallback.count(UNCLASSIFIED_DAILY), 1)
        self.assertIn("[[Agent提交区/codex-20261222-020000-01.md]]", fallback)
        self.assertIn("[[会话归档/2026-12-01]]", fallback)
        self.assertIn("事件 `" + "ab" * 8 + "`", fallback)
        final_state = json.loads(self.hermes_state.read_text(encoding="utf-8"))
        self.assertNotIn("pending_daily_sources", final_state)
        self.assertIn("codex-20261222-020000-01", final_state["processed_event_ids"])
        self.assertIn("ab" * 8, final_state["processed_event_ids"])
        self.assertFalse((self.vault / ".lock").exists())
        journal_text = "\n".join(p.read_text(encoding="utf-8")
                                 for p in self.journal.glob("*.jsonl"))
        self.assertIn('"kind": "intent"', journal_text)
        self.assertIn('"kind": "commit"', journal_text)
        code, repeat = self._promoter("--no-digest")
        self.assertEqual(code, 0, repeat)
        fallback_again = self.fallback.read_text(encoding="utf-8")
        self.assertEqual(fallback_again.count(UNCLASSIFIED_SUBMISSION), 1)
        self.assertEqual(fallback_again.count(UNCLASSIFIED_DAILY), 1)

        # Tampering the wired script refuses rollback; restoring it restores exact bytes.
        wired_bytes = self.script.read_bytes()
        self.script.write_bytes(wired_bytes + b"\n# local edit\n")
        code, refused = self._wiring("rollback", "--manifest", manifest)
        self.assertEqual(code, 2, refused)
        self.assertIn("not the wired version", refused["error"])
        self.script.write_bytes(wired_bytes)
        code, rolled = self._wiring("rollback", "--manifest", manifest)
        self.assertEqual(code, 0, rolled)
        self.assertEqual(_sha256(self.script), original_sha)
        code, status = self._wiring("status", "--script", self.script)
        self.assertEqual((code, status["status"]), (0, "legacy"), status)

        # Full temporary rollback: restore the pre-switch vault/hermes/journal copies.
        self._restore_backup(self.root / "pre-switch" / "vault", self.vault)
        self._restore_backup(self.root / "pre-switch" / "hermes", self.hermes)
        self._restore_backup(self.root / "pre-switch" / "journal", self.journal)
        self.assertEqual(self._snapshot(self.vault, self.hermes, self.journal), snapshot_before)


    def test_p5_remaining_prework_full_chain(self):
        code, installed = self._layout("install", "--source-repo", str(REPO))
        self.assertEqual(code, 0, installed)
        core = self.runtime / "releases" / installed["release"] / "code"
        self._aged_pending_daily("2026-12-22.md", "cd" * 8,
                                 "用户偏好：默认使用简体中文回答技术问题")
        self._copy_backup(self.vault, "vault")
        self._copy_backup(self.hermes, "hermes")
        self._copy_backup(self.journal, "journal")
        snapshot_before = self._snapshot(self.vault, self.hermes, self.journal)
        self._write_state({"processed_event_ids": [], "updated_at": "2020-01-01T00:00:00+0800"})

        # 1. preflight is read-only and sees the lifecycle as due.
        before = self._snapshot(self.vault, self.home, self.journal, self.hermes, self.work)
        code, checked = self._check("--hermes-state", self.hermes_state)
        self.assertEqual(code, 10, checked)
        self.assertFalse(checked["double_writer_risk"])
        code, checked = self._runner("--check", core, hermes_state=self.hermes_state)
        self.assertEqual(code, 10, checked)
        self.assertEqual(self._snapshot(self.vault, self.home, self.journal, self.hermes, self.work), before)

        # 2. archive candidate failure injection -> core retry queue -> retry -> inbox.
        injected = self._run_archive_failure_retry(core)
        self.assertEqual(injected["first"][0], "failed")
        self.assertEqual(injected["first"][1]["queued"], 1)
        self.assertEqual(injected["retry"][0], "ok")
        self.assertEqual(injected["queue_status"], "done")
        self.assertEqual(len(list(self.submissions.glob("hermes-archive-*.md"))), 1)

        # 3. zero-resident maintenance owner runs archive-handoff/backfill/queue-digest/drift.
        code, maintenance = self._runner("--run-maintenance", core, hermes_state=self.hermes_state)
        self.assertEqual(code, 0, maintenance)
        self.assertEqual(maintenance["result"], "ok", maintenance)
        self.assertEqual({job: rec["status"] for job, rec in maintenance["jobs"].items()},
                         {job: "ok" for job in maintenance["owned_jobs"]})

        # 4. promote the handed-off candidate and verify provenance + source retention.
        archive = self.archive / "2026-12-22.md"
        archive_before = archive.read_bytes()
        code, promoted, proc = self._core_cli(
            core, "--config", str(self.config), "promote", "--apply", "--json",
        )
        self.assertEqual(code, 0, (promoted, proc.stderr))
        prefs = (self.ctx / "我的偏好摘要.md").read_text(encoding="utf-8")
        self.assertIn("用户偏好：默认使用简体中文回答技术问题", prefs)
        self.assertIn("（溯源：会话归档/2026-12-22.md）", prefs)
        self.assertEqual(archive.read_bytes(), archive_before)

        # 5. side duties: real repair/forgetter run; TDAI/OpenClaw remain unavailable.
        ui = self.ctx / "UI审美准则.md"
        duplicate = "- 重复事实：所有代理统一使用同一份模板（写入 2026-12-01｜来源：test）\n"
        ui.write_text(ui.read_text(encoding="utf-8") + duplicate + duplicate
                      + "- 临时会议纪要备忘（写入 2020-01-01｜来源：Agent提交区/x-1.md）\n",
                      encoding="utf-8", newline="\n")
        proc = self._run([
            sys.executable, SIDE_DUTIES, "--vault", self.vault, "--core", core,
            "--python", sys.executable, "--config", self.config,
            "--date", "2026-12-21", "--json",
        ])
        self.assertEqual(proc.returncode, 6, proc.stdout + proc.stderr)
        duties = json.loads(proc.stdout)
        self.assertTrue(duties["ok"])
        self.assertEqual(duties["duties"]["repair-existing"]["status"], "ok")
        self.assertEqual(duties["duties"]["forget"]["status"], "ok")
        for duty in ("tdai-sync", "openclaw-pull", "openclaw-ack", "openclaw-publish"):
            self.assertEqual(duties["duties"][duty]["status"], "unavailable", duty)
        ui_text = ui.read_text(encoding="utf-8")
        self.assertEqual(ui_text.count("重复事实：所有代理统一使用同一份模板"), 1)
        self.assertIn("临时会议纪要备忘",
                      (self.ctx / "记忆遗忘区" / "UI审美准则.md").read_text(encoding="utf-8"))
        self.assertTrue(list((self.ctx / "情境信息").glob("_repair_backup_*/*.md")))

        # 6. stop condition: Hermes ran today blocks the maintenance owner before children.
        self._write_state({"processed_event_ids": [], "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
        vault_before_stop = self._snapshot(self.vault)
        code, blocked = self._runner("--run-maintenance", core, hermes_state=self.hermes_state)
        self.assertEqual((code, blocked["result"]), (5, "blocked"), blocked)
        self.assertEqual(self._snapshot(self.vault), vault_before_stop)

        # 7. full temporary rollback restores the pre-chain vault/hermes/journal bytes.
        self._restore_backup(self.root / "pre-switch" / "vault", self.vault)
        self._restore_backup(self.root / "pre-switch" / "hermes", self.hermes)
        self._restore_backup(self.root / "pre-switch" / "journal", self.journal)
        self.assertEqual(self._snapshot(self.vault, self.hermes, self.journal), snapshot_before)


if __name__ == "__main__":
    unittest.main()
