"""Scheduled retries, persisted dependency health and replay boundaries."""
from __future__ import annotations

import datetime as dt
import io
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import catchup
from unified_memory.app.govern import queue
from unified_memory.app.lifecycle import adapters, archive_handoff, tasks
from unified_memory.app.lifecycle.commands import retry_registry, run_retries
from unified_memory.app.maintain import dispatch, health, repair
from unified_memory.domain.conflict import entry_key
from unified_memory.infra import journal, taskqueue
from unified_memory.infra.providers import embed
from unified_memory.infra.schedule import mark_schedule_run, schedule_state_path
from unified_memory.infra.vault import canonical_dir, canonical_path, indexed_files, submission_dir
from unified_memory.surface import cli


NOW = dt.datetime(2026, 12, 28, 12)
START = NOW.timestamp()
KIND = "adapter:sample"


class RetryDispatchTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.enterContext(patch.object(embed, "configured", return_value=False))
        for job in ("promote", "forget", "drift"):
            mark_schedule_run(self.vault, job, day=NOW.date().isoformat())

    def item(self, key):
        return taskqueue.load(self.vault)["items"][key]

    def test_registry_enumerates_producers_without_assigning_writes_to_the_retry_loop(self):
        registry = retry_registry(self.vault)
        kinds = {'archive-handoff', 'doctor:refresh-index', 'doctor:embed', 'doctor:recheck', 'submit:receipt'}
        kinds.update('adapter:' + adapter['name'] for adapter in adapters.describe())
        kinds.update('wake:' + job for job in ('promote', 'adjudicate', 'forget', 'drift', 'backfill', 'queue-digest', 'archive-digest'))
        self.assertEqual(set(registry), kinds)
        for kind, route in registry.items():
            with self.subTest(kind=kind):
                self.assertTrue(all((route.producer, route.owner, route.dependency, route.boundary, route.evidence)))
                if route.boundary in ('wake', 'unimplemented'):
                    self.assertIsNone(route.handler)
                else:
                    self.assertTrue(callable(route.handler) and callable(route.probe))

    def test_owner_wake_is_not_a_completed_attempt_or_a_write(self):
        payload = tasks.wake_payload(self.vault, 'object', 'version', 'projection')
        tasks.wake_failure(self.vault, 'backfill', payload, START)
        with patch.object(catchup, 'ensure_backfilled') as execute:
            self.assertEqual(run_retries(self.vault, now=START + 299)[0], 'nothing_due')
            for _ in range(2):
                result = run_retries(self.vault, now=START + 300)[1]['results'][0]
                self.assertEqual((result['result'], result['owner']), ('wake', 'backfill'))
            execute.assert_not_called()
        item = self.item(tasks.idempotency_key('wake:backfill', payload))
        self.assertEqual((item['attempts'], item['status']), (1, tasks.RETRYABLE))

    def test_crashed_first_delivery_is_claimed_before_external_effect_and_not_resent(self):
        send = Mock(side_effect=KeyboardInterrupt)
        self.adapter(send, probe=lambda vault: True)
        with patch.object(tasks.time, 'time', return_value=START), self.assertRaises(KeyboardInterrupt):
            adapters.invoke(self.vault, 'sample', {'event': 1})
        run_retries(self.vault, now=START + 300)
        item, = taskqueue.load(self.vault)['items'].values()
        self.assertEqual(item['status'], tasks.QUARANTINED)
        send.assert_called_once()

    def test_version_mismatch_and_missing_implementation_never_deliver(self):
        send = Mock()
        self.adapter(send, probe=lambda vault: True)
        old = tasks.record_failure(self.vault, KIND, {'version': 'old', 'request': {'event': 1}}, 'transient', 'offline', START)
        absent = self.fail(kind='adapter:tdai-sync')
        self.assertEqual(run_retries(self.vault, now=START + 300)[0], 'failed')
        self.assertEqual(self.item(old['key'])['status'], tasks.QUARANTINED)
        self.assertEqual(self.item(absent['key'])['attempts'], 1)
        send.assert_not_called()

    def adapter(self, callback, *, mode="post_commit", probe=None):
        spec = adapters.AdapterSpec("sample", "1", mode, 2, ("event",), ("sent",), True, "test")
        adapters.register(spec, callback, probe=probe)
        self.addCleanup(adapters.unregister, spec.name)

    def fail(self, event=1, *, kind=KIND, dependency=None, now=START):
        payload = {"version": "1", "request": {"event": event}}
        return tasks.record_failure(self.vault, kind, payload, "transient", "timeout", now, dependency=dependency)

    def test_fifth_failure_seals_across_days_even_with_a_healthy_dependency(self):
        item = self.fail()
        handler = Mock(side_effect=OSError("offline"))
        clock = START
        for delay in (300, 600, 1200, 2400):
            tasks.record_success(self.vault, KIND, {"other": True}, now=clock)
            clock += delay
            self.assertEqual(self.item(item["key"])["next_after_ts"], clock)
            self.assertFalse(tasks.due(self.vault, clock - 1))
            self.assertTrue(tasks.due(self.vault, clock))
            tasks.retry(self.vault, key=None, all_due=True, handlers={KIND: handler}, now=clock)
        sealed = self.item(item["key"])
        self.assertEqual((sealed["status"], sealed["attempts"]), (tasks.FAILED_PERMANENT, 5))
        self.assertIsNone(sealed["next_after_ts"])
        self.assertEqual(tasks.backoff_seconds(1000000), 21600)
        tasks.retry(self.vault, key=None, all_due=True, handlers={KIND: handler}, now=clock + 86400)
        self.assertEqual(handler.call_count, 4)
        self.assertEqual(self.fail(now=clock + 86400), sealed)

    def test_shared_dependency_stops_batch_without_blocking_other_vaults_or_kinds(self):
        first = self.fail(kind="stage:a", dependency="storage")
        second = self.fail(kind="stage:b", dependency="storage")
        self.fail(kind="elsewhere")
        failed = Mock(side_effect=TimeoutError())
        healthy = Mock()
        handlers = {"stage:a": failed, "stage:b": failed, "elsewhere": healthy}
        status, data = tasks.retry(self.vault, key=None, all_due=True, handlers=handlers, now=START + 300)
        self.assertEqual(status, "partial")
        self.assertEqual({row["result"] for row in data["results"]}, {"ok", "failed", "circuit_open"})
        failed.assert_called_once()
        healthy.assert_called_once()
        attempts = [self.item(row["key"])["attempts"] for row in (first, second)]
        self.assertEqual(sorted(attempts), [1, 2])
        other = self.vault.parent / "other"
        tasks.record_failure(other, "stage:a", {}, "transient", "down", START, dependency="storage")
        tasks.retry(other, key=None, all_due=True, handlers={"stage:a": healthy}, now=START + 900)
        self.assertEqual(healthy.call_count, 2)
        self.assertFalse(tasks.due(self.vault, START + 2099))
        self.assertTrue(tasks.due(self.vault, START + 2100))

    def test_busy_dependency_is_reported_and_scheduled_not_hidden(self):
        item = self.fail(kind='stage:a', dependency='dep')
        handler = Mock()
        with taskqueue.executing(self.vault, 'dep', wait=False) as acquired:
            self.assertTrue(acquired)
            status, data = tasks.retry(self.vault, key=None, all_due=True,
                                       handlers={'stage:a': handler}, now=START + 300)
        self.assertEqual(status, 'deferred')
        self.assertEqual(data['busy'], 1)
        self.assertEqual(data['results'][0]['result'], 'busy')
        self.assertEqual(data['next_due_ts'], START + 360)
        self.assertEqual(self.item(item['key'])['status'], tasks.RETRYABLE)
        handler.assert_not_called()
        self.assertTrue(tasks.due(self.vault, START + 360))
        status, data = tasks.retry(self.vault, key=None, all_due=True,
                                   handlers={'stage:a': handler}, now=START + 360)
        self.assertEqual((status, data['ok'], data['busy']), ('ok', 1, 0))
        settled, = taskqueue.load(self.vault)['items'].values()
        self.assertEqual(settled['status'], tasks.DONE)
        self.assertFalse(tasks.due(self.vault, START + 361))
        handler.assert_called_once()

    def test_retry_cli_reports_busy_dependency_as_locked(self):
        handler = Mock()
        self.adapter(handler, probe=lambda vault: True)
        self.fail(now=1)
        with taskqueue.executing(self.vault, KIND, wait=False) as acquired:
            self.assertTrue(acquired)
            with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit) as exited:
                cli.main(['retry', '--all-due', '--yes', '--json'])
        self.assertEqual(exited.exception.code, 5)
        report = json.loads(output.getvalue())
        self.assertEqual(report['command'], 'retry')
        self.assertEqual(report['status'], 'locked')
        self.assertEqual(report['exit_code'], 5)
        self.assertFalse(report['ok'])
        self.assertEqual(report['data']['busy'], 1)
        self.assertEqual(report['data']['results'][0]['result'], 'busy')
        handler.assert_not_called()

    def test_retry_failure_publishes_its_backoff_deadline(self):
        item = self.fail(kind='stage:a', dependency='dep')
        handler = Mock(side_effect=OSError('offline'))
        status, data = tasks.retry(self.vault, key=None, all_due=True,
                                   handlers={'stage:a': handler}, now=START + 300)
        self.assertEqual(status, 'failed')
        self.assertEqual(data['next_due_ts'], self.item(item['key'])['next_after_ts'])
        self.assertGreater(data['next_due_ts'], START + 300)

    def test_restart_and_concurrent_wakeups_probe_once_without_delivering(self):
        entered, release = threading.Event(), threading.Event()

        def check(_vault):
            entered.set()
            return release.wait(5)

        send = Mock(return_value={"sent": True})
        probe = Mock(side_effect=check)
        self.adapter(send, probe=probe)
        items = [self.fail(event) for event in range(3)]
        path = taskqueue.queue_path(self.vault)
        persisted = path.read_bytes()
        run_retries(self.vault, now=START + 1799)
        self.assertEqual(path.read_bytes(), persisted)
        self.assertEqual(json.loads(persisted)["circuits"][KIND]["open_until_ts"], START + 1800)
        with ThreadPoolExecutor(max_workers=4) as pool:
            first = pool.submit(run_retries, self.vault, now=START + 1800)
            try:
                self.assertTrue(entered.wait(5))
                others = [pool.submit(run_retries, self.vault, key=row["key"], now=START + 1800) for row in items]
                for future in others:
                    self.assertEqual(future.result(timeout=3)[1]["results"][0]["result"], "busy")
            finally:
                release.set()
            result = first.result()[1]
        self.assertIn("probe_ok", [row["result"] for row in result["results"]])
        run_retries(self.vault, now=START + 1800)
        probe.assert_called_once()
        send.assert_not_called()
        self.assertEqual([self.item(row["key"]) for row in items], items)
        self.assertEqual(run_retries(self.vault, now=START + 1801)[1]["ok"], 3)
        self.assertEqual(send.call_count, 3)
        self.assertFalse(tasks.due(self.vault, START + 86400))

    def test_failed_probe_and_failed_trial_each_reopen_for_thirty_minutes(self):
        probe = Mock(side_effect=[False, True])
        send = Mock(side_effect=ConnectionError())
        self.adapter(send, probe=probe)
        items = [self.fail(event) for event in range(3)]
        for offset in (1800, 1801, 3599, 3600):
            run_retries(self.vault, now=START + offset)
        self.assertEqual(probe.call_count, 2)
        send.assert_not_called()
        self.assertEqual([self.item(row["key"]) for row in items], items)
        run_retries(self.vault, now=START + 3601)
        send.assert_called_once()
        state = tasks.queue_view(self.vault)[1]["retry_queue"]["circuits"][KIND]
        self.assertEqual((state["last_probe"], state["open_until_ts"]), ("ok", START + 5401))

    def test_no_implicit_post_commit_probe_and_no_retry_of_unknown_delivery(self):
        callback = Mock(return_value={"sent": True})
        self.adapter(callback)
        for event in range(3):
            self.fail(event)
        status, data = run_retries(self.vault, now=START + 1800)
        self.assertEqual({row["result"] for row in data["results"]}, {"probe_unavailable"})
        self.assertEqual(status, "failed")
        unknown = tasks.record_failure(self.vault, KIND, {"version": "1", "request": {"event": 9}},
                                       "transient", "timeout", START, uncertain=True)
        run_retries(self.vault, now=START + 3600)
        self.assertEqual(self.item(unknown["key"])["status"], tasks.QUARANTINED)
        callback.assert_not_called()

    def test_blocked_producer_keeps_new_request_without_an_attempt(self):
        send = Mock(side_effect=OSError("offline"))
        self.adapter(send, probe=lambda vault: True)
        with patch.object(tasks.time, "time", return_value=START):
            for event in range(3):
                adapters.invoke(self.vault, "sample", {"event": event})
            blocked = adapters.invoke(self.vault, "sample", {"event": 3})
            adapters.invoke(self.vault, "sample", {"event": 1})
        self.assertEqual(send.call_count, 3)
        self.assertEqual(self.item(blocked["key"])["attempts"], 0)
        self.assertEqual(self.item(blocked["key"])["next_after_ts"], START + 1800)

    def test_crash_after_post_commit_delivery_does_not_resend(self):
        send = Mock(side_effect=KeyboardInterrupt)
        self.adapter(send, probe=lambda vault: True)
        item = self.fail()
        with self.assertRaises(KeyboardInterrupt):
            run_retries(self.vault, now=START + 300)
        self.assertTrue(self.item(item["key"])["delivery_unknown"])
        run_retries(self.vault, now=START + 600)
        self.assertEqual(self.item(item["key"])["status"], tasks.QUARANTINED)
        send.assert_called_once()

    def test_before_cooldown_success_resets_streak_and_non_technical_failures_do_not_count(self):
        self.fail(1)
        self.fail(2)
        tasks.record_success(self.vault, KIND, {"other": True}, now=START)
        self.fail(3)
        tasks.record_failure(self.vault, KIND, {"event": 4}, "needs_human", "ambiguous", START)
        tasks.record_failure(self.vault, KIND, {"event": 5}, "permanent", "invalid input", START)
        state = taskqueue.load(self.vault)["circuits"][KIND]
        self.assertEqual(state["failures"], 1)
        self.assertFalse(state.get("open_until_ts"))

    def test_legacy_reclassification_is_read_only_until_write_and_runs_only_safe_stages(self):
        callback = Mock(return_value={"sent": True})
        self.adapter(callback, mode="read_only")
        items = []
        for reason in ("timeout", "证据不足", "invalid input", "unknown", "timeout, maybe already sent"):
            payload = {"version": "1", "request": {"event": reason}}
            items.append(tasks.record_failure(self.vault, KIND, payload, "needs_human", reason, START))
        path = taskqueue.queue_path(self.vault)
        before = path.read_bytes()
        self.assertTrue(catchup.due(self.vault, NOW)["retry"])
        tasks.queue_view(self.vault)
        self.assertEqual(path.read_bytes(), before)
        result = catchup.run(self.vault, NOW, config={})
        self.assertEqual(result["jobs"]["retry"]["reclassified"], 5)
        statuses = [self.item(row["key"])["status"] for row in items]
        self.assertEqual(statuses, [tasks.RETRYABLE, tasks.QUARANTINED, tasks.FAILED_PERMANENT,
                                    tasks.QUARANTINED, tasks.QUARANTINED])
        self.assertEqual(self.item(items[1]["key"])["attempts"], 0)
        self.assertEqual(self.item(items[1]["key"])["classification"], "unlinked_evidence")
        callback.assert_not_called()
        after = catchup.run(self.vault, NOW + dt.timedelta(minutes=5), config={})
        self.assertEqual(after["jobs"]["retry"]["reclassified"], 0)
        callback.assert_called_once_with(self.vault, {"event": "timeout"})

    def test_linked_conflict_uses_existing_adjudication_not_technical_retry(self):
        queue.append_conflict(self.vault, "new value", "old value", "revision.md", "env")
        reference = entry_key(queue.read_conflicts(self.vault)[0])
        item = tasks.record_failure(self.vault, "conflict", {"conflict_key": reference},
                                    "needs_human", "conflict", START)
        catchup.run(self.vault, NOW, config={})
        self.assertTrue(queue.quarantine_path(self.vault, reference).exists())
        row = self.item(item["key"])
        self.assertEqual((row["status"], row["attempts"]), (tasks.WAITING_EVIDENCE, 0))
        self.assertFalse(tasks.due(self.vault, START + 86400))

    def test_legacy_post_commit_timeout_is_not_a_replay_instruction(self):
        callback = Mock()
        self.adapter(callback)
        item = tasks.record_failure(self.vault, KIND, {"version": "1", "request": {"event": 1}},
                                    "needs_human", "timeout", START)
        run_retries(self.vault, now=START + 86400)
        self.assertEqual(self.item(item["key"])["classification"], "unsafe_replay")
        callback.assert_not_called()

    def test_check_with_pending_journal_and_due_work_never_claims_or_migrates(self):
        item = self.fail()
        path = journal.journal_path(self.vault)
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text('{"kind":"intent","seq":1,"changes":[]}\n', encoding="utf-8")
        self.assertIsNotNone(journal.pending_intent(self.vault))

        def snapshot():
            paths = [taskqueue.queue_path(self.vault), schedule_state_path(self.vault), path, *self.vault.rglob("*")]
            return {file: file.read_bytes() for file in paths if file.is_file()}

        before = snapshot()
        with patch.object(catchup, "run_retries") as retry, patch.object(dispatch, "run") as doctor, \
                patch.object(catchup, "read_active_config", return_value={"catchup.mode": "check"}), \
                patch.object(catchup.dt, "datetime", wraps=dt.datetime) as clock, redirect_stdout(io.StringIO()) as out:
            clock.now.return_value = NOW + dt.timedelta(minutes=5)
            self.assertEqual(catchup.main(["--vault", str(self.vault), "--json"]), 0)
            self.assertTrue(json.loads(out.getvalue())["retry"])
            retry.assert_not_called()
            doctor.assert_not_called()
        self.assertEqual(self.item(item["key"]), item)
        self.assertEqual(before, snapshot())

    def test_catchup_consumes_only_the_due_archive_stage_once_and_respects_freeze(self):
        archive = canonical_dir(self.vault) / "会话归档" / "daily.md"
        archive.parent.mkdir(exist_ok=True)
        archive.write_text("### 候选长期事实\n- archive example\n", encoding="utf-8")
        with patch.object(archive_handoff, "atomic_create", side_effect=OSError("offline")):
            archive_handoff.handoff_archive_candidates(self.vault, dry_run=False, now=START)
        inbox = submission_dir(self.vault)
        run_retries(self.vault, now=START + 300, frozen={"inbox"})
        self.assertFalse(list(inbox.glob("hermes-*.md")))
        catchup.run(self.vault, NOW + dt.timedelta(seconds=299), config={})
        self.assertFalse(list(inbox.glob("hermes-*.md")))
        result = catchup.run(self.vault, NOW + dt.timedelta(seconds=300), config={})
        self.assertEqual(result["jobs"]["retry"]["ok"], 1)
        self.assertEqual(len(list(inbox.glob("hermes-*.md"))), 1)
        self.assertEqual(run_retries(self.vault, now=START + 600)[0], "nothing_due")

    def test_projection_failure_retries_only_ledger_after_index_committed(self):
        note = canonical_path(self.vault, "env")
        note.write_text("- example\n", encoding="utf-8")
        with patch.object(dispatch, "update_index", wraps=dispatch.update_index) as update, \
                patch.object(dispatch, "refresh_ledger", side_effect=[OSError(), None]) as ledger:
            dispatch.run(self.vault, NOW, Mock(return_value={}))
            run_retries(self.vault, now=START + 299)
            self.assertEqual(ledger.call_count, 1)
            self.assertEqual(run_retries(self.vault, now=START + 300)[1]["ok"], 1)
        update.assert_called_once()
        self.assertEqual(ledger.call_count, 2)

    def test_projection_failure_after_deduplication_retains_post_edit_version(self):
        note = canonical_path(self.vault, "env")
        note.write_text("- example\n- example\n", encoding="utf-8")
        real_update = dispatch.update_index
        with patch.object(repair, "repair_duplicates", wraps=repair.repair_duplicates) as fix, \
                patch.object(dispatch, "update_index", side_effect=OSError()) as update:
            initial = dispatch.run(self.vault, NOW, Mock(return_value={}))
            case = next(row for row in initial['cases'] if row['action'] == 'deduplicate')
            self.assertEqual((case['status'], case['changed']), ('pending-recovery', 1))
            dispatch.run(self.vault, NOW + dt.timedelta(seconds=10), Mock(return_value={}))
            run_retries(self.vault, now=START + 299)
            update.assert_called_once()
            fix.assert_called_once()
        self.assertEqual(note.read_text(encoding="utf-8"), "- example\n")
        with patch.object(dispatch, "update_index", wraps=real_update) as update:
            self.assertEqual(run_retries(self.vault, now=START + 300)[1]["ok"], 1)
            update.assert_called_once_with(self.vault, force=True)
        self.assertFalse(health.doctor(self.vault, refresh=False)["index"]["stale"])
        with patch.object(repair, 'repair_duplicates', side_effect=AssertionError):
            final = dispatch.run(self.vault, NOW + dt.timedelta(seconds=301), Mock(return_value={}))
        verified = next(row for row in final['cases'] if row['action'] == 'deduplicate')
        self.assertEqual((verified['status'], verified['operation']), ('verified', case['operation']))

    def test_claimed_note_is_only_rechecked_even_after_backoff(self):
        note = canonical_path(self.vault, "env")
        note.write_text("- example\n- example\n", encoding="utf-8")
        with patch.object(repair, "repair_duplicates", side_effect=OSError()) as fix:
            dispatch.run(self.vault, NOW, Mock(return_value={}))
            run_retries(self.vault, now=START + 300)
            dispatch.run(self.vault, NOW + dt.timedelta(days=1), Mock(return_value={}))
        fix.assert_called_once()
        self.assertEqual(note.read_text(encoding="utf-8"), "- example\n- example\n")
        row = next(row for row in taskqueue.load(self.vault)["items"].values() if row["kind"] == dispatch.RECHECK)
        self.assertEqual((row["status"], row["attempts"]), (tasks.QUARANTINED, 1))

    def test_vector_retry_revalidates_version_and_skips_changed_work(self):
        report = {"ok": True, "issues": [{"code": "embedding-coverage", "version": "old"}]}
        with patch.object(health, "doctor", return_value=report), patch.object(embed, "configured", return_value=True), \
                patch.object(embed, "circuit_open", return_value=False), \
                patch.object(embed, "embed_missing", return_value={"ok": False}) as embed_missing:
            dispatch.run(self.vault, NOW, Mock(return_value={}))
            report["issues"][0]["version"] = "new"
            run_retries(self.vault, now=START + 300)
        embed_missing.assert_called_once()

    def test_vector_retry_rechecks_before_closure_and_never_resends_committed_rows(self):
        for path in indexed_files(self.vault):
            path.write_text('# Facts\n', encoding='utf-8')
        canonical_path(self.vault, 'env').write_text(''.join(f'- retry fixture {num}\n' for num in range(34)),
                                                     encoding='utf-8')
        with patch.object(embed, 'configured', return_value=True), patch.object(embed, 'circuit_open', return_value=False), \
                patch.object(embed, 'embed_texts', side_effect=[[[1.0]] * 32, TimeoutError()]) as provider:
            first = dispatch.run(self.vault, NOW, Mock(return_value={}))
            self.assertEqual(first['embeddings']['missing'], 2)
            saved = set(provider.call_args_list[0].args[0])
            provider.reset_mock()
            provider.side_effect = lambda lines: [[1.0] for line in lines]
            with patch.object(embed, 'save_vectors', return_value=0):
                self.assertEqual(run_retries(self.vault, now=START + 300)[1]['ok'], 0)
            item, = [row for row in taskqueue.load(self.vault)['items'].values() if row['kind'] == 'doctor:embed']
            self.assertEqual(item['status'], tasks.RETRYABLE)
            self.assertEqual(run_retries(self.vault, now=START + 301)[1]['ok'], 1)
            self.assertEqual(self.item(item['key'])['status'], tasks.DONE)
            run_retries(self.vault, now=START + 600)
            self.assertEqual(provider.call_count, 2)
            for call in provider.call_args_list:
                self.assertEqual(len(call.args[0]), 2)
                self.assertTrue(saved.isdisjoint(call.args[0]))

    def test_vector_retry_obeys_cooldown_and_only_probes_before_recovery(self):
        report = {"ok": True, "issues": [{"code": "embedding-coverage", "version": "old"}]}
        with patch.object(health, "doctor", return_value=report), patch.object(embed, "configured", return_value=True), \
                patch.object(embed, "circuit_open", return_value=False), \
                patch.object(embed, "embed_one", return_value=[1.0]) as probe, \
                patch.object(embed, "embed_missing", return_value={"ok": False}) as project:
            dispatch.run(self.vault, NOW, Mock(return_value={}))
            for offset in (300, 900, 2100, 2699, 2700):
                run_retries(self.vault, now=START + offset)
            self.assertEqual(project.call_count, 3)
            probe.assert_called_once()
            def complete(*args, **kwargs):
                report.update(issues=[], index={'activeVersion': 'old', 'eligibleVectors': 1, 'missingVectors': 0},
                              embeddings={'activeVersion': 'old', 'eligible': 1, 'covered': 1, 'status': 'ready'})
                return {'ok': True, 'embedded': 1}

            project.side_effect = complete
            self.assertEqual(run_retries(self.vault, now=START + 2701)[1]["ok"], 1)
            project.assert_called_with(self.vault, update=False, active_only=True)
