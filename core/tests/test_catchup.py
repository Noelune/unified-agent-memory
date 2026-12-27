# -*- coding: utf-8 -*-
import datetime as dt
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from functools import partial
from pathlib import Path
from unittest.mock import patch

from unified_memory.infra.store import update_index
from test_common import destroy_scratch, make_scratch_vault
from unified_memory import catchup, forgetter, promoter
from unified_memory.app.govern import promote as promote_mod
from unified_memory.infra import config, hookstate
from unified_memory.infra.schedule import mark_schedule_run, read_schedule_state
from unified_memory.infra.vault import canonical_dir, canonical_path, read_maybe

WEDNESDAY = dt.datetime(2026, 10, 28, 12, 0)  # after both anchors this week
MONDAY_EARLY = dt.datetime(2026, 10, 26, 2, 0)  # Monday before 04:00
MONDAY_LATE = dt.datetime(2026, 10, 26, 5, 0)  # Monday after 04:00

class WeeklyAnchorTest(unittest.TestCase):
    def test_before_monday_04_the_anchor_is_last_week(self):
        self.assertEqual(catchup.weekly_anchor(MONDAY_EARLY), dt.date(2026, 10, 19))

    def test_after_monday_04_the_anchor_is_this_week(self):
        self.assertEqual(catchup.weekly_anchor(MONDAY_LATE), dt.date(2026, 10, 26))

    def test_midweek_anchor_is_that_weeks_monday(self):
        self.assertEqual(catchup.weekly_anchor(WEDNESDAY), dt.date(2026, 10, 26))

class DueTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def test_fresh_vault_is_all_due(self):
        report = catchup.due(self.vault, now=WEDNESDAY)
        self.assertTrue(report["promote"])
        self.assertTrue(report["forget"])

    def test_todays_promote_stamp_suppresses_daily_due(self):
        catchup.run(self.vault, now=WEDNESDAY)  # stamps both jobs for WEDNESDAY
        report = catchup.due(self.vault, now=WEDNESDAY)
        self.assertFalse(report["promote"])
        self.assertFalse(report["forget"])

    def test_yesterdays_promote_stamp_is_due_again(self):
        catchup.run(self.vault, now=WEDNESDAY)
        report = catchup.due(self.vault, now=WEDNESDAY + dt.timedelta(days=1))
        self.assertTrue(report["promote"])
        self.assertFalse(report["forget"], "same week: forgetting must stay satisfied")

    def test_forget_stamp_before_anchor_is_due(self):
        catchup.run(self.vault, now=WEDNESDAY)
        next_monday = dt.datetime(2026, 11, 2, 5, 0)
        report = catchup.due(self.vault, now=next_monday)
        self.assertTrue(report["forget"])

    def test_monday_before_04_owes_last_weeks_run_only(self):
        # Satisfied last Friday, checked Monday 02:00: this week's run is not
        # scheduled yet, so nothing is owed.
        catchup.run(self.vault, now=dt.datetime(2026, 10, 23, 12, 0))
        report = catchup.due(self.vault, now=MONDAY_EARLY)
        self.assertFalse(report["forget"])

class RunTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def test_run_fires_exactly_the_overdue_jobs(self):
        called = []

        def promote(vault):
            called.append("promote")
            return promote_mod.auto_promote_outcome(vault)

        with patch.object(promoter, "auto_promote_outcome", side_effect=promote), \
                patch.object(forgetter, "demote", side_effect=lambda v, dry_run: called.append(("forget", dry_run))):
            report = catchup.run(self.vault, now=WEDNESDAY)
        self.assertEqual(called, ["promote", ("forget", False)])
        self.assertEqual(report["jobs"]["promote"]["status"], "ran")
        self.assertEqual(report["jobs"]["promote"]["promoted"], 0)
        self.assertEqual(report["jobs"]["promote"]["duplicates"], 0)
        self.assertIs(report["jobs"]["promote"]["stamped"], True)
        self.assertEqual(report["jobs"]["forget"]["status"], "ran")
        state = read_schedule_state(self.vault)
        self.assertEqual(state["last_promote"], "2026-10-28")
        self.assertEqual(state["last_forget"], "2026-10-28")

    def test_run_skips_satisfied_jobs(self):
        catchup.run(self.vault, now=WEDNESDAY)
        with patch.object(promoter, "auto_promote_outcome") as promote:
            report = catchup.run(self.vault, now=WEDNESDAY)
        promote.assert_not_called()
        self.assertEqual(report["jobs"]["promote"]["status"], "skipped")
        self.assertEqual(report["jobs"]["forget"]["status"], "skipped")

    def test_a_failing_job_does_not_cost_the_other(self):
        with patch.object(promoter, "auto_promote_outcome", side_effect=RuntimeError("boom")), \
                patch.object(forgetter, "demote") as forget:
            report = catchup.run(self.vault, now=WEDNESDAY)
        self.assertEqual(report["jobs"]["promote"]["status"], "failed")
        self.assertIn("boom", report["jobs"]["promote"]["detail"])
        self.assertEqual(report["jobs"]["forget"]["status"], "ran")
        forget.assert_called_once_with(self.vault, dry_run=False)
        self.assertTrue(catchup.due(self.vault, now=WEDNESDAY)["promote"])
        self.assertEqual(read_schedule_state(self.vault)["last_forget"], "2026-10-28")

    def test_end_to_end_promotion_stamps_the_state(self):
        inbox = canonical_dir(self.vault) / "Agent提交区" / "dsh-20261028-120000-01.md"
        inbox.write_text("- the staging server runs on 127.0.0.1:8080\n", encoding="utf-8")
        report = catchup.run(self.vault, now=WEDNESDAY)
        self.assertEqual(report["jobs"]["promote"]["status"], "ran")
        self.assertIn("staging server runs on 127.0.0.1:8080", read_maybe(canonical_path(self.vault, "env")))
        self.assertEqual(read_schedule_state(self.vault)["last_promote"], "2026-10-28")

class PromoteOutcomeTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.enterContext(patch.dict(os.environ, {"UNIFIED_MEMORY_CATCHUP_MODE": "write"}))
        self.enterContext(patch.object(catchup.digest_mod, "digest_enabled", return_value=False))
        self.enterContext(patch.object(catchup, "run", partial(catchup.run, now=WEDNESDAY)))
        mark_schedule_run(self.vault, "promote", day="2026-10-27")
        mark_schedule_run(self.vault, "drift", day="2026-10-28")
        self.source = canonical_dir(self.vault) / "Agent提交区" / "tester-20261028-01.md"
        self.source.write_text("- 环境路径是 C:/example/old-path\n", encoding="utf-8")
        self.env = canonical_path(self.vault, "env")

    def _edit_after_review(self):
        review = promote_mod.review

        def review_then_edit(vault, **kwargs):
            result = review(vault, **kwargs)
            self.source.write_text("- 环境路径是 C:/example/new-path\n", encoding="utf-8")
            return result

        return patch.object(promote_mod, "review", side_effect=review_then_edit)

    def _run_json(self, *, retry):
        output = io.StringIO()
        with redirect_stdout(output):
            code = catchup.main(["--vault", str(self.vault), "--json"])
        with self.subTest(check="exit code"):
            if retry:
                self.assertNotEqual(code, 0)
            else:
                self.assertEqual(code, 0)
        due = catchup.due(self.vault, now=WEDNESDAY)
        with self.subTest(check="schedule"):
            self.assertEqual(due["last_promote"], "2026-10-27" if retry else "2026-10-28")
            self.assertEqual(due["promote"], retry)
            self.assertFalse(due["forget"])
        stdout = output.getvalue()
        self.assertTrue(stdout.lstrip().startswith("{"), stdout)
        self.assertNotIn("C:/example/", stdout)
        job = json.loads(stdout)["jobs"]["promote"]
        if job["status"] == "failed":
            self.assertTrue(retry)
            self.assertFalse(job.get("stamped"))
        else:
            self.assertIs(job["stamped"], not retry)
        return job

    def test_cross_doc_search_failure_retries_after_recovery(self):
        archived = self.source.parent / "已处理" / self.source.name
        with patch(
            "unified_memory.app.govern.review.lexical_search",
            side_effect=[OSError("index unavailable"), []],
        ) as search:
            job = self._run_json(retry=True)
            self.assertEqual(job["status"], "failed")
            self.assertIn("lexical_search", job["detail"])
            self.assertNotIn("old-path", read_maybe(self.env))
            self.assertTrue(self.source.is_file())
            self.assertFalse(archived.exists())

            rerun = self._run_json(retry=False)
            self.assertEqual(search.call_count, 2)
        self.assertEqual(rerun["promoted"], 1)
        self.assertEqual(read_maybe(self.env).count("old-path"), 1)
        self.assertTrue(archived.is_file())

    def test_all_rejected_retries_the_edited_source_same_day(self):
        with self._edit_after_review():
            job = self._run_json(retry=True)
        self.assertEqual(job["status"], "partial")
        self.assertIs(job["rejected"], True)
        self.assertEqual(job["changed"], [self.source.name])
        self.assertEqual(job["promoted"], 0)
        self.assertTrue(self.source.is_file())
        self.assertEqual(self._run_json(retry=False)["promoted"], 1)
        self.assertNotIn("old-path", read_maybe(self.env))
        self.assertEqual(read_maybe(self.env).count("new-path"), 1)

    def test_archive_failure_retries_without_promoting_twice(self):
        with patch.object(promote_mod.source_tx, "archive_claim", side_effect=PermissionError("busy")):
            job = self._run_json(retry=True)
        self.assertEqual(job["status"], "partial")
        self.assertIs(job["rejected"], False)
        self.assertEqual(job["archive_failed"], [self.source.name])
        self.assertEqual(job["promoted"], 1)
        self.assertTrue(self.source.is_file())
        self.assertEqual(read_maybe(self.env).count("old-path"), 1)
        rerun = self._run_json(retry=False)
        self.assertEqual(rerun["promoted"], 0)
        self.assertEqual(rerun["archive_failed"], [])
        self.assertEqual(rerun["archived"], [self.source.name])
        self.assertTrue((self.source.parent / "已处理" / self.source.name).is_file())
        self.assertEqual(read_maybe(self.env).count("old-path"), 1)

    def test_restore_failure_keeps_claim_and_blocks_same_day_stamp(self):
        expected = promote_mod.source_tx.source_fingerprint(self.vault, self.source.name)
        claim = promote_mod.source_tx.claim_source(self.vault, self.source.name, expected)
        record = Path(claim["record_path"])
        claim_path = Path(claim["claim_path"])
        self.assertTrue(record.is_file())
        self.assertTrue(claim_path.is_file())
        self.assertFalse(self.source.exists())

        original_replace = promote_mod.source_tx.os.replace

        def deny_claim_restore(source, destination):
            if Path(source) == claim_path:
                raise PermissionError("restore denied")
            return original_replace(source, destination)

        with patch.object(promote_mod.source_tx.os, "replace", side_effect=deny_claim_restore):
            failed = self._run_json(retry=True)

        self.assertFalse(failed["stamped"])
        self.assertTrue(any(item["action"] == "failed" for item in failed["recovered"]))
        self.assertTrue(record.is_file())
        self.assertTrue(claim_path.is_file())
        self.assertFalse(self.source.exists())

        rerun = self._run_json(retry=False)
        self.assertEqual(rerun["promoted"], 1)
        self.assertFalse(record.exists())
        self.assertTrue((self.source.parent / "已处理" / self.source.name).is_file())

    def test_one_changed_source_is_partial_but_stamped(self):
        good = self.source.with_name("tester-20261028-02.md")
        good.write_text("- 备份目录是 C:/example/backups\n", encoding="utf-8")
        with self._edit_after_review():
            job = self._run_json(retry=False)
        self.assertEqual(job["status"], "partial")
        self.assertIs(job["rejected"], False)
        self.assertEqual(job["promoted"], 1)
        self.assertEqual(job["archived"], [good.name])
        self.assertEqual(job["changed"], [self.source.name])
        self.assertTrue(self.source.is_file())

class QueueSwitchTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        temporary = tempfile.TemporaryDirectory(prefix="um-catchup-queue-")
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name)
        self.disabled = self.state / "disabled.yaml"
        self.disabled.write_text("digest.enabled: false\n", encoding="utf-8")
        self.enabled = self.state / "enabled.yaml"
        self.enabled.write_text("digest.enabled: true\n", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {
            "UNIFIED_MEMORY_HOOK_STATE": str(self.state),
            "UNIFIED_MEMORY_CONFIG": str(self.enabled),
            "UNIFIED_MEMORY_CATCHUP_MODE": "write",
        }))
        self.enterContext(patch.object(config, "_explicit_config", None))
        transcript = self.state / "session.jsonl"
        transcript.write_text(
            '{"type":"user","message":{"content":[{"type":"text","text":"决定把缓存目录迁到 D 盘"}]}}\n',
            encoding="utf-8",
        )
        entry = {
            "ts": "2026-10-31T12:00:00",
            "source": "clear",
            "path": str(transcript),
            "vault_id": hookstate.vault_id(self.vault),
            "session_id": "s1",
        }
        queue = hookstate.queue_path(self.vault)
        queue.parent.mkdir(parents=True, exist_ok=True)
        queue.write_text(json.dumps(entry) + "\n", encoding="utf-8")
        hookstate.done_path(self.vault).write_text("previous-session.jsonl\n", encoding="utf-8")
        self.enterContext(patch("unified_memory.infra.providers.embed.configured", return_value=True))
        digest = catchup.digest_mod
        self.extract = self.enterContext(patch.object(digest, "chat_extract_facts", return_value=["缓存目录已迁移到 D 盘"]))
        self.read_queue = self.enterContext(patch.object(digest, "_queue_units", wraps=digest._queue_units))
        self.consume = self.enterContext(patch.object(digest, "digest", wraps=digest.digest))
        self.enterContext(patch.object(catchup, "ensure_backfilled", return_value=None))
        self.promote = self.enterContext(patch.object(promoter, "auto_promote_outcome",
                                                      wraps=promoter.auto_promote_outcome))
        self.forget = self.enterContext(patch.object(forgetter, "demote"))
        mark_schedule_run(self.vault, "drift")

    def _invoke(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(catchup.main(["--vault", str(self.vault), "--json", *args]), 0)
        self.assertTrue(output.getvalue().lstrip().startswith("{"), output.getvalue())
        return json.loads(output.getvalue())

    def _queue_state(self):
        inbox = canonical_dir(self.vault) / "Agent提交区"
        paths = [hookstate.queue_path(self.vault), hookstate.done_path(self.vault), *inbox.rglob("*")]
        return {path: path.read_bytes() if path.is_file() else None for path in paths}

    def _assert_disabled(self, *args):
        for job in ("promote", "forget"):
            mark_schedule_run(self.vault, job)
        before = self._queue_state()
        report = self._invoke(*args)
        self.promote.assert_not_called()
        self.forget.assert_not_called()
        self.assertEqual(report["drift"]["status"], "skipped")
        with self.subTest(check="digest, queue reads, model calls"):
            self.assertEqual((self.consume.call_count, self.read_queue.call_count, self.extract.call_count), (0, 0, 0))
        with self.subTest(check="unchanged files"):
            self.assertEqual(self._queue_state(), before)
        with self.subTest(check="skip reason"):
            self.assertEqual(report["queue"].get("status"), "skipped")
            self.assertIn("disabled", report["queue"]["detail"])

    def test_disabled_explicit_config_overrides_enabled_environment(self):
        self._assert_disabled("--config", str(self.disabled))

    def test_disabled_environment_config(self):
        os.environ["UNIFIED_MEMORY_CONFIG"] = str(self.disabled)
        self._assert_disabled()

    def test_disabled_snapshot_survives_second_config_read_failure(self):
        with patch.object(catchup.digest_mod, "parse_config", side_effect=OSError("config disappeared")):
            self._assert_disabled("--config", str(self.disabled))

    def test_disabled_queue_does_not_block_due_jobs(self):
        report = self._invoke("--config", str(self.disabled))
        self.promote.assert_called_once_with(self.vault)
        self.forget.assert_called_once_with(self.vault, dry_run=False)
        for job in ("promote", "forget"):
            self.assertEqual(report["jobs"][job]["status"], "ran")
        self.consume.assert_not_called()

    def test_explicitly_enabled_queue_consumes_once(self):
        report = self._invoke()
        self.consume.assert_called_once_with(self.vault, source="queue")
        self.extract.assert_called_once()
        self.assertEqual(report["queue"]["written"], 1)

    def test_check_is_read_only_with_pending_queue(self):
        before = self._queue_state()
        schedule = read_schedule_state(self.vault)
        for selected in (self.enabled, self.disabled):
            with self.subTest(config=selected.name):
                report = self._invoke("--check", "--config", str(selected))
                self.assertTrue(report["promote"] and report["forget"])
                self.promote.assert_not_called()
                self.forget.assert_not_called()
                self.consume.assert_not_called()
                self.read_queue.assert_not_called()
                self.extract.assert_not_called()
                self.assertEqual(self._queue_state(), before)
                self.assertEqual(read_schedule_state(self.vault), schedule)


class ForgetterStampTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def test_demote_apply_stamps_forget(self):
        ui = canonical_path(self.vault, "ui")
        ui.write_text(
            read_maybe(ui) + "- 临时会议纪要备忘（写入 2020-01-01｜来源：Agent提交区/x.md）\n",
            encoding="utf-8",
        )
        
        update_index(self.vault)
        forgetter.demote(self.vault, dry_run=False)
        self.assertEqual(read_schedule_state(self.vault).get("last_forget"), dt.date.today().isoformat())

    def test_demote_dry_run_does_not_stamp(self):
        forgetter.demote(self.vault, dry_run=True)
        self.assertNotIn("last_forget", read_schedule_state(self.vault))

class ForgetterPosixCronTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.tmp = Path(tempfile.mkdtemp(prefix="um-cron-"))

    def tearDown(self):
        destroy_scratch(self.vault)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_posix_register_installs_crontab_line(self):
        calls = []

        def capture(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0)

        with patch("platform.system", return_value="Linux"), \
                patch.object(Path, "home", return_value=self.tmp), \
                patch("unified_memory.infra.schedule.subprocess.run", side_effect=capture):
            forgetter.register_cron(self.vault)
            forgetter.register_cron(self.vault)  # idempotent

        crontab = (self.tmp / ".crontab").read_text(encoding="utf-8")
        self.assertIn("0 4 * * 1", crontab)
        self.assertIn("unified_memory.forgetter", crontab)
        self.assertIn("--apply", crontab)
        # From a source checkout the entry must be self-sufficient: the
        # scheduled interpreter does not need a prior pip install of the core.
        self.assertIn("PYTHONPATH=", crontab)
        self.assertEqual(crontab.count("unified_memory.forgetter"), 1, "second register must not duplicate")
        self.assertEqual(calls[-1][0], "crontab")

if __name__ == "__main__":
    unittest.main()


class CatchupDriftTest(unittest.TestCase):
    """The daily drift job: stamp-gated, bounded, retry-on-transport."""

    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def _seed(self, count=1, anchored=False):
        from unified_memory.domain.policy import UNCLASSIFIED_FACT_REL
        from unified_memory.infra.vault import canonical_dir

        unclassified = canonical_dir(self.vault) / UNCLASSIFIED_FACT_REL
        unclassified.parent.mkdir(parents=True, exist_ok=True)
        unclassified.write_text(
            "".join(
                f"- 孤儿事实 {i}（写入 2026-11-08｜来源：Agent提交区/x.md）"
                "（溯源：50-Agent-Context/会话归档/2099-01-01.md）\n"
                for i in range(count)
            ),
            encoding="utf-8",
        )
        archive = canonical_dir(self.vault) / "会话归档" / "2099-01-01.md"
        archive.parent.mkdir(parents=True, exist_ok=True)
        # The archive ECHOES the facts (equal text) so every one passes the
        # similarity pre-filter and reaches the patched LLM.
        archive.write_text(
            "".join(f"- 孤儿事实 {i}" + "\n" for i in range(count)),
            encoding="utf-8",
        )

    def test_first_run_verifies_and_stamps_the_day(self):
        self._seed(count=1)
        with patch(
            "unified_memory.app.maintain.drift_verify.chat_completion",
            return_value="支持",
        ):
            report = catchup.run(self.vault, now=dt.datetime(2026, 11, 8, 3, 0))
        self.assertEqual(report["drift"]["status"], "ran")
        self.assertEqual(report["drift"]["checked"], 1)
        self.assertEqual(read_schedule_state(self.vault).get("last_drift"), "2026-11-08")

    def test_same_day_second_run_is_skipped(self):
        self._seed(count=1)
        with patch(
            "unified_memory.app.maintain.drift_verify.chat_completion",
            return_value="支持",
        ):
            catchup.run(self.vault, now=dt.datetime(2026, 11, 8, 3, 0))
        with patch(
            "unified_memory.app.maintain.drift_verify.chat_completion",
            side_effect=AssertionError("must not run twice a day"),
        ) as llm:
            report = catchup.run(self.vault, now=dt.datetime(2026, 11, 8, 9, 0))
        self.assertEqual(report["drift"]["status"], "skipped")
        llm.assert_not_called()

    def test_transport_failure_does_not_consume_the_day(self):
        self._seed(count=1)
        with patch(
            "unified_memory.app.maintain.drift_verify.chat_completion",
            return_value=None,
        ):
            report = catchup.run(self.vault, now=dt.datetime(2026, 11, 8, 3, 0))
        self.assertEqual(report["drift"]["status"], "partial")
        self.assertEqual(report["drift"]["llmErrors"], 1)
        self.assertNotEqual(read_schedule_state(self.vault).get("last_drift"), "2026-11-08")
        # The next catchup retries the same day.
        with patch(
            "unified_memory.app.maintain.drift_verify.chat_completion",
            return_value="支持",
        ):
            report = catchup.run(self.vault, now=dt.datetime(2026, 11, 8, 4, 0))
        self.assertEqual(report["drift"]["status"], "ran")

    def test_daily_limit_bounds_the_cost(self):
        self._seed(count=catchup.DRIFT_DAILY_LIMIT + 5)
        with patch(
            "unified_memory.app.maintain.drift_verify.chat_completion",
            return_value="支持",
        ) as llm:
            report = catchup.run(self.vault, now=dt.datetime(2026, 11, 8, 3, 0))
        self.assertEqual(report["drift"]["checked"], catchup.DRIFT_DAILY_LIMIT)
        self.assertEqual(llm.call_count, catchup.DRIFT_DAILY_LIMIT)
