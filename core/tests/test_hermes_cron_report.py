# -*- coding: utf-8 -*-
"""P1 fix 4: the cron report contract for a wired promoter (isolated).

The wrapper (``integrations/hermes/cron_report.py``) drives the wired
promoter with the real default arguments; OpenClaw pull/ack/publish,
repair and forgetting are fakes; nothing leaves the machine.
"""
import contextlib
import datetime as dt
import io
import json
import os
import shutil
import sys
import time
import traceback
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "core"))
sys.path.insert(0, str(REPO / "integrations" / "hermes"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cron_report  # noqa: E402
import hermes_promoter_fixture as fixture  # noqa: E402
import hermes_run_adapter as adapter  # noqa: E402
import unclassified_handoff as handoff  # noqa: E402

NORMAL_FACT = "长期配置：归档目录固定在 C:\\Users\\test-user\\ExampleVault\\50-Agent-Context。"
UNCLASSIFIED_FACT = "长期保留：跨会话里对同一对象的称呼保持一致，避免每次重新询问。"
CONFLICT_FACT = "长期规则：用户偏好不喜欢简洁回复，喜欢详细长回复。"
CONFLICT_EXISTING = "- 长期规则：用户偏好喜欢简洁回复，不喜欢详细长回复。（写入 2026-12-01｜来源：测试）"
TUESDAY = dt.date(2026, 12, 22)


class CronReportTest(unittest.TestCase):
    def setUp(self):
        self.root = fixture.make_root("p1-cron-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.env = fixture.isolated_env(self.root)
        self._env = patch.dict(os.environ, self.env)
        self._env.start()
        self.addCleanup(self._env.stop)
        self.script = fixture.install_promoter(self.root, wired=True)
        name = f"p1_cron_promoter_{id(self)}"
        self.hm = fixture.load_promoter(self.script, self.root, self.env, name)
        self.addCleanup(sys.modules.pop, name, None)
        self.hm.run_digest = lambda vault=None, limit=8, dry_run=False: {"ok": True, "fake": True}
        self.hm.SUBMISSION_DONE.mkdir(parents=True, exist_ok=True)
        self.hm.ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        self.calls = []

    # -- promoter invocations --------------------------------------------

    def _inprocess(self, args, timeout):
        self.calls.append(list(args))
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = self.hm.main(list(args))
        except Exception:  # the child process would die with a traceback
            return 1, out.getvalue(), traceback.format_exc()
        return code, out.getvalue(), ""

    def _subprocess(self):
        if fixture.layer() != "synthetic fixture":
            self.skipTest("the real default digest is a networked LLM step; covered in-process")
        env = {**os.environ, **self.env, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        call = cron_report.subprocess_promoter(sys.executable, self.script, env, self.root)

        def recorded(args, timeout):
            self.calls.append(list(args))
            return call(args, timeout)

        return recorded

    def _steps(self, promoter, **overrides):
        steps = dict(run_promoter=promoter, today=lambda: TUESDAY)
        steps.update(overrides)
        return cron_report.CronSteps(**steps)

    def _assert_clean(self, lines):
        text = "\n".join(lines)
        for fact in (NORMAL_FACT, UNCLASSIFIED_FACT, CONFLICT_FACT):
            self.assertNotIn(fact, text)
        self.assertNotIn(str(self.root), text)
        self.assertNotRegex(text, r"[A-Za-z]:\\")
        self.assertNotIn("fixture-fake-token", text)

    def _submit(self, name, lines):
        path = self.hm.SUBMISSION_DIR / name
        path.write_text("".join(f"- {line}\n" for line in lines), encoding="utf-8")
        return path

    # -- real default CLI through a child process --------------------------

    def test_idle_run_is_silent_with_real_default_arguments(self):
        code, lines = cron_report.run_cron(self._steps(self._subprocess()))
        self.assertEqual((code, lines), (0, ["[SILENT]"]))
        self.assertEqual(self.calls, [cron_report.PROMOTER_ARGS, cron_report.REPAIR_ARGS])

    def test_normal_promotion_reports_without_fact_text_or_paths(self):
        self._submit("codex-20261222-060000-01.md", [NORMAL_FACT])
        code, lines = cron_report.run_cron(self._steps(self._subprocess()))
        self.assertEqual(code, 0)
        self.assertNotEqual(lines, ["[SILENT]"])
        self.assertTrue(any("新增 1 条" in line for line in lines), lines)
        self._assert_clean(lines)

    def test_bad_state_fails_the_cron_with_a_located_diagnostic(self):
        self.hm.STATE.write_text("{broken", encoding="utf-8")
        before = self.hm.STATE.read_bytes()
        code, lines = cron_report.run_cron(self._steps(self._subprocess()))
        self.assertEqual(code, adapter.EXIT_STATE_ERROR)
        self.assertTrue(any("state 预检失败" in line for line in lines), lines)
        self.assertTrue(any("下轮自动复检" in line for line in lines), lines)
        self.assertNotIn("[SILENT]", lines)
        self.assertEqual(self.hm.STATE.read_bytes(), before)
        self.assertEqual(self.calls, [cron_report.PROMOTER_ARGS], "no repair after a failed promoter")
        self._assert_clean(lines)

    def test_parse_failure_alone_is_not_silent(self):
        broken = self.hm.ARCHIVE_DIR / "2026-12-20.md"
        broken.write_text("## 12:00:00 turn `abcdef0123456789`\n- 无结构\n", encoding="utf-8")
        code, lines = cron_report.run_cron(self._steps(self._subprocess()))
        self.assertEqual(code, 0)
        self.assertTrue(any("daily 解析失败" in line and "2026-12-20.md" in line for line in lines), lines)
        self.assertTrue(any("系统问题" in line for line in lines))
        self.assertFalse(any("需你裁决" in line for line in lines))
        self._assert_clean(lines)

    def test_missing_pending_alone_is_not_silent(self):
        self.hm.write_json(self.hm.STATE, {"processed_event_ids": [], "pending_daily_sources": {
            "会话归档/2026-12-01.md": {"reason": "held"}}})
        code, lines = cron_report.run_cron(self._steps(self._subprocess()))
        self.assertEqual(code, 0)
        self.assertTrue(any("pending daily 文件不存在" in line for line in lines), lines)
        self.assertTrue(any("下轮自动复查" in line for line in lines), lines)

    # -- in-process injections ---------------------------------------------

    def test_archive_failure_alone_is_not_silent(self):
        stuck = self._submit("codex-20261222-060100-01.md", [NORMAL_FACT])
        original = Path.replace

        def guarded(path_self, target):
            if Path(path_self) == stuck:
                raise PermissionError("in use")
            return original(path_self, target)

        with patch.object(Path, "replace", guarded):
            code, lines = cron_report.run_cron(self._steps(self._inprocess))
        self.assertEqual(code, 0)
        self.assertTrue(any("提交归档失败" in line and stuck.name in line for line in lines), lines)
        self._assert_clean(lines)

    def test_conflict_is_a_user_item_and_retries_are_not(self):
        pref = self.hm.VAULT / "50-Agent-Context" / "我的偏好摘要.md"
        pref.write_text(pref.read_text(encoding="utf-8").rstrip() + "\n" + CONFLICT_EXISTING + "\n",
                        encoding="utf-8")
        self._submit("claude-20261222-060200-01.md", [CONFLICT_FACT])
        self._submit("codex-20261222-060201-01.md", [UNCLASSIFIED_FACT])
        with patch.object(handoff, "apply_changes", side_effect=OSError("down")):
            code, lines = cron_report.run_cron(self._steps(self._inprocess))
        self.assertEqual(code, 0)
        user = [line for line in lines if "保留原值待复核" in line]
        self.assertEqual(len(user), 1)
        self.assertIn("1 条", user[0])
        self.assertTrue(any("未归类交接失败 1 条" in line for line in lines), lines)
        self.assertNotIn("需你裁决", "\n".join(lines))
        self.assertFalse(any("保留原值待复核" in line and "交接" in line for line in lines))
        self._assert_clean(lines)

    def test_promoter_crash_is_a_failure_and_leaks_nothing(self):
        self._submit("codex-20261222-060300-01.md", [NORMAL_FACT])
        boom = RuntimeError(f"failed on {NORMAL_FACT} at {self.root}")
        with patch.object(self.hm, "append_grouped", side_effect=boom):
            code, lines = cron_report.run_cron(self._steps(self._inprocess))
        self.assertEqual(code, 1)
        self.assertIn("stderr: RuntimeError", lines)
        self._assert_clean(lines)

    def test_zero_exit_with_unusable_output_is_not_success(self):
        for stdout in ("", "not json", "[1, 2]", json.dumps({"ok": False})):
            with self.subTest(stdout=stdout):
                code, lines = cron_report.run_cron(self._steps(lambda args, t, s=stdout: (0, s, "")))
                self.assertEqual(code, 1)
                self.assertNotIn("[SILENT]", lines)

    def test_auxiliary_failures_are_reported_and_monday_forget_runs(self):
        def pull_fails():
            raise ConnectionError("unreachable host 10.0.0.1")

        monday = dt.date(2026, 12, 21)
        forget_calls = []
        steps = self._steps(
            self._inprocess, pull=pull_fails,
            publish=lambda: {"ok": False, "error": "ssh to C:\\Users\\someone\\key failed"},
            forget=lambda: forget_calls.append(1) or {"ok": True, "moved_rows": 0, "tagged_rows": 0},
            today=lambda: monday,
        )
        code, lines = cron_report.run_cron(steps)
        self.assertEqual(code, 0)
        self.assertEqual(forget_calls, [1])
        self.assertTrue(any("OpenClaw 拉取失败" in line for line in lines), lines)
        self.assertTrue(any("OpenClaw 快照下发失败" in line for line in lines), lines)
        self._assert_clean(lines)

    def test_sanitize_masks_paths_and_credentials(self):
        sample = "example"
        text = cron_report.sanitize(
            f"open C:\\Users\\test-user\\secret\\x.md and /home/u/.ssh/id_rsa api_key={sample} sk-"
            + "a" * 24, limit=400)
        self.assertNotIn("test-user", text)
        self.assertNotIn("/home/u", text)
        self.assertNotIn(sample, text)
        self.assertIn("x.md", text)


if __name__ == "__main__":
    unittest.main()
