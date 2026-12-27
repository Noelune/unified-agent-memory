# -*- coding: utf-8 -*-
"""P3: backfill / queue-digest / drift as independent entries (LLM always faked)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p3_support as s  # noqa: E402
from unified_memory.infra import hookstate

from unified_memory.app.lifecycle import maintenance  # noqa: E402
from unified_memory.infra.schedule import read_schedule_state  # noqa: E402

M = "unified_memory.app.lifecycle.maintenance"
DRIFT_REPORT = {"checked": 1, "prefiltered": 1, "llmChecked": 1, "llmErrors": 0, "supported": 1,
                "unsupported": 0, "undecidable": 0, "enqueued": 0}


class MaintenanceJobsTest(unittest.TestCase):
    def setUp(self):
        self.root = s.Root()
        self.addCleanup(self.root.cleanup)
        self.root.pin_in_process(self)
        self.root.seed(submissions=False)
        self.cfg = str(self.root.write_config())

    def run_job(self, *argv):
        code, out, err = s.run_main("--config", self.cfg, "maintain", *argv, "--json")
        env = s.envelope(out)
        self.assertEqual(env["exit_code"], code)
        return code, env

    def world(self):
        p = self.root.path
        return s.snapshot(p / "vault", p / "index", p / "journal", p / "state", p / "hook")

    def add_provenance_fact(self):
        note = self.root.vault / s.CTX / "常用路径与环境.md"
        note.write_text(note.read_text(encoding="utf-8")
                        + "- 默认端口为 7000（溯源：会话归档/2026-12-22.md）\n", encoding="utf-8", newline="\n")

    def add_hook_entry(self):
        with mock.patch.dict("os.environ", {hookstate.STATE_ENV: str(self.root.path / "hook")}):
            queue = hookstate.queue_path(self.root.vault)
        queue.parent.mkdir(parents=True, exist_ok=True)
        queue.write_text(
            json.dumps({"path": str(self.root.path / "tmp" / "t.jsonl"),
                        "vault_id": hookstate.vault_id(self.root.vault), "agent": "claude"}) + "\n",
            encoding="utf-8", newline="\n")

    def test_backfill_check_is_read_only_and_apply_is_idempotent(self):
        before = self.world()
        code, env = self.run_job("backfill")
        self.assertEqual((code, env["status"]), (0, "ok"), env)
        self.assertGreater(env["data"]["lines"], 0)
        self.assertEqual(s.diff(before, self.world()), [])
        code, env = self.run_job("backfill", "--apply")
        self.assertEqual((code, env["status"]), (0, "ok"), env)
        code, env = self.run_job("backfill", "--apply")
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertTrue(list((self.root.path / "journal").iterdir()), "apply went through the journal")

    def test_queue_digest_without_key_is_unavailable_and_consumes_nothing(self):
        self.assertEqual(self.run_job("queue-digest")[1]["status"], "nothing_due")
        self.add_hook_entry()
        before = self.world()
        for argv in (("queue-digest",), ("queue-digest", "--apply")):
            code, env = self.run_job(*argv)
            self.assertEqual((code, env["status"]), (6, "unavailable"), argv)
        self.assertEqual(s.diff(before, self.world()), [])

    def test_queue_digest_disabled_in_config_is_nothing_due(self):
        self.root.write_config(extra="digest.enabled: false\n")
        self.add_hook_entry()
        self.assertEqual(self.run_job("queue-digest")[1]["data"]["reason"], "digest disabled in config")

    def test_queue_digest_apply_with_faked_llm(self):
        self.add_hook_entry()
        report = {"written": 1, "facts": 2, "skipped": []}
        with mock.patch(f"{M}.embed.configured", return_value=True), \
                mock.patch(f"{M}.digest", return_value=report) as fake:
            code, env = self.run_job("queue-digest", "--apply")
            self.assertEqual((code, env["status"]), (0, "ok"), env)
            fake.assert_called_once()
            self.assertEqual(fake.call_args.kwargs["source"], "queue")
            fake.return_value = {"written": 0, "facts": 0, "skipped": [{"path": "x"}]}
            code, env = self.run_job("queue-digest", "--apply")
            self.assertEqual((code, env["status"]), (4, "partial"), env)

    def test_drift_never_reports_success_without_credentials(self):
        self.assertEqual(self.run_job("drift")[1]["status"], "nothing_due")
        self.add_provenance_fact()
        before = self.world()
        for argv in (("drift",), ("drift", "--apply")):
            code, env = self.run_job(*argv)
            self.assertEqual((code, env["status"]), (6, "unavailable"), argv)
            self.assertNotIn("checked", env["data"])
        self.assertEqual(s.diff(before, self.world()), [])
        self.assertNotIn("last_drift", read_schedule_state(self.root.vault))

    def test_drift_llm_errors_are_partial_and_unstamped_ok_is_stamped(self):
        self.add_provenance_fact()
        with mock.patch(f"{M}.embed.configured", return_value=True), \
                mock.patch(f"{M}.verify_drift", return_value={**DRIFT_REPORT, "llmErrors": 1}):
            code, env = self.run_job("drift", "--apply")
        self.assertEqual((code, env["status"]), (4, "partial"), env)
        self.assertNotIn("last_drift", read_schedule_state(self.root.vault))
        with mock.patch(f"{M}.embed.configured", return_value=True), \
                mock.patch(f"{M}.verify_drift", return_value=DRIFT_REPORT):
            code, env = self.run_job("drift", "--apply")
        self.assertEqual((code, env["status"]), (0, "ok"), env)
        self.assertIn("last_drift", read_schedule_state(self.root.vault))

    def test_one_job_failing_does_not_block_the_others(self):
        self.add_provenance_fact()
        with mock.patch(f"{M}.embed.configured", return_value=True), \
                mock.patch(f"{M}.verify_drift", side_effect=RuntimeError("model exploded")):
            code, env = self.run_job("drift", "--apply")
        self.assertEqual((code, env["status"]), (1, "failed"), env)
        self.assertEqual(self.run_job("backfill", "--apply")[0], 0)
        self.assertEqual(self.run_job("queue-digest")[0], 0)

    def test_jobs_table_matches_the_cli(self):
        self.assertEqual(sorted(maintenance.JOBS),
                         ["archive-digest", "archive-handoff", "backfill", "drift", "queue-digest"])

    def test_archive_digest_resumes_large_file_without_advancing_legacy_cursor(self):
        from unified_memory.app.ingest import digest
        from unified_memory.infra.store import get_meta
        archive = self.root.vault / s.CTX / "会话归档" / "2026-12-22.md"
        archive.write_text("测试摘要内容" * 2500, encoding="utf-8")
        with mock.patch.object(digest.embed, "configured", return_value=True), \
                mock.patch.object(digest, "chat_extract_facts", return_value=["值得保留的测试事实"]) as llm:
            code, first = self.run_job("archive-digest", "--apply")
            self.assertEqual((code, first["data"]["deferred"], llm.call_count), (0, 1, 2))
            self.assertEqual(list((self.root.vault / s.CTX / "Agent提交区").glob("digest-archive-*.md")), [])
            code, second = self.run_job("archive-digest", "--apply")
            self.assertEqual((code, second["data"]["written"], llm.call_count), (0, 1, 3))
            self.assertEqual(self.run_job("archive-digest", "--apply")[1]["status"], "nothing_due")
            self.assertEqual(llm.call_count, 3)
            self.assertEqual(get_meta(self.root.vault, digest.CURSOR_KEY), "")


if __name__ == "__main__":
    unittest.main()
