# -*- coding: utf-8 -*-
"""P5: deterministic, retryable handoff of archive candidates into core's inbox."""
from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "p3"))
import p3_support as s  # noqa: E402

from unified_memory.app.lifecycle import archive_handoff, tasks  # noqa: E402
from unified_memory.infra import taskqueue  # noqa: E402

ARCHIVE_REL = "会话归档/2026-12-22.md"
FACT = "用户偏好：默认使用简体中文回答技术问题"


class ArchiveHandoffTest(unittest.TestCase):
    def test_digest_first_then_handoff_reuses_processed_candidate(self):
        from unified_memory.app.ingest import digest
        with mock.patch.object(digest.embed, 'configured', return_value=True), \
                mock.patch.object(digest, 'chat_extract_facts', return_value=[FACT]):
            self.assertEqual(digest.archive_digest_batch(self.root.vault)['written'], 1)
        inbox = self.root.vault / s.CTX / 'Agent提交区'
        candidate, = inbox.glob('digest-archive-*.md')
        (inbox / '已处理').mkdir(exist_ok=True)
        candidate.rename(inbox / '已处理' / candidate.name)
        code, result = self.run_job('--apply')
        self.assertEqual((code, result['data']['existing'], result['data']['created']), (0, 1, 0))
        self.assertFalse(self.inbox_files())

    def setUp(self):
        self.root = s.Root("p5-archive-")
        self.addCleanup(self.root.cleanup)
        self.root.pin_in_process(self)
        self.root.seed(submissions=False, daily=False)
        self.cfg = str(self.root.write_config())
        self.archive = self.root.vault / s.CTX / "会话归档" / "2026-12-22.md"
        self.archive.write_text(
            "# Hermes 自动会话归档 2026-12-22\n\n"
            "## 12:00:00 turn `0123456789abcdef0123`\n"
            "### 候选长期事实 / 待整理重点\n"
            f"- {FACT}\n",
            encoding="utf-8", newline="\n",
        )

    def run_job(self, *argv):
        code, out, err = s.run_main("--config", self.cfg, "maintain", "archive-handoff", *argv, "--json")
        env = s.envelope(out)
        self.assertEqual(env["exit_code"], code, (argv, env, err))
        return code, env

    def inbox_files(self):
        return sorted((self.root.vault / s.CTX / "Agent提交区").glob("hermes-archive-*.md"))

    def test_check_apply_is_idempotent_and_promotes_with_provenance(self):
        before = s.snapshot(self.root.vault)
        code, env = self.run_job()
        self.assertEqual((code, env["status"]), (0, "ok"), env)
        self.assertEqual((env["data"]["would_create"], env["data"]["created"]), (1, 0))
        self.assertEqual(s.diff(before, s.snapshot(self.root.vault)), [], "check must be read-only")
        self.assertEqual(self.inbox_files(), [])

        archive_before = self.archive.read_bytes()
        code, env = self.run_job("--apply")
        self.assertEqual((code, env["status"]), (0, "ok"), env)
        self.assertEqual((env["data"]["created"], env["data"]["existing"]), (1, 0))
        files = self.inbox_files()
        self.assertEqual(len(files), 1)
        body = files[0].read_text(encoding="utf-8")
        self.assertIn(f"<!-- digest-source: {ARCHIVE_REL} -->", body)
        self.assertIn("<!-- archive-candidate: key=", body)
        self.assertEqual(self.archive.read_bytes(), archive_before, "source archive is retained")

        code, env = self.run_job("--apply")
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertEqual((env["data"]["created"], env["data"]["existing"]), (0, 1))
        self.assertEqual(len(self.inbox_files()), 1)

        code, out, _err = s.run_main("--config", self.cfg, "promote", "--apply", "--json")
        promoted = s.envelope(out)
        self.assertEqual(code, 0, promoted)
        prefs = (self.root.vault / s.CTX / "我的偏好摘要.md").read_text(encoding="utf-8")
        self.assertIn(FACT, prefs)
        self.assertIn(f"（溯源：{ARCHIVE_REL}）", prefs)
        self.assertTrue((self.root.vault / s.CTX / "Agent提交区" / "已处理" / files[0].name).is_file())
        code, env = self.run_job("--apply")
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertEqual(env["data"]["existing"], 1)
        self.assertEqual(len(self.inbox_files()), 0, "processed submission is not recreated")

        code, out, _ = s.run_main("--config", self.cfg, "maintain", "drift", "--json")
        drift = s.envelope(out)
        self.assertEqual((code, drift["status"]), (6, "unavailable"), drift)
        self.assertEqual(drift["data"]["provenance_facts"], 1)

    def test_write_failure_is_queued_and_retry_is_idempotent(self):
        with mock.patch.object(archive_handoff, "atomic_create", side_effect=OSError("disk full")):
            code, env = self.run_job("--apply")
        self.assertEqual((code, env["status"]), (1, "failed"), env)
        self.assertEqual((env["data"]["failed"], env["data"]["queued"]), (1, 1))
        self.assertEqual(self.inbox_files(), [])
        queue = taskqueue.load(self.root.vault)
        self.assertEqual(len(queue["items"]), 1)
        item = next(iter(queue["items"].values()))
        self.assertEqual((item["kind"], item["status"]), (archive_handoff.KIND, tasks.RETRYABLE))
        self.assertEqual(set(item["payload"]), {"archive", "key", "line"})
        self.assertNotIn(FACT, json.dumps(item, ensure_ascii=False))

        status, data = tasks.retry(
            self.root.vault, key=item["key"], all_due=False,
            handlers=archive_handoff.retry_handlers(self.root.vault), now=time.time() + 3600,
        )
        self.assertEqual((status, data["results"][0]["result"]), ("ok", "ok"), data)
        files = self.inbox_files()
        self.assertEqual(len(files), 1)
        self.assertEqual(taskqueue.load(self.root.vault)["items"][item["key"]]["status"], tasks.DONE)
        code, env = self.run_job("--apply")
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertEqual(len(self.inbox_files()), 1)

    def test_cli_retry_uses_the_archive_handler_after_backoff(self):
        with mock.patch.object(archive_handoff, "atomic_create", side_effect=OSError("disk full")):
            code, env = self.run_job("--apply")
        self.assertEqual(code, 1, env)
        data = taskqueue.load(self.root.vault)
        item = next(iter(data["items"].values()))
        item["next_after_ts"] = 0
        item["next_attempt_after"] = None
        taskqueue.save(self.root.vault, data)
        code, out, _err = s.run_main("--config", self.cfg, "retry", item["key"], "--json")
        retried = s.envelope(out)
        self.assertEqual(code, 0, retried)
        self.assertEqual(retried["data"]["results"][0]["result"], "ok")
        self.assertEqual(len(self.inbox_files()), 1)

    def _write_facts(self, facts):
        self.archive.write_text(
            "# Hermes 自动会话归档 2026-12-22\n\n"
            "## 12:00:00 turn `0123456789abcdef0123`\n"
            "### 候选长期事实 / 待整理重点\n"
            + "".join(f"- {fact}\n" for fact in facts),
            encoding="utf-8", newline="\n",
        )

    def test_apply_respects_backoff_then_closes_queue_on_success(self):
        with mock.patch.object(archive_handoff, "atomic_create", side_effect=OSError("disk full")):
            code, env = self.run_job("--apply")
        self.assertEqual(code, 1, env)
        item = next(iter(taskqueue.load(self.root.vault)["items"].values()))
        with mock.patch.object(archive_handoff, "atomic_create") as create:
            code, env = self.run_job("--apply")
            create.assert_not_called()
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertEqual(env["data"]["backoff"], 1)
        self.assertEqual(self.inbox_files(), [])
        still = taskqueue.load(self.root.vault)["items"][item["key"]]
        self.assertEqual((still["status"], still["attempts"]), (tasks.RETRYABLE, 1))

        data = taskqueue.load(self.root.vault)
        data["items"][item["key"]]["next_after_ts"] = 0
        data["items"][item["key"]]["next_attempt_after"] = None
        taskqueue.save(self.root.vault, data)
        code, env = self.run_job("--apply")
        self.assertEqual((code, env["status"]), (0, "ok"), env)
        self.assertEqual((env["data"]["created"], env["data"].get("closed", 0)), (1, 1))
        self.assertEqual(taskqueue.load(self.root.vault)["items"][item["key"]]["status"], tasks.DONE)
        self.assertEqual(len(self.inbox_files()), 1)

    def test_existing_submission_closes_stale_queue_without_rewrite_and_dry_run_is_read_only(self):
        with mock.patch.object(archive_handoff, "atomic_create", side_effect=OSError("disk full")):
            code, _env = self.run_job("--apply")
        self.assertEqual(code, 1)
        item = next(iter(taskqueue.load(self.root.vault)["items"].values()))
        candidate = archive_handoff.iter_archive_candidates(self.root.vault)[0][0]
        inbox = self.root.vault / s.CTX / "Agent提交区"
        target = inbox / archive_handoff._submission_name(candidate["key"])
        target.write_text(archive_handoff._body(candidate), encoding="utf-8", newline="\n")
        queue_path = taskqueue.queue_path(self.root.vault)
        before_queue = queue_path.read_bytes()
        code, env = self.run_job()
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertEqual(env["data"]["existing"], 1)
        self.assertEqual(env["data"].get("closed", 0), 0)
        self.assertEqual(queue_path.read_bytes(), before_queue)
        code, env = self.run_job("--apply")
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertEqual((env["data"]["existing"], env["data"].get("closed", 0)), (1, 1))
        self.assertEqual(taskqueue.load(self.root.vault)["items"][item["key"]]["status"], tasks.DONE)
        self.assertEqual(len(self.inbox_files()), 1)

    def test_retry_cap_is_not_bypassed_by_ordinary_apply(self):
        payload = {"archive": ARCHIVE_REL, "key": archive_handoff.iter_archive_candidates(self.root.vault)[0][0]["key"], "line": 5}
        for attempt in range(tasks.MAX_ATTEMPTS):
            item = tasks.record_failure(self.root.vault, archive_handoff.KIND, payload, "transient", "down",
                                        now=time.time() + attempt)
        self.assertEqual(item["status"], tasks.FAILED_PERMANENT)
        with mock.patch.object(archive_handoff, "atomic_create") as create:
            code, env = self.run_job("--apply")
            create.assert_not_called()
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertEqual(env["data"].get("capped", 0), 1)
        self.assertEqual(self.inbox_files(), [])

    def test_limit_skips_existing_and_hands_two_candidates_over_three_runs(self):
        fact2 = "用户偏好：回复保持简洁并先给结论"
        self._write_facts([FACT, fact2])
        code, env = self.run_job("--apply", "--limit", "1")
        self.assertEqual((code, env["status"]), (0, "ok"), env)
        self.assertEqual((env["data"]["created"], env["data"].get("deferred", 0)), (1, 1))
        code, env = self.run_job("--apply", "--limit", "1")
        self.assertEqual((code, env["status"]), (0, "ok"), env)
        self.assertEqual((env["data"]["created"], env["data"]["existing"]), (1, 1))
        self.assertEqual(len(self.inbox_files()), 2)
        code, env = self.run_job("--apply", "--limit", "1")
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertEqual((env["data"]["created"], env["data"]["existing"]), (0, 2))
        self.assertEqual(len(self.inbox_files()), 2)

    def test_backoff_candidate_does_not_block_next_candidate_with_limit(self):
        fact2 = "用户偏好：回复保持简洁并先给结论"
        self._write_facts([FACT, fact2])
        candidates, _ = archive_handoff.iter_archive_candidates(self.root.vault)
        first = candidates[0]
        payload = {"archive": first["archive"], "key": first["key"], "line": first["line"]}
        tasks.record_failure(self.root.vault, archive_handoff.KIND, payload, "transient", "down",
                             now=time.time())
        code, env = self.run_job("--apply", "--limit", "1")
        self.assertEqual((code, env["status"]), (0, "ok"), env)
        self.assertEqual((env["data"].get("backoff", 0), env["data"]["created"]), (1, 1))
        files = self.inbox_files()
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].name, archive_handoff._submission_name(candidates[1]["key"]))

    def test_placeholder_is_skipped_alone_and_beside_real_candidate(self):
        self._write_facts(["未检测到明显长期事实；保留本轮摘要供人工/下次整理判断。"])
        code, env = self.run_job("--apply")
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertEqual(env["data"]["candidates"], 0)
        self.assertEqual(self.inbox_files(), [])
        self.assertEqual(taskqueue.load(self.root.vault)["items"], {})

        self._write_facts(["未检测到明显长期事实；保留本轮摘要供人工/下次整理判断。", FACT])
        code, env = self.run_job("--apply")
        self.assertEqual((code, env["status"]), (0, "ok"), env)
        self.assertEqual(env["data"]["created"], 1)
        files = self.inbox_files()
        self.assertEqual(len(files), 1)
        self.assertNotIn("未检测到明显长期事实", files[0].read_text(encoding="utf-8"))

    def test_line_shift_keeps_original_queue_item_and_backoff(self):
        with mock.patch.object(archive_handoff, "atomic_create", side_effect=OSError("disk full")):
            code, env = self.run_job("--apply")
        self.assertEqual(code, 1, env)
        before = taskqueue.load(self.root.vault)
        item = next(iter(before["items"].values()))
        original_key, original_attempts = item["key"], item["attempts"]
        original_payload = dict(item["payload"])
        queue_path = taskqueue.queue_path(self.root.vault)
        queue_before = queue_path.read_bytes()

        self.archive.write_text("\n" + self.archive.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        candidates, _ = archive_handoff.iter_archive_candidates(self.root.vault)
        self.assertEqual(candidates[0]["key"], original_payload["key"])
        self.assertNotEqual(candidates[0]["line"], original_payload["line"])

        with mock.patch.object(archive_handoff, "atomic_create") as create:
            code, env = self.run_job("--apply")
            create.assert_not_called()
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertEqual(env["data"].get("backoff", 0), 1)
        self.assertEqual(queue_path.read_bytes(), queue_before)
        unchanged = taskqueue.load(self.root.vault)["items"][original_key]
        self.assertEqual(unchanged["attempts"], original_attempts)

        data = taskqueue.load(self.root.vault)
        data["items"][original_key]["next_after_ts"] = 0
        data["items"][original_key]["next_attempt_after"] = None
        taskqueue.save(self.root.vault, data)
        code, env = self.run_job("--apply")
        self.assertEqual((code, env["status"]), (0, "ok"), env)
        self.assertEqual((env["data"]["created"], env["data"].get("closed", 0)), (1, 1))
        self.assertEqual(len(self.inbox_files()), 1)
        after = taskqueue.load(self.root.vault)["items"]
        self.assertEqual(list(after), [original_key])
        self.assertEqual(after[original_key]["status"], tasks.DONE)

        code, env = self.run_job("--apply")
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertEqual(env["data"]["created"], 0)
        self.assertEqual(len(self.inbox_files()), 1)
        self.assertEqual(len(taskqueue.load(self.root.vault)["items"]), 1)

    def test_credential_shaped_candidate_is_not_handed_off(self):
        self.archive.write_text(
            "# Hermes 自动会话归档 2026-12-22\n\n"
            "## 12:00:00 turn `0123456789abcdef0123`\n"
            "### 候选长期事实 / 待整理重点\n"
            "- api_key=sk-abcdefghijklmnopqrstuvwxyz012345\n",
            encoding="utf-8", newline="\n",
        )
        code, env = self.run_job("--apply")
        self.assertEqual((code, env["status"]), (0, "nothing_due"), env)
        self.assertEqual((env["data"]["unsafe"], env["data"]["created"]), (1, 0))
        self.assertEqual(self.inbox_files(), [])


if __name__ == "__main__":
    unittest.main()
