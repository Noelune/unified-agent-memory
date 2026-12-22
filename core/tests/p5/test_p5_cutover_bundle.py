# -*- coding: utf-8 -*-
"""P5: deployable bundle, DSH read-only guard, and Hermes core-owned cron entry."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import runpy
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CORE = REPO / "core"
BUNDLE_TOOL = REPO / "setup/p5_cutover.py"
CUTover_ENTRY = REPO / "integrations/hermes/cutover_entry.py"
CTX = "50-Agent-Context"
FACT = "用户偏好：默认使用简体中文回答技术问题"


class P5CutoverBundleTest(unittest.TestCase):
    def test_manual_conflict_does_not_block_safe_publish_or_ack(self):
        entry = runpy.run_path(str(CUTover_ENTRY))
        promote = {"ok": False, "exit_code": 4, "report": {"status": "partial", "data": {
            "stamped": True, "held_conflict": ["held.md"], "archived": ["closed.md"],
            "archive_failed": [], "changed": [], "new_version_held": [], "recovered": [],
        }}}
        self.assertTrue(entry["_promotion_completed"](promote))
        self.assertTrue(entry["_safe_to_ack"](self.vault, promote, [{"local": "closed.md"}]))
        self.assertFalse(entry["_safe_to_ack"](self.vault, promote, [{"local": "held.md"}]))
        promote["report"]["data"]["archive_failed"] = ["failed.md"]
        self.assertFalse(entry["_promotion_completed"](promote))

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="p5-bundle-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.vault = self.root / "vault"
        shutil.copytree(REPO / "vault-template", self.vault)
        for note in self.vault.rglob("*.md"):
            raw = note.read_bytes()
            if b"\r\n" in raw:
                note.write_bytes(raw.replace(b"\r\n", b"\n"))
        self.home = self.root / "home"; self.home.mkdir()
        self.config = self.home / ".unified-memory.yaml"
        self.config.write_text(f"vault: {self.vault}\ncatchup.mode: check\ndigest.enabled: false\n", encoding="utf-8", newline="\n")
        self.bundle = self.root / "bundle"
        self.source_repo = REPO
        plugin_files = ("index.js", "utils.js", "client-ui.js")
        if not all((REPO / "lib" / name).is_file() for name in plugin_files):
            # Python-only CI checks bundle copying; Node tests check JS behavior.
            self.source_repo = self.root / "source"
            for name in ("setup", "integrations", "core", "vault-template"):
                shutil.copytree(REPO / name, self.source_repo / name,
                                ignore=shutil.ignore_patterns("__pycache__", "tests"))
            for name in ("package.json", "dsh.plugin.json"):
                shutil.copy2(REPO / name, self.source_repo / name)
            (self.source_repo / "lib").mkdir()
            for name in plugin_files:
                (self.source_repo / "lib" / name).write_bytes(b"export {};\n")
        self.archive = self.vault / CTX / "会话归档" / "2026-12-22.md"
        self.archive.write_text(
            "# Hermes 自动会话归档\n\n## 12:00:00 turn `0123456789abcdef0123`\n"
            "### 候选长期事实 / 待整理重点\n" f"- {FACT}\n",
            encoding="utf-8", newline="\n",
        )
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
            "UNIFIED_MEMORY_INDEX_DB": str(self.root / "index.db"),
            "UNIFIED_MEMORY_STATE_DIR": str(self.root / "state"),
            "UNIFIED_MEMORY_HOOK_STATE": str(self.root / "hook"),
            "PYTHONPATH": str(REPO / "core"),
        }
        (self.root / "tmp").mkdir()

    def _run(self, argv, env_extra=None):
        proc = subprocess.run([str(a) for a in argv], capture_output=True, text=True,
                              encoding="utf-8", env={**self.env, **(env_extra or {})},
                              cwd=str(self.root), timeout=180)
        return proc

    def _bundle_install(self):
        proc = self._run([sys.executable, BUNDLE_TOOL, "install", "--bundle", self.bundle,
                          "--source-repo", self.source_repo, "--config", self.config])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def test_bundle_install_verify_preflight_and_rollback(self):
        data = self._bundle_install()
        self.assertEqual(data["core_version"], "0.4.0")
        self.assertEqual(data["plugin_version"], "0.16.0")
        self.assertEqual(data["conditions"]["dsh_catchup_mode"], "check")
        for required in ("launcher/lifecycle_runner.py", "launcher/lifecycle_check.py",
                         "hermes/cutover_entry.py"):
            self.assertTrue((self.bundle / required).is_file(), required)

        proc = self._run([sys.executable, BUNDLE_TOOL, "verify", "--bundle", self.bundle])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        verified = json.loads(proc.stdout)
        self.assertTrue(verified["ok"])
        self.assertEqual(verified["mismatches"], [])

        before = {p.name: p.read_bytes() for p in self.bundle.rglob("*") if p.is_file()}
        backup = self.root / "backup"
        shutil.copytree(self.bundle, backup)
        (self.bundle / "hermes/cutover_entry.py").write_text("tampered", encoding="utf-8")
        proc = self._run([sys.executable, BUNDLE_TOOL, "verify", "--bundle", self.bundle])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("hermes/cutover_entry.py", json.loads(proc.stdout)["mismatches"])

        proc = self._run([sys.executable, BUNDLE_TOOL, "rollback", "--bundle", self.bundle,
                          "--backup", backup])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        after = {p.name: p.read_bytes() for p in self.bundle.rglob("*") if p.is_file()}
        self.assertEqual(after, before)

        proc = self._run([sys.executable, BUNDLE_TOOL, "preflight", "--bundle", self.bundle,
                          "--vault", self.vault, "--config", self.config])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("check_exit", json.loads(proc.stdout))

        # A modified release must not pass even if its own manifest is edited too.
        release = self.bundle / "runtime" / "releases" / data["runtime"]["release"]
        inner = release / "MANIFEST.json"
        inner.write_bytes(inner.read_bytes() + b"\n")
        proc = self._run([sys.executable, BUNDLE_TOOL, "verify", "--bundle", self.bundle])
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("runtime release manifest", json.loads(proc.stdout)["mismatches"])
        inner.write_bytes(inner.read_bytes()[:-1])

        config = self.bundle / "config/memory.yaml"
        config.write_bytes(config.read_bytes() + b"\n# changed\n")
        proc = self._run([sys.executable, BUNDLE_TOOL, "verify", "--bundle", self.bundle])
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("config/memory.yaml", json.loads(proc.stdout)["mismatches"])

    def test_dsh_catchup_read_only_guard_and_invalid_value(self):
        self._bundle_install()
        core = self.bundle / "runtime"
        schedule = self.vault / CTX / "调度状态.json"
        prefs = self.vault / CTX / "我的偏好摘要.md"
        before = {p: p.read_bytes() for p in (schedule, prefs) if p.exists()}
        proc = self._run([sys.executable, "-m", "unified_memory.catchup", "--json",
                          "--vault", str(self.vault), "--config", str(self.config)],
                         {"PYTHONPATH": str(REPO / "core")})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["mode"], "read_only")
        self.assertTrue(report["promote"])
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertFalse(any(self.vault.rglob("hermes-archive-*.md")))
        proc = self._run([sys.executable, "-m", "unified_memory.catchup", "--json",
                          "--vault", self.vault, "--config", self.config],
                         {"UNIFIED_MEMORY_CATCHUP_MODE": "write"})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["mode"], "read_only")

        bad_config = self.home / "bad.yaml"
        bad_config.write_text(f"vault: {self.vault}\ncatchup.mode: nope\n", encoding="utf-8", newline="\n")
        proc = self._run([sys.executable, "-m", "unified_memory.catchup", "--json",
                          "--vault", str(self.vault), "--config", str(bad_config)],
                         {"PYTHONPATH": str(REPO / "core")})
        self.assertEqual(proc.returncode, 3)
        error_payload = json.loads(proc.stderr)
        self.assertEqual(error_payload["error"], "catchup-mode-invalid")

    def test_hermes_entry_delegates_all_canonical_writes_and_keeps_external_duties(self):
        self._bundle_install()
        schedule = self.vault / CTX / "调度状态.json"
        schedule.write_text(json.dumps({"last_drift": dt.date.today().isoformat()}), encoding="utf-8")
        legacy = self.root / "promoter.py"
        legacy.write_text("TDAI_GATEWAY_TOKEN = 'fixture'\n"
                          "def retry_pending_tdai(): return {'ok': True}\n"
                          "def _tdai_post(route, payload):\n"
                          "    from pathlib import Path\n"
                          "    from json import dumps\n"
                          "    with Path(__file__).with_name('sent.jsonl').open('a', encoding='utf-8') as f:\n"
                          "        f.write(dumps(payload) + '\\n')\n"
                          "    return {}, True\n"
                          "def main(): raise AssertionError('legacy canonical path was invoked')\n",
                          encoding="utf-8")
        cron = self.root / "cron.py"
        cron.write_text("def ensure_tdai_gateway(): return True\n", encoding="utf-8")
        pull = self.root / "pull.py"
        pull.write_text(
            "import json, sys\nfrom pathlib import Path\n"
            f"root = Path({str(self.vault / CTX / 'Agent提交区')!r})\n"
            "name = 'openclaw-20261222-000000-01.md'\n"
            "flag = Path(__file__).with_name('acked')\n"
            "if '--ack' in sys.argv:\n"
            "    assert (root / '已处理' / name).is_file() and not (root / name).exists()\n"
            "    assert json.loads(Path(sys.argv[-1]).read_text(encoding='utf-8'))['pulled'][0]['local'] == name\n"
            "    flag.touch()\n    print(json.dumps({'ok': True, 'archived': 1}))\n"
            "elif flag.exists(): print(json.dumps({'ok': True, 'pulled': []}))\n"
            "else:\n"
            "    (root / name).write_text('- 常用路径：项目目录固定在 D:/proj/demo 下\\n', encoding='utf-8')\n"
            "    print(json.dumps({'ok': True, 'pulled': [{'remote': name, 'local': name}]}))\n",
            encoding="utf-8")
        publish = self.root / "publish.py"
        publish.write_text("print('{\"ok\": true}')\n", encoding="utf-8")
        archive_writer = self.root / "archive.py"
        archive_writer.write_text("raise AssertionError('archive writer must not run here')\n", encoding="utf-8")
        wrapper = self.root / "hermes/scripts/memory-p5.py"
        wrapper.parent.mkdir(parents=True)
        proc = self._run([sys.executable, BUNDLE_TOOL, "bind", "--bundle", self.bundle, "--vault", self.vault,
                          "--wrapper", wrapper, "--python", sys.executable, "--external-python", sys.executable,
                          "--legacy-promoter", legacy, "--legacy-cron", cron, "--openclaw-pull", pull,
                          "--openclaw-publish", publish, "--archive-writer", archive_writer, "--external-sha256",
                          *(hashlib.sha256(p.read_bytes()).hexdigest() for p in (legacy, cron, pull, publish, archive_writer))])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        proc = self._run([sys.executable, wrapper, "--probe"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["mode"], "read-only-probe")
        self.assertFalse((self.root / "acked").exists())
        inbox_before = sorted((self.vault / CTX / "Agent提交区").glob("*.md"))
        good_schedule = schedule.read_bytes()
        schedule.write_bytes(b'{"last_forget": 123}')
        for flags in ([], ["--probe"]):
            denied = self._run([sys.executable, wrapper, *flags])
            self.assertEqual(denied.returncode, 1, denied.stdout + denied.stderr)
            self.assertEqual(json.loads(denied.stdout)["error"], "schedule-state-untrusted")
        self.assertEqual(schedule.read_bytes(), b'{"last_forget": 123}')
        self.assertEqual(sorted((self.vault / CTX / "Agent提交区").glob("*.md")), inbox_before)
        schedule.write_bytes(good_schedule)
        proc = self._run([sys.executable, wrapper])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["failed_canonical"], [])
        for name in ("tdai", "openclaw_pull", "openclaw_ack", "openclaw_publish"):
            self.assertTrue(report["duties"][name]["ok"], name)
        self.assertTrue((self.root / "acked").is_file())
        sent = (self.root / "sent.jsonl").read_bytes()
        self.assertIn(FACT, json.dumps([json.loads(line) for line in sent.splitlines()], ensure_ascii=False))
        # The old promoter script was never invoked; canonical content changes
        # only through core commands. Archive candidate was handed to inbox.
        handed = list((self.vault / CTX / "Agent提交区").glob("hermes-archive-*.md"))
        processed = list((self.vault / CTX / "Agent提交区" / "已处理").glob("hermes-archive-*.md"))
        self.assertEqual(len(handed) + len(processed), 1)
        all_handoff = handed + processed
        self.assertNotIn(all_handoff[0].name, [p.name for p in inbox_before])
        prefs = (self.vault / CTX / "我的偏好摘要.md").read_text(encoding="utf-8")
        self.assertIn(FACT, prefs)
        self.assertIn("（溯源：会话归档/2026-12-22.md）", prefs)
        # No duplicate write on a second pass.
        proc2 = self._run([sys.executable, wrapper])
        self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
        handed2 = list((self.vault / CTX / "Agent提交区").glob("hermes-archive-*.md"))
        processed2 = list((self.vault / CTX / "Agent提交区" / "已处理").glob("hermes-archive-*.md"))
        self.assertEqual(len(handed2) + len(processed2), 1)
        self.assertEqual((self.vault / CTX / "我的偏好摘要.md").read_text(encoding="utf-8").count(FACT), 1)
        self.assertEqual((self.root / "sent.jsonl").read_bytes(), sent)
        legacy.write_bytes(legacy.read_bytes() + b"\n# changed")
        denied = self._run([sys.executable, wrapper])
        self.assertEqual(denied.returncode, 1, denied.stdout + denied.stderr)
        self.assertEqual(json.loads(denied.stdout)["error"], "external-script-fingerprint-changed")


if __name__ == "__main__":
    unittest.main()
