# -*- coding: utf-8 -*-
"""P2: the independent lifecycle launcher (setup/lifecycle_runner.py).

Everything runs on a temporary vault with HOME, journal and index redirected
into the test root; no task is registered and nothing outside the root is
written.  ``fixtures/fake_core`` stands in for core where a test needs a slow,
failing, crashing or secret-printing child.
"""
import contextlib
import datetime as dt
import io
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
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
RUNNER = REPO / "setup" / "lifecycle_runner.py"
REAL_CORE = REPO / "core"
FAKE_CORE = Path(__file__).resolve().parent / "fixtures" / "fake_core"
SUBMISSION = (
    "- 用户偏好：默认使用简体中文回答技术问题\n"
    "- 常用路径：项目目录固定在 D:\\proj\\demo 下\n"
)

sys.path.insert(0, str(RUNNER.parent))
import lifecycle_runner as runner  # noqa: E402


def _alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True,
                             text=True, errors="replace").stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class RunnerHarness(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="p2-runner-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.vault = self.root / "vault"
        shutil.copytree(REPO / "vault-template", self.vault)
        self.home = self.root / "home"
        self.workdir = self.root / "work"
        self.logs = self.root / "logs"
        self.home.mkdir()
        self.workdir.mkdir()
        self.config = self.home / ".unified-memory.yaml"
        self.config.write_text(f"vault: {self.vault}\n", encoding="utf-8")
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("UNIFIED_MEMORY_")},
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "UNIFIED_MEMORY_JOURNAL_DIR": str(self.home / "journal"),
            "UNIFIED_MEMORY_INDEX_DB": str(self.home / "index.db"),
            "PYTHONIOENCODING": "utf-8",
        }
        self.ctx = self.vault / "50-Agent-Context"

    # -- helpers ---------------------------------------------------------
    def argv(self, mode, *extra, core=REAL_CORE, timeout="120", lock_timeout="5", config=None,
             python=sys.executable):
        return [sys.executable, str(RUNNER), mode, "--python", str(python), "--core", str(core),
                "--vault", str(self.vault), "--config", str(config or self.config),
                "--workdir", str(self.workdir), "--log-dir", str(self.logs),
                "--timeout", timeout, "--lock-timeout", lock_timeout, *extra]

    def run_runner(self, mode, *extra, **kw):
        proc = subprocess.run(self.argv(mode, *extra, **kw), capture_output=True, text=True,
                              encoding="utf-8", env=self.env, cwd=str(self.workdir), timeout=240)
        out = json.loads(proc.stdout) if proc.stdout.strip() else {}
        return proc.returncode, out, proc

    def fake_mode(self, **mode):
        (self.root / "fake_mode.json").write_text(json.dumps(mode), encoding="utf-8")

    def fake_calls(self) -> int:
        path = self.root / "fake_calls.log"
        return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0

    def snapshot(self, base=None):
        base = base or self.root
        return {str(p.relative_to(base)): p.read_bytes() for p in base.rglob("*") if p.is_file()}

    def submit(self, text=SUBMISSION, name="codex-20261222-010000-01.md"):
        (self.ctx / "Agent提交区" / name).write_text(text, encoding="utf-8")

    def stamp(self, **days):
        (self.ctx / "调度状态.json").write_text(json.dumps(days), encoding="utf-8")

    def state(self):
        return json.loads((self.logs / runner.STATE_NAME).read_text(encoding="utf-8"))

    def seed_state(self, state: dict):
        self.logs.mkdir(exist_ok=True)
        (self.logs / runner.STATE_NAME).write_text(json.dumps(state), encoding="utf-8")

    def log_text(self):
        return (self.logs / runner.LOG_NAME).read_text(encoding="utf-8")

    def calls(self) -> list:
        path = self.root / "fake_calls.log"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [line.split()[0] for line in lines]

    def fake_stamps(self) -> dict:
        path = self.root / "fake_stamps.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def age_last_attempt(self, job, hours):
        state = self.state()
        moment = dt.datetime.fromisoformat(state["attempts"][job]["last_at"])
        state["attempts"][job]["last_at"] = (moment - dt.timedelta(hours=hours)).isoformat(timespec="seconds")
        (self.logs / runner.STATE_NAME).write_text(json.dumps(state), encoding="utf-8")


def _record(**fields) -> dict:
    """A valid attempt record; tests override one field to make it invalid."""
    rec = {"period": dt.date.today().isoformat(), "count": 1,
           "last_at": (dt.datetime.now() - dt.timedelta(hours=1)).isoformat(timespec="seconds"),
           "last_ok": False, "last_status": "failed"}
    rec.update(fields)
    return rec


class CheckAndDryRunTest(RunnerHarness):
    def test_normal_check_writes_nothing(self):
        before = self.snapshot()
        code, out, _ = self.run_runner("--check")
        self.assertEqual(out['source'], 'lifecycle_once')
        self.assertNotIn('nextDueAt', out)
        self.assertEqual(code, runner.EXIT_DUE)
        self.assertTrue(out["check"]["promote"])
        self.assertTrue(out["heartbeat_stale"], "no run has ever happened")
        self.assertEqual(self.snapshot(), before, "--check must not write (logs/state included)")
        self.assertFalse(self.logs.exists())

    def test_overdue_and_consecutive_misses_are_reported(self):
        today = dt.date.today()
        self.stamp(last_promote=(today - dt.timedelta(days=3)).isoformat(),
                   last_forget=today.isoformat())
        code, out, _ = self.run_runner("--check")
        self.assertEqual(code, runner.EXIT_DUE)
        self.assertEqual(out["days_since_promote"], 3)
        self.assertEqual(out["missed_promote_days"], 2)
        self.assertEqual(out["missed_promote"], dt.datetime.now().hour >= runner.PROMOTE_HOUR)

    def test_dry_run_previews_on_a_scratch_copy_and_writes_nothing(self):
        self.submit()
        (self.ctx / "会话归档" / "2026-12-22.md").write_text("private session text\n", encoding="utf-8")
        before = self.snapshot()
        code, out, _ = self.run_runner("--dry-run")
        self.assertEqual(code, runner.EXIT_DUE, out)
        self.assertEqual(out["preview"]["promote"]["pending"], 2)
        self.assertEqual(out["preview"]["promote"]["sources"], 1)
        self.assertTrue(out["scratch_removed"])
        self.assertIn("会话归档", out["excluded_from_copy"])
        self.assertEqual(self.snapshot(), before, "dry-run must not write vault/state/journal/index/logs")

    def test_dsh_downgraded_catchup_check_is_read_only(self):
        # A downgraded dsh pass runs exactly `catchup --check --json`; with the
        # launcher's whitelisted env it must leave every byte in place.
        self.submit()
        before = self.snapshot()
        args = runner.build_parser().parse_args(self.argv("--check")[2:])
        with mock.patch.dict(os.environ, self.env, clear=True):
            paths, problems = runner.resolve_paths(args)
            self.assertEqual(problems, [])
            code, report = runner.run_check(sys.executable, self.vault, self.workdir, 60,
                                            core=REAL_CORE, env=runner.child_env(paths))
        self.assertEqual(code, runner.EXIT_DUE)
        self.assertEqual(self.snapshot(), before)

    def test_bad_paths_are_untrusted(self):
        code, out, _ = self.run_runner("--check", config=self.root / "elsewhere.yaml")
        self.assertEqual(code, runner.EXIT_UNTRUSTED)
        self.assertIn("--config does not exist", out["problems"])
        code, out, _ = self.run_runner("--check", python=self.root / "missing-python.exe")
        self.assertEqual(code, runner.EXIT_UNTRUSTED)
        code, out, _ = self.run_runner("--run", "--log-dir", str(self.ctx / "logs"))
        self.assertEqual(code, runner.EXIT_UNTRUSTED)
        self.assertFalse((self.ctx / "logs").exists(), "a log dir inside the vault is refused, not created")


class RunTest(RunnerHarness):
    def test_run_while_hermes_is_stopped_then_rerun_is_idempotent(self):
        today = dt.date.today()
        self.stamp(last_promote=(today - dt.timedelta(days=3)).isoformat(),
                   last_forget=today.isoformat())
        self.submit()
        hermes_state = self.root / "hermes_state.json"
        hermes_state.write_text(json.dumps({"updated_at": "2026-12-01T03:02:59+08:00"}), encoding="utf-8")
        code, out, _ = self.run_runner("--run", "--hermes-state", str(hermes_state))
        self.assertEqual(code, runner.EXIT_OK, out)
        self.assertEqual(out["jobs"], {"promote": {"status": "ok"}, "forget": {"status": "not_due"}},
                         "three missed days collapse into one catch-up")
        stamps = json.loads((self.ctx / "调度状态.json").read_text(encoding="utf-8"))
        self.assertEqual(stamps["last_promote"], today.isoformat())
        self.assertIn("默认使用简体中文", (self.ctx / "我的偏好摘要.md").read_text(encoding="utf-8"))
        self.assertTrue((self.ctx / "Agent提交区" / "已处理" / "codex-20261222-010000-01.md").exists())
        self.assertEqual(self.state()["attempts"]["promote"]["count"], 1)

        vault_after = self.snapshot(self.vault)
        code, out, _ = self.run_runner("--run", "--hermes-state", str(hermes_state))
        self.assertEqual((code, out["result"]), (runner.EXIT_OK, "nothing_due"))
        self.assertEqual(self.snapshot(self.vault), vault_after, "a rerun must not touch the vault")
        code, out, _ = self.run_runner("--check")
        self.assertEqual(code, runner.EXIT_OK)
        self.assertFalse(out["heartbeat_stale"])
        self.assertFalse(out["healthy_stale"])

    def test_fresh_vault_runs_both_jobs_through_their_own_entries(self):
        self.submit()
        code, out, _ = self.run_runner("--run")
        self.assertEqual((code, out["result"]), (runner.EXIT_OK, "ok"), out)
        self.assertEqual(out["jobs"], {"promote": {"status": "ok"}, "forget": {"status": "ok"}})
        self.assertEqual(out["non_goals"], ["backfill", "queue_digest", "drift_verify"])
        self.assertEqual(out["runner_io"], {"log_writable": True, "state_writable": True})
        today = dt.date.today().isoformat()
        stamps = json.loads((self.ctx / "调度状态.json").read_text(encoding="utf-8"))
        self.assertEqual((stamps["last_promote"], stamps["last_forget"][:10]), (today, today))
        attempts = self.state()["attempts"]
        self.assertEqual({job: (rec["count"], rec["last_ok"]) for job, rec in attempts.items()},
                         {"promote": (1, True), "forget": (1, True)})
        children = [json.loads(line) for line in self.log_text().splitlines()
                    if '"event": "child"' in line]
        self.assertEqual([c["job"] for c in children], ["promote", "forget"])

    def test_hermes_ran_today_blocks_the_second_writer(self):
        self.fake_mode(promote="ok")
        hermes_state = self.root / "hermes_state.json"
        hermes_state.write_text(json.dumps({"updated_at": dt.datetime.now().isoformat()}), encoding="utf-8")
        code, out, _ = self.run_runner("--run", "--hermes-state", str(hermes_state), core=FAKE_CORE)
        self.assertEqual((code, out["result"]), (runner.EXIT_BLOCKED, "blocked"))
        self.assertEqual(self.fake_calls(), 0)

    def test_single_instance_and_lock_timeout(self):
        self.fake_mode(promote="sleep", sleep=6)
        first = subprocess.Popen(self.argv("--run", core=FAKE_CORE), stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, env=self.env, cwd=str(self.workdir))
        self.addCleanup(lambda: first.poll() is None and first.kill())
        deadline = time.time() + 60
        while not (self.root / "fake_promote.pid").exists():
            self.assertLess(time.time(), deadline, "first run never started its child")
            time.sleep(0.1)
        code, out, _ = self.run_runner("--run", core=FAKE_CORE, lock_timeout="1")
        self.assertEqual((code, out["result"]), (runner.EXIT_LOCKED, "locked"))
        first.communicate(timeout=120)
        self.assertEqual(first.returncode, runner.EXIT_OK)
        self.assertEqual(self.fake_calls(), 1, "never two catch-ups at once")
        self.assertIn('"lock_timeout"', self.log_text())

    def test_child_timeout_kills_the_tree_and_consumes_the_attempt(self):
        self.fake_mode(promote="sleep", sleep=120)
        started = time.time()
        code, out, _ = self.run_runner("--run", core=FAKE_CORE, timeout="3")
        self.assertEqual((code, out["result"]), (runner.EXIT_TIMEOUT, "timeout"))
        self.assertLess(time.time() - started, 90)
        pid = int((self.root / "fake_promote.pid").read_text(encoding="utf-8"))
        deadline = time.time() + 15
        while _alive(pid) and time.time() < deadline:
            time.sleep(0.2)
        self.assertFalse(_alive(pid), "the timed-out child must be killed")
        state = self.state()
        self.assertEqual(state["consecutive_failures"], 1)
        self.assertEqual(state["attempts"]["promote"]["count"], 1)
        self.assertIs(state["attempts"]["promote"]["last_ok"], False)

    def test_failure_exit_codes(self):
        for mode, detail in (("fail", "exited 1"), ("crash", "exited 1"), ("nostamp", "did not advance")):
            with self.subTest(mode=mode):
                shutil.rmtree(self.logs, ignore_errors=True)
                self.fake_mode(promote=mode)
                code, out, _ = self.run_runner("--run", core=FAKE_CORE)
                self.assertEqual((code, out["result"]), (runner.EXIT_FAILED, "failed"))
                self.assertIn(detail, out["jobs"]["promote"]["detail"])

    def test_failure_consumes_the_catch_up_and_budget_caps_retries(self):
        self.fake_mode(promote="fail")
        self.assertEqual(self.run_runner("--run", core=FAKE_CORE)[0], runner.EXIT_FAILED)
        code, out, _ = self.run_runner("--run", core=FAKE_CORE)
        self.assertEqual((code, out["result"]), (runner.EXIT_CAPPED, "capped"))
        self.assertIn("backoff", out["jobs"]["promote"]["detail"])
        self.age_last_attempt("promote", hours=1)
        self.assertEqual(self.run_runner("--run", core=FAKE_CORE)[0], runner.EXIT_FAILED)
        self.age_last_attempt("promote", hours=1)
        code, out, _ = self.run_runner("--run", core=FAKE_CORE)
        self.assertEqual(code, runner.EXIT_CAPPED)
        self.assertIn("2 attempts", out["jobs"]["promote"]["detail"])
        self.assertEqual(self.fake_calls(), 2, "one scheduled run plus one catch-up, no more")
        self.fake_mode(promote="ok")
        code, out, _ = self.run_runner("--run", "--manual", core=FAKE_CORE)
        self.assertEqual(code, runner.EXIT_OK, "an operator can still run by hand")
        self.assertEqual(self.state()["consecutive_failures"], 0)

    def test_log_is_sanitized(self):
        self.fake_mode(promote="secret")
        code, out, proc = self.run_runner("--run", core=FAKE_CORE)
        self.assertEqual(code, runner.EXIT_OK, out)
        text = self.log_text()
        for leaked in ("abcdefghijklmnop123456", "sk-THISISAFAKEKEY", "AAAAfake"):
            self.assertNotIn(leaked, text)
            self.assertNotIn(leaked, proc.stdout)
        self.assertIn("<REDACTED", text)
        for line in text.splitlines():
            json.loads(line)


class StateValidationTest(RunnerHarness):
    """An untrusted runner state stops --run before any child, and stays as it is."""

    def assert_fails_closed(self, raw: bytes, expect: str):
        self.fake_mode(promote="ok", forget="ok", forget_due=True)
        self.logs.mkdir(exist_ok=True)
        path = self.logs / runner.STATE_NAME
        path.write_bytes(raw)
        code, out, _ = self.run_runner("--run", core=FAKE_CORE)
        self.assertEqual(code, runner.EXIT_RUNNER_STATE, out)
        self.assertEqual(out["result"], "state_error")
        self.assertTrue(any(expect in p for p in out["error"]["problems"]), out["error"])
        self.assertEqual(path.read_bytes(), raw, "the state file must be left byte for byte")
        self.assertEqual(sorted(p.name for p in self.logs.glob(f"{runner.STATE_NAME}*")),
                         [runner.STATE_NAME], "no rename, no reset copy")
        self.assertEqual(self.calls(), [], "no child may start")
        self.assertEqual(self.fake_stamps(), {}, "nothing was promoted or forgotten")
        self.assertIn("state_untrusted", self.log_text())

    def state_bytes(self, **attempts) -> bytes:
        return json.dumps({"version": 1, "attempts": attempts}).encode("utf-8")

    def test_bad_json(self):
        self.assert_fails_closed(b"{torn", "not valid JSON")

    def test_attempts_is_a_list(self):
        self.assert_fails_closed(json.dumps({"version": 1, "attempts": []}).encode(),
                                 "attempts must be an object")

    def test_job_record_is_not_an_object(self):
        self.assert_fails_closed(self.state_bytes(promote="spent"), "attempts.promote must be an object")

    def test_count_has_a_bad_type(self):
        for bad in ("1", True, -1, 1.5, None):
            with self.subTest(count=bad):
                self.assert_fails_closed(self.state_bytes(forget=_record(count=bad)),
                                         "attempts.forget.count")

    def test_last_at_has_an_offset_or_a_bad_format(self):
        for bad, expect in (("2026-12-22T03:00:00+08:00", "without a UTC offset"),
                            ("2026-12-22T03:00:00Z", "without a UTC offset"),
                            ("yesterday", "not an ISO timestamp"), (1766372400, "ISO timestamp string")):
            with self.subTest(last_at=bad):
                self.assert_fails_closed(self.state_bytes(promote=_record(last_at=bad)), expect)

    def test_other_fields_are_checked_too(self):
        now = dt.datetime.now().isoformat(timespec="seconds")
        cases = (
            ({"version": 1, "attempts": {"promote": _record(period="today")}}, "period"),
            ({"version": 1, "attempts": {"promote": _record(last_ok="false")}}, "last_ok"),
            ({"version": 1, "attempts": {"promote": _record(last_status="done")}}, "last_status"),
            ({"version": 1, "attempts": {"promote": {"period": "2026-12-22", "count": 1}}}, "exactly the keys"),
            ({"version": 1, "attempts": {"mystery": _record()}}, "unknown job"),
            ({"version": 1, "heartbeat_at": "2026-12-22 03:00 CST"}, "heartbeat_at"),
            ({"version": 1, "last_finished_at": now + "+00:00"}, "last_finished_at"),
            ({"version": 1, "consecutive_failures": "3"}, "consecutive_failures"),
            ({"version": 1, "last_exit_code": 99}, "last_exit_code"),
            ({"version": 1, "last_result": "great"}, "last_result"),
            ({"attempts": {}}, "version"),
            ([], "not a JSON object"),
        )
        for state, expect in cases:
            with self.subTest(expect=expect):
                self.assert_fails_closed(json.dumps(state).encode("utf-8"), expect)

    def test_check_and_dry_run_report_untrusted_state_without_writing(self):
        self.fake_mode(promote="ok")
        self.seed_state({"version": 1, "attempts": []})
        before = self.snapshot()
        for mode in ("--check", "--dry-run"):
            with self.subTest(mode=mode):
                code, out, _ = self.run_runner(mode, core=FAKE_CORE)
                self.assertEqual(code, runner.EXIT_RUNNER_STATE, out)
                self.assertIn("attempts must be an object", out["runner_state_problems"])
        self.assertEqual(self.snapshot(), before)

    def test_untrusted_state_outranks_an_untrusted_check_report(self):
        bad_state = json.dumps({"version": 1, "attempts": []}).encode("utf-8")
        reports = {
            "malformed check JSON": '{"promote": false, "forget":',
            "promote is a string": json.dumps({"promote": "false", "forget": False, "anchor": "2026-12-21",
                                               "last_promote": None, "last_forget": None}),
        }
        for name, raw in reports.items():
            with self.subTest(report=name):
                shutil.rmtree(self.logs, ignore_errors=True)
                self.fake_mode(check_raw=raw, promote="ok", forget="ok", forget_due=True)
                self.logs.mkdir()
                (self.logs / runner.STATE_NAME).write_bytes(bad_state)
                before = self.snapshot()
                for mode in ("--check", "--dry-run", "--print-task-xml"):
                    code, out, _ = self.run_runner(mode, core=FAKE_CORE)
                    self.assertEqual(code, runner.EXIT_RUNNER_STATE, (mode, out))
                    self.assertIn("attempts must be an object", out["runner_state_problems"])
                    if mode != "--print-task-xml":
                        self.assertEqual(out["check_exit_code"], runner.EXIT_UNTRUSTED)
                        self.assertIn("catchup --check", out["check"]["error"], "check diagnosis kept")
                    self.assertEqual(self.snapshot(), before, f"{mode} must not write anything")
                code, out, _ = self.run_runner("--run", core=FAKE_CORE)
                self.assertEqual((code, out["result"]), (runner.EXIT_RUNNER_STATE, "state_error"), out)
                self.assertEqual(self.calls(), [], "no promote/forget child may start")
                self.assertEqual(self.fake_stamps(), {})
                self.assertEqual((self.logs / runner.STATE_NAME).read_bytes(), bad_state)
                self.assertEqual(sorted(p.name for p in self.logs.glob(f"{runner.STATE_NAME}*")),
                                 [runner.STATE_NAME])
                self.assertEqual(self.snapshot(self.vault), {k[len("vault") + 1:]: v for k, v in before.items()
                                                             if k.startswith("vault" + os.sep)})

    def test_valid_state_from_a_previous_run_is_accepted(self):
        self.fake_mode(promote="fail")
        self.run_runner("--run", core=FAKE_CORE)
        self.assertEqual(runner.validate_state(self.state()), [])
        self.age_last_attempt("promote", hours=1)
        self.fake_mode(promote="ok")
        code, out, _ = self.run_runner("--run", core=FAKE_CORE)
        self.assertEqual(code, runner.EXIT_OK, out)
        self.assertEqual(runner.validate_state(self.state()), [])


class RunnerIOTest(RunnerHarness):
    """The runner's own log/state being unwritable is exit 7, never a success."""

    def test_state_not_writable_means_no_child(self):
        self.fake_mode(promote="ok", forget="ok", forget_due=True)
        self.logs.mkdir()
        (self.logs / (runner.STATE_NAME + ".tmp")).mkdir()   # write_state cannot create its tmp file
        code, out, _ = self.run_runner("--run", core=FAKE_CORE)
        self.assertEqual(code, runner.EXIT_RUNNER_STATE, out)
        self.assertEqual(out["runner_io"], {"log_writable": True, "state_writable": False})
        self.assertEqual(out["jobs"]["promote"]["status"], "not_started")
        self.assertNotIn("forget", out["jobs"], "later jobs are not attempted either")
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.logs / runner.STATE_NAME).exists())

    def test_log_not_writable_means_no_child(self):
        self.fake_mode(promote="ok")
        self.logs.mkdir()
        (self.logs / runner.LOG_NAME).mkdir()
        code, out, _ = self.run_runner("--run", core=FAKE_CORE)
        self.assertEqual(code, runner.EXIT_RUNNER_STATE, out)
        self.assertEqual((out["result"], out["error"]["kind"]), ("runner_io_error", "log_unwritable"))
        self.assertIs(out["runner_io"]["log_writable"], False)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.logs / runner.STATE_NAME).exists())


class PerJobTest(RunnerHarness):
    """promote and forget each get their own budget, child and post-run check."""

    def test_spent_forget_budget_does_not_block_promote(self):
        self.fake_mode(promote="ok", forget="ok", forget_due=True)
        forget = _record(count=runner.MAX_ATTEMPTS)
        self.seed_state({"version": 1, "attempts": {"forget": forget}})
        code, out, _ = self.run_runner("--run", core=FAKE_CORE)
        self.assertEqual((code, out["result"]), (runner.EXIT_CAPPED, "partial"), out)
        self.assertEqual(out["jobs"]["promote"], {"status": "ok"})
        self.assertEqual(out["jobs"]["forget"]["status"], "capped")
        self.assertEqual(self.calls(), ["promote"])
        self.assertEqual(self.fake_stamps().get("last_promote"), dt.date.today().isoformat())
        self.assertNotIn("last_forget", self.fake_stamps())
        attempts = self.state()["attempts"]
        self.assertEqual((attempts["promote"]["count"], attempts["promote"]["last_ok"]), (1, True))
        self.assertEqual(attempts["forget"], forget, "the capped job's record is untouched")

    def test_failed_job_does_not_stop_the_other_and_each_is_recorded(self):
        for bad, good in (("promote", "forget"), ("forget", "promote")):
            with self.subTest(failing=bad):
                for leftover in ("fake_calls.log", "fake_stamps.json"):
                    (self.root / leftover).unlink(missing_ok=True)
                shutil.rmtree(self.logs, ignore_errors=True)
                self.fake_mode(**{bad: "fail", good: "ok"}, forget_due=True)
                code, out, _ = self.run_runner("--run", core=FAKE_CORE)
                self.assertEqual((code, out["result"]), (runner.EXIT_FAILED, "partial"), out)
                self.assertEqual(out["jobs"][bad]["status"], "failed")
                self.assertIn("exited 1", out["jobs"][bad]["detail"])
                self.assertEqual(out["jobs"][good], {"status": "ok"})
                self.assertEqual(self.calls(), ["promote", "forget"])
                self.assertEqual(set(self.fake_stamps()), {f"last_{good}"})
                state = self.state()
                self.assertEqual({job: (rec["count"], rec["last_ok"], rec["last_status"])
                                  for job, rec in state["attempts"].items()},
                                 {bad: (1, False, "failed"), good: (1, True, "ok")})
                self.assertEqual((state["last_result"], state["last_exit_code"]), ("partial", 1))
                self.assertEqual(state["consecutive_failures"], 1)
                self.assertNotIn("last_success_at", state)

    def test_timeout_of_one_job_does_not_stop_the_other(self):
        self.fake_mode(promote="sleep", sleep=120, forget="ok", forget_due=True)
        code, out, _ = self.run_runner("--run", core=FAKE_CORE, timeout="3")
        self.assertEqual((code, out["result"]), (runner.EXIT_TIMEOUT, "partial"), out)
        self.assertEqual(out["jobs"]["promote"]["status"], "timeout")
        self.assertEqual(out["jobs"]["forget"], {"status": "ok"})
        self.assertEqual(self.state()["attempts"]["promote"]["last_status"], "timeout")

    def test_retry_cap_is_per_job(self):
        self.fake_mode(promote="fail")
        for _ in range(runner.MAX_ATTEMPTS):
            self.assertEqual(self.run_runner("--run", core=FAKE_CORE)[0], runner.EXIT_FAILED)
            self.age_last_attempt("promote", hours=1)
        self.fake_mode(promote="fail", forget="ok", forget_due=True)
        code, out, _ = self.run_runner("--run", core=FAKE_CORE)
        self.assertEqual((code, out["result"]), (runner.EXIT_CAPPED, "partial"), out)
        self.assertIn(f"{runner.MAX_ATTEMPTS} attempts", out["jobs"]["promote"]["detail"])
        self.assertEqual(out["jobs"]["forget"], {"status": "ok"})
        self.assertEqual(self.calls(), ["promote", "promote", "forget"])
        attempts = self.state()["attempts"]
        self.assertEqual((attempts["promote"]["count"], attempts["forget"]["count"]),
                         (runner.MAX_ATTEMPTS, 1))


class TaskXmlCliTest(RunnerHarness):
    """The bytes the real CLI writes are what Task Scheduler would import."""

    def xml_argv(self, **kw):
        return self.argv("--print-task-xml", timeout="1800", lock_timeout="60", **kw)

    def test_stdout_bytes_parse_as_declared(self):
        proc = subprocess.run(self.xml_argv(), capture_output=True, env=self.env,
                              cwd=str(self.workdir), timeout=60)
        self.assertEqual(proc.returncode, runner.EXIT_OK, proc.stderr)
        raw = proc.stdout
        self.assertEqual(raw[:2], b"\xff\xfe", "UTF-16 LE byte order mark")
        declaration = raw.decode("utf-16").splitlines()[0]
        self.assertEqual(declaration, '<?xml version="1.0" encoding="UTF-16"?>')
        tree = ET.fromstring(raw)   # the parser gets the raw bytes, nothing re-encoded
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        settings = tree.find("t:Settings", ns)
        self.assertEqual(settings.find("t:MultipleInstancesPolicy", ns).text, "IgnoreNew")
        self.assertEqual(settings.find("t:StartWhenAvailable", ns).text, "true")
        self.assertEqual(settings.find("t:WakeToRun", ns).text, "false")
        self.assertEqual(settings.find("t:ExecutionTimeLimit", ns).text, "PT72M")
        self.assertEqual(tree.find("t:Principals/t:Principal/t:LogonType", ns).text, "InteractiveToken")
        args = tree.find("t:Actions/t:Exec/t:Arguments", ns).text
        self.assertIn("--run", args)
        self.assertIn(str(self.vault.resolve()), args)
        description = tree.find("t:RegistrationInfo/t:Description", ns).text
        for text in (args, description):
            self.assertNotRegex(text, r"(?i)password|token|api[_-]?key|secret")
        self.assertFalse(self.logs.exists(), "printing the draft writes nothing")

    def test_invalid_paths_never_print_a_task(self):
        cases = {"config": self.xml_argv(config=self.root / "elsewhere.yaml"),
                 "python": self.xml_argv(python=self.root / "missing-python.exe"),
                 "hermes": self.xml_argv() + ["--hermes-state", str(self.root / "missing.json")],
                 "log in vault": self.xml_argv() + ["--log-dir", str(self.ctx / "logs")]}
        for name, argv in cases.items():
            with self.subTest(case=name):
                proc = subprocess.run(argv, capture_output=True, env=self.env,
                                      cwd=str(self.workdir), timeout=60)
                self.assertEqual(proc.returncode, runner.EXIT_UNTRUSTED)
                self.assertNotIn(b"<Task", proc.stdout)
                self.assertNotIn("<Task".encode("utf-16-le"), proc.stdout)
                out = json.loads(proc.stdout.decode("utf-8"))
                self.assertEqual(out["mode"], "print-task-xml")
                self.assertTrue(out["problems"])
        self.assertFalse((self.ctx / "logs").exists())

    def test_in_process_writes_bytes_and_spawns_nothing(self):
        boom = mock.Mock(side_effect=AssertionError("must not spawn anything"))
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(subprocess, "run", boom), mock.patch.object(subprocess, "Popen", boom), \
                mock.patch.object(sys, "stdout", stdout):
            code = runner.main(self.xml_argv()[2:])
            stdout.flush()
        self.assertEqual(code, runner.EXIT_OK)
        raw = stdout.buffer.getvalue()
        self.assertTrue(raw.startswith(b"\xff\xfe"))
        ET.fromstring(raw)


class UnitTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="p2-runner-unit-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_sanitize_patterns(self):
        token_sample = "demo"
        password_sample = "demo-pass"
        raw = (f"token={token_sample} password: {password_sample} Bearer eyJabc.def "
               "https://user:pass@example.com sk-abcdefghijklmnopqrstu ghp_" + "a" * 30 +
               " AKIA" + "B" * 16 + " -----BEGIN RSA PRIVATE KEY-----\nxx\n-----END RSA PRIVATE KEY-----")
        out = runner.sanitize(raw)
        for leaked in (token_sample, password_sample, "user:pass", "sk-abcdefghij", "ghp_aaaa",
                       "AKIABBBB", "\nxx\n"):
            self.assertNotIn(leaked, out)
        self.assertTrue(runner.sanitize("x" * 100, cap=10).endswith("x" * 10))

    def test_log_rotation_and_retention(self):
        log = runner.RunLog(self.dir, max_bytes=400, keep=3, retention_days=30)
        for i in range(40):
            log.write({"event": "tick", "i": i, "pad": "y" * 50})
        names = sorted(p.name for p in self.dir.iterdir())
        self.assertEqual(names, [runner.LOG_NAME] + [f"{runner.LOG_NAME}.{i}" for i in (1, 2, 3)])
        self.assertLessEqual((self.dir / runner.LOG_NAME).stat().st_size, 400)
        old = self.dir / f"{runner.LOG_NAME}.3"
        stale = time.time() - 31 * 86400
        os.utime(old, (stale, stale))
        self.assertEqual(log.prune(), [old.name])
        self.assertTrue((self.dir / runner.LOG_NAME).exists(), "the live log is never pruned")

    def test_attempt_policy_is_per_job(self):
        now = dt.datetime(2026, 12, 22, 9, 0)
        state: dict = {"version": runner.STATE_VERSION}
        self.assertEqual(runner.job_allowed(state, "promote", "2026-12-22", now), (True, ""))
        runner.record_attempt(state, "promote", "2026-12-22", now)
        runner.settle_attempt(state, "promote", "failed")
        self.assertEqual(runner.validate_state(state), [])
        ok, why = runner.job_allowed(state, "promote", "2026-12-22", now + dt.timedelta(minutes=5))
        self.assertFalse(ok)
        self.assertIn("backoff", why)
        later = now + dt.timedelta(hours=2)
        self.assertTrue(runner.job_allowed(state, "promote", "2026-12-22", later)[0])
        runner.record_attempt(state, "promote", "2026-12-22", later)
        runner.settle_attempt(state, "promote", "ok")
        self.assertFalse(runner.job_allowed(state, "promote", "2026-12-22", later + dt.timedelta(hours=2))[0])
        self.assertTrue(runner.job_allowed(state, "forget", "2026-12-21", later)[0],
                        "an exhausted promote budget says nothing about forget")
        self.assertTrue(runner.job_allowed(state, "promote", "2026-12-23", later)[0], "a new period")
        self.assertEqual(runner.job_allowed(state, "promote", "2026-12-22", later, manual=True),
                         (True, "manual"))
        runner.record_attempt(state, "promote", "2026-12-23", later)
        self.assertEqual(state["attempts"]["promote"]["count"], 1, "a new period starts a new count")
        self.assertEqual(runner.validate_state(state), [])

    def test_aggregate_picks_the_most_severe_outcome(self):
        cases = (
            ({"promote": "ok", "forget": "not_due"}, ("ok", runner.EXIT_OK)),
            ({"promote": "ok", "forget": "capped"}, ("partial", runner.EXIT_CAPPED)),
            ({"promote": "failed", "forget": "ok"}, ("partial", runner.EXIT_FAILED)),
            ({"promote": "timeout", "forget": "failed"}, ("timeout", runner.EXIT_TIMEOUT)),
            ({"promote": "capped", "forget": "failed"}, ("failed", runner.EXIT_FAILED)),
            ({"promote": "capped", "forget": "not_due"}, ("capped", runner.EXIT_CAPPED)),
            ({"promote": "not_started"}, ("failed", runner.EXIT_FAILED)),
        )
        for statuses, expected in cases:
            with self.subTest(statuses=statuses):
                jobs = {job: {"status": status} for job, status in statuses.items()}
                self.assertEqual(runner._aggregate(jobs), expected)

    def test_validate_state_accepts_only_what_the_runner_writes(self):
        self.assertEqual(runner.validate_state({"version": 1}), [])
        self.assertEqual(runner.validate_state({
            "version": 1, "heartbeat_at": "2026-12-22T03:00:00", "last_result": "partial",
            "last_exit_code": 6, "consecutive_failures": 0,
            "attempts": {"forget": {"period": "2026-12-21", "count": 2, "last_at": "2026-12-22T03:00:00",
                                    "last_ok": None, "last_status": "running"}}}), [])
        for bad in ({"version": True}, {"version": 1, "last_exit_code": True},
                    {"version": 1, "consecutive_failures": False},
                    {"version": 1, "attempts": {"promote": _record(count=False)}},
                    {"version": 1, "attempts": {"promote": _record(last_ok=0)}}):
            with self.subTest(state=bad):
                self.assertTrue(runner.validate_state(bad))

    def test_child_env_is_whitelisted(self):
        paths = runner.Paths(*(self.dir for _ in range(7)))
        leaky = {"OPENAI_API_KEY": "sk-leak", "HTTPS_PROXY": "http://proxy", "TDAI_GATEWAY_API_KEY": "t",
                 "PYTHONPATH": "elsewhere", "UNIFIED_MEMORY_VAULT": "elsewhere"}
        with mock.patch.dict(os.environ, leaky):
            env = runner.child_env(paths)
        for key in ("OPENAI_API_KEY", "HTTPS_PROXY", "TDAI_GATEWAY_API_KEY"):
            self.assertNotIn(key, env)
        self.assertEqual(env["PYTHONPATH"], str(self.dir))
        self.assertEqual(env["UNIFIED_MEMORY_VAULT"], str(self.dir))

    def test_lock_is_exclusive_and_released_when_the_holder_dies(self):
        path = self.dir / runner.LOCK_NAME
        held = runner.InstanceLock(path, timeout=0).acquire()
        with self.assertRaises(runner.LockTimeout):
            runner.InstanceLock(path, timeout=0.5).acquire()
        held.release()
        runner.InstanceLock(path, timeout=0).acquire().release()
        holder = subprocess.Popen([sys.executable, "-c", (
            "import pathlib,sys,time\n"
            f"sys.path.insert(0, r'{RUNNER.parent}')\n"
            "import lifecycle_runner as m\n"
            f"lock = m.InstanceLock(pathlib.Path(r'{path}'), 5).acquire()\n"
            "print('held', flush=True); time.sleep(120)\n")],
            stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(lambda: holder.poll() is None and holder.kill())
        self.assertEqual(holder.stdout.readline().strip(), "held")
        with self.assertRaises(runner.LockTimeout):
            runner.InstanceLock(path, timeout=0.5).acquire()
        holder.kill()
        holder.wait(timeout=30)
        runner.InstanceLock(path, timeout=10).acquire().release()

    def test_task_xml_bytes_refuse_what_a_parser_rejects(self):
        self.assertTrue(runner.task_xml_bytes('<?xml version="1.0" encoding="UTF-16"?><a/>')
                        .startswith(b"\xff\xfe"))
        with self.assertRaises(ET.ParseError):
            runner.task_xml_bytes('<?xml version="1.0" encoding="UTF-16"?><a>')


if __name__ == "__main__":
    unittest.main()
