"""Background doctor dispatch, persistence, guarded writes and snapshot reads."""
import datetime as dt
import io
import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import catchup, memory
from unified_memory.app.maintain import dispatch, health, repair
from unified_memory.infra import journal
from unified_memory.infra.providers import embed
from unified_memory.infra.store import get_conn, index_db_for, lexical_search, update_index
from unified_memory.infra.vault import canonical_path, situation_dir, submission_dir


NOW = dt.datetime(2026, 12, 28, 12)


def diagnosis(*issues):
    return {"ok": True, "issues": [{"severity": "warn", **issue} for issue in issues]}


def case_for(result, code):
    return next(case for case in result["cases"] if case["code"] == code)


class DispatchTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        provider = patch.object(embed, "configured", return_value=False)
        self.configured = provider.start()
        self.addCleanup(provider.stop)
        self.govern = Mock(return_value={})
        self.note = canonical_path(self.vault, "env")

    def patrol(self, now=NOW):
        return dispatch.run(self.vault, now, self.govern)

    def test_route_matrix_confirms_and_claims_each_version_once_without_replaying_body_edits(self):
        matrix = {
            'index-stale': ('repair', 'refresh-index'), 'index-bloat': ('repair', 'vacuum'),
            'index-unreadable': ('guard', 'freeze'), 'embedding-coverage': ('repair', 'embed'),
            'duplicate-facts': ('repair', 'deduplicate'), 'inbox-stale': ('governance', 'promote'),
            'conflicts-pending': ('governance', 'adjudicate'), 'conflicts-stale': ('governance', 'adjudicate'),
            'fact-drift': ('governance', 'verify-drift'), 'drift': ('governance', 'verify-drift'),
            'sync-conflict-copies': ('guard', 'freeze'), 'unclassified-facts': ('review', 'review-classification'),
            'unindexed-notes': ('review', 'review-scope'), 'orphan-indexes': ('review', 'review-retention'),
        }
        self.assertEqual(set(matrix), set(dispatch.ROUTES))
        original = self.note.read_bytes() if self.note.exists() else None
        for code, (executor, action) in matrix.items():
            report = diagnosis({'code': code, 'version': 'fixed'})
            report.update(documents={str(self.note): 'fixed'}, canonical={
                'duplicateLines': [{'path': str(self.note)}], 'conflictCopies': [self.note.stem + '-copy.md']})
            path = dispatch.state_path(self.vault).parent / (code + '.json')
            self.govern.reset_mock()
            self.govern.return_value = {action: 'ran'}
            with self.subTest(code=code), patch.object(dispatch, 'state_path', return_value=path), \
                    patch.object(health, 'doctor', return_value=report), patch.object(embed, 'circuit_open', return_value=False), \
                    patch.object(dispatch, '_attempt', return_value='reviewed' if executor == 'review' else 'ran') as execute, \
                    patch.object(dispatch, '_receipt'):
                first = case_for(self.patrol(), code)
                second = case_for(self.patrol(), code)
                self.assertEqual((first['executor'], first['action']), (executor, action))
                self.assertEqual(first['incidentId'], second['incidentId'])
                self.assertEqual(first['since'], second['since'])
                self.assertIsNotNone(first['since'])
                self.assertEqual(execute.call_count, int(executor in ('review', 'repair')))
                self.assertEqual(self.govern.call_args_list[0].args[0], {action} if executor == 'governance' else set())
                self.assertFalse(self.govern.call_args_list[1].args[0])
                if executor == 'guard':
                    self.assertTrue(self.govern.call_args_list[0].args[1])
                    self.assertEqual(first['status'], 'frozen')
                elif executor == 'review':
                    self.assertEqual(first['status'], dispatch.REVIEWS[action])
                else:
                    self.assertEqual(first['status'], 'pending')
        self.assertEqual(self.note.read_bytes() if self.note.exists() else None, original)

    def test_same_target_recurrence_has_a_new_incident_and_legacy_start_is_not_invented(self):
        issue = diagnosis({'code': 'unfamiliar', 'object': 'index'})
        with patch.object(health, 'doctor', return_value=issue):
            first = case_for(self.patrol(), 'unfamiliar')
            repeated = case_for(self.patrol(), 'unfamiliar')
        self.assertEqual(first['since'], repeated['since'])
        with patch.object(health, 'doctor', return_value=diagnosis()):
            self.assertEqual(case_for(self.patrol(), 'unfamiliar')['status'], 'not-reproduced')
        with patch.object(health, 'doctor', return_value=issue):
            reopened = case_for(self.patrol(), 'unfamiliar')
            self.assertNotEqual(first['incidentId'], reopened['incidentId'])
            state = dispatch._load(self.vault)
            case = next(iter(state['cases'].values()))
            for key in ('incidentId', 'since', 'firstSeen'):
                case.pop(key, None)
            dispatch._save(self.vault, state)
            self.assertIsNone(case_for(self.patrol(), 'unfamiliar')['since'])

    def test_receipts_do_not_move_between_objects_versions_or_attempts(self):
        before = diagnosis({'code': 'index-bloat', 'object': 'first', 'version': 'one'},
                           {'code': 'index-bloat', 'object': 'second', 'version': 'one'})
        with patch.object(health, 'doctor', side_effect=[before, before, diagnosis()]), \
                patch.object(dispatch, 'vacuum_index', side_effect=[True, False]):
            first, second = self.patrol()['cases']
        self.assertEqual(dispatch._incident(first)['verdict'], 'verified')
        self.assertNotEqual(dispatch._incident(second)['verdict'], 'verified')
        for wrong in ({'receipt': second['receipt']}, {'version': 'other'}, {'attemptId': 'late'}, {'recheckedAttempt': 'early'}):
            self.assertNotEqual(dispatch._incident({**first, **wrong})['verdict'], 'verified')

    def test_interrupted_publication_preserves_last_bytes_and_marks_them_unavailable_until_replaced(self):
        self.assertTrue(self.patrol()['published'])
        path = dispatch.projection_path(self.vault)
        before = path.read_bytes()
        write = dispatch.atomic_write

        def interrupt(target, text):
            if target == path:
                raise OSError('replace interrupted')
            write(target, text)

        with patch.object(dispatch, 'atomic_write', side_effect=interrupt):
            self.assertFalse(self.patrol()['published'])
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(path.with_suffix('.pending').is_file())
        self.assertTrue(self.patrol()['published'])
        self.assertFalse(path.with_suffix('.pending').exists())
        self.assertNotEqual(before, path.read_bytes())

    def test_check_receipts_use_real_completion_time_and_keep_the_trusted_snapshot_on_failure(self):
        before = dt.datetime.now(dt.timezone.utc) - dt.timedelta(milliseconds=1)
        check = self.patrol()['check']
        trusted = dispatch.snapshot(self.vault)
        self.assertEqual((trusted['checkedAt'], trusted['runId']), (check['finishedAt'], check['runId']))
        self.assertGreaterEqual(dt.datetime.fromisoformat(check['finishedAt']), before)
        with patch.object(health, 'doctor', side_effect=OSError('unavailable')), self.assertRaises(OSError) as caught:
            self.patrol()
        failure = caught.exception.check_receipt
        self.assertNotEqual(failure['runId'], check['runId'])
        self.assertEqual(failure['result'], 'failed')
        self.assertGreaterEqual(dt.datetime.fromisoformat(failure['finishedAt']), before)
        self.assertLessEqual(dt.datetime.fromisoformat(failure['finishedAt']), dt.datetime.now(dt.timezone.utc))
        self.assertEqual(dispatch.snapshot(self.vault), trusted)

    def test_interrupted_check_does_not_advance_or_issue_a_terminal_receipt(self):
        self.patrol()
        trusted = dispatch.snapshot(self.vault)
        with patch.object(health, 'doctor', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt) as caught:
            self.patrol()
        self.assertFalse(hasattr(caught.exception, 'check_receipt'))
        self.assertEqual(dispatch.snapshot(self.vault), trusted)

    def test_projection_gap_measured_without_writing_then_rebuilt(self):
        self.note.write_text("- new projection entry\n", encoding="utf-8")
        path = index_db_for(self.vault)
        before = path.read_bytes() if path.exists() else None
        first = health.doctor(self.vault, refresh=False)
        self.assertIn("index-stale", [row["code"] for row in first["issues"]])
        self.assertEqual(before, path.read_bytes() if path.exists() else None)
        with patch.object(dispatch, "update_index", wraps=update_index) as refresh:
            result = self.patrol()
            self.patrol(NOW + dt.timedelta(days=1))
        refresh.assert_called_once_with(self.vault, force=True)
        case = case_for(result, "index-stale")
        self.assertEqual((case["status"], case["after"], case["added"]), ("verified", 0, []))
        self.assertGreater(case["before"], 0)

    def test_catchup_recovers_missing_index_entry_and_persists_verification(self):
        baseline = "- shipment schedule ^c-0123456789abcdef\n"
        self.note.write_text(baseline, encoding="utf-8")
        catchup.run(self.vault, NOW, config={})
        self.note.write_text(baseline + "- shipment manifest ^c-fedcba9876543210\n", encoding="utf-8")
        original = self.note.read_bytes()
        before = lexical_search(self.vault, "shipment")
        self.assertEqual([row["line"] for row in before], ["shipment schedule"])

        report = catchup.run(self.vault, NOW + dt.timedelta(minutes=1), config={})
        after = lexical_search(self.vault, "shipment")
        self.assertCountEqual([row["line"] for row in after], ["shipment schedule", "shipment manifest"])
        self.assertEqual(self.note.read_bytes(), original)
        case = case_for(report["jobs"]["doctor"], "index-stale")
        self.assertEqual((case["action"], case["status"]), ("refresh-index", "verified"))
        self.assertGreater(case["before"], 0)
        self.assertEqual((case["after"], case["added"]), (0, []))
        state = json.loads(dispatch.state_path(self.vault).read_text(encoding="utf-8"))
        saved, = (item for item in state["cases"].values()
                  if item["code"] == "index-stale" and item["version"] == case["version"])
        self.assertEqual((saved["checkedAt"], saved["status"]), (case["checkedAt"], "verified"))

    def _shipment_hits(self):
        return [row['line'] for row in lexical_search(self.vault, 'shipment')]

    def _index_interrupted_rewrite(self):
        from unified_memory.domain.model import Change, ChangeSet
        from unified_memory.infra import vault

        original = '- shipment schedule ^c-0123456789abcdef\n'
        revised = '- shipment destination ^c-fedcba9876543210\n'
        self.note.write_bytes(original.encode('utf-8'))
        catchup.run(self.vault, NOW, config={})

        self.assertEqual(self._shipment_hits(), ['shipment schedule'])
        change = Change(op='rewrite_doc', doc=self.note, before_text=original, after_text=revised)
        changeset = ChangeSet(actor='test', reason='rollback', changes=(change,))
        with patch.object(vault, '_journal_write_commit', side_effect=RuntimeError('interrupted')):
            with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                vault.apply(self.vault, changeset)
        update_index(self.vault, force=True)
        self.assertEqual(self._shipment_hits(), ['shipment destination'])
        self.assertIsNotNone(journal.pending_intent(self.vault))
        return original

    def test_catchup_restores_search_results_after_journal_rollback(self):
        original = self._index_interrupted_rewrite()
        self.assertEqual(journal.recover(self.vault)['restored'], 1)
        self.assertEqual(self.note.read_bytes(), original.encode('utf-8'))
        self.assertEqual(self._shipment_hits(), ['shipment destination'])
        catchup.run(self.vault, NOW + dt.timedelta(minutes=1), config={})
        self.assertEqual(self._shipment_hits(), ['shipment schedule'])
        self.assertEqual(self.note.read_bytes(), original.encode('utf-8'))

    def test_same_day_promotion_recovers_pending_rewrite_before_appending(self):
        original = self._index_interrupted_rewrite()
        source = submission_dir(self.vault) / 'tester-20261028-01.md'
        fact = '备份目录是 C:/example/backups'
        source.write_text(f'- {fact}\n', encoding='utf-8')

        catchup.run(self.vault, NOW + dt.timedelta(minutes=1), config={})

        self.assertIsNone(journal.pending_intent(self.vault))
        self.assertFalse(source.exists())
        text = self.note.read_text(encoding='utf-8')
        self.assertIn(original, text)
        self.assertNotIn('shipment destination', text)
        self.assertEqual(text.count(fact), 1)
        self.assertEqual(self._shipment_hits(), ['shipment schedule'])

    def test_idle_patrol_recovers_pending_rewrite_before_index_check(self):
        original = self._index_interrupted_rewrite()
        report = catchup.run(self.vault, NOW + dt.timedelta(minutes=1), config={})

        self.assertEqual(report['jobs']['promote']['status'], 'skipped')
        self.assertIsNone(journal.pending_intent(self.vault))
        self.assertEqual(self.note.read_bytes(), original.encode('utf-8'))
        self.assertEqual(self._shipment_hits(), ['shipment schedule'])

    def test_idle_patrol_preserves_external_edit_and_pending_intent(self):
        self._index_interrupted_rewrite()
        pending = journal.pending_intent(self.vault)
        external = b'- shipment amended externally\n'
        self.note.write_bytes(external)
        with patch.object(health, 'doctor') as doctor:
            report = catchup.run(self.vault, NOW + dt.timedelta(minutes=1), config={})

        self.assertEqual(report['jobs']['doctor']['status'], 'failed')
        doctor.assert_not_called()
        self.assertEqual(self.note.read_bytes(), external)
        self.assertEqual(journal.pending_intent(self.vault), pending)

    def test_backed_up_duplicate_not_different_sources_history_or_templates(self):
        text = ("- identical fact\n- identical fact\n- 示例：keep\n- source ^c-11111111\n"
                "- source ^c-22222222\n## history\n- identical fact\n## 已取代\n- old\n- old\n")
        self.note.write_text(text, encoding="utf-8")
        self.patrol()
        backups = list(situation_dir(self.vault).glob("_repair_backup_*/*.md"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), text)
        self.assertEqual(self.note.read_text(encoding="utf-8"), text.removeprefix("- identical fact\n"))
        saved = dispatch.state_path(self.vault).read_text(encoding="utf-8")
        self.assertNotIn("identical fact", saved)
        self.assertNotIn(str(self.vault), saved)

    def test_only_confirmed_version_may_be_written(self):
        self.note.write_text("- original\n- original\n", encoding="utf-8")
        real = health.doctor
        calls = []

        def change_between_checks(vault, **kwargs):
            if not calls:
                calls.append(True)
                report = real(vault, **kwargs)
                self.note.write_text("- replacement\n- replacement\n", encoding="utf-8")
                return report
            return real(vault, **kwargs)

        with patch.object(health, "doctor", side_effect=change_between_checks), \
                patch.object(repair, "repair_duplicates") as fix:
            self.patrol()
        fix.assert_not_called()
        self.assertEqual(self.note.read_text(encoding="utf-8").count("replacement"), 2)
        self.patrol()
        self.assertEqual(self.note.read_text(encoding="utf-8").count("replacement"), 1)

    def test_retry_same_object_only_on_new_content_not_clock_or_other_edit(self):
        self.note.write_text("- one\n- one\n", encoding="utf-8")
        with patch.object(repair, "repair_duplicates", side_effect=OSError("synthetic")) as fix:
            first = self.patrol()
            self.assertEqual(case_for(first, "duplicate-facts")["status"], "failed")
            canonical_path(self.vault, "prefs").write_text("- unrelated\n", encoding="utf-8")
            self.patrol(NOW + dt.timedelta(days=1))
            self.assertEqual(fix.call_count, 1)
            self.note.write_text("- two\n- two\n", encoding="utf-8")
            self.patrol(NOW + dt.timedelta(days=2))
            self.assertEqual(fix.call_count, 2)

    def test_concurrent_patrol_cannot_double_claim(self):
        same = diagnosis({"code": "index-bloat", "version": "old"})
        with patch.object(health, "doctor", return_value=same), \
                patch.object(dispatch, "vacuum_index", return_value=True) as vacuum, \
                ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self.patrol, (NOW, NOW)))
        vacuum.assert_called_once_with(self.vault)

    def test_lock_timeout_does_not_bypass_the_active_workers_freezes(self):
        with patch.object(dispatch, "file_lock", side_effect=TimeoutError), \
                patch.object(catchup, "_govern") as govern:
            result = catchup.run(self.vault, NOW, config={})
        govern.assert_not_called()
        self.assertEqual(result["jobs"]["doctor"]["status"], "failed")
        self.assertEqual(result["jobs"]["promote"]["status"], "skipped")

    def test_interrupted_attempt_is_durable_before_effect(self):
        same = diagnosis({"code": "index-bloat", "version": "old"})
        with patch.object(health, "doctor", return_value=same), \
                patch.object(dispatch, "vacuum_index", side_effect=KeyboardInterrupt) as vacuum:
            with self.assertRaises(KeyboardInterrupt):
                self.patrol()
            self.assertEqual(case_for(self.patrol(), "index-bloat")["status"], "pending")
        vacuum.assert_called_once()

    def test_not_reproduced_is_not_a_repair(self):
        first = diagnosis({"code": "index-bloat", "hint": "not an action"})
        with patch.object(health, "doctor", side_effect=[first, diagnosis(), diagnosis()]), \
                patch.object(dispatch, "vacuum_index") as vacuum:
            case = case_for(self.patrol(), "index-bloat")
        self.assertEqual(case["status"], "not-reproduced")
        self.assertFalse(case["attempted"])
        vacuum.assert_not_called()

    def test_recheck_tracks_new_object_even_for_an_existing_code(self):
        original = {"code": "index-bloat", "version": 1}
        known = {"code": "unknown-projection", "object": "archive"}
        before = diagnosis(original, known)
        after = diagnosis(known, {**known, "object": "index"})
        with patch.object(health, "doctor", side_effect=[before, before, after, after, after, after,
                                                         diagnosis(), diagnosis()]), \
                patch.object(dispatch, "vacuum_index", return_value=True) as vacuum:
            result = case_for(self.patrol(), "index-bloat")
            self.assertEqual((result["after"], result["status"], result["added"]), (0, "pending", [known["code"]]))
            self.assertEqual(case_for(self.patrol(), "index-bloat")["status"], "pending")
            final = case_for(self.patrol(NOW + dt.timedelta(days=1)), "index-bloat")
            self.assertEqual(final["status"], "verified")
        vacuum.assert_called_once()

    def test_failure_of_recheck_preserves_snapshot_and_claim(self):
        self.patrol()
        trusted = dispatch.snapshot(self.vault)
        before = diagnosis({"code": "index-bloat"})
        with patch.object(health, "doctor", side_effect=[before, before, OSError(), before, before, before]), \
                patch.object(dispatch, "vacuum_index", return_value=True) as vacuum:
            with self.assertRaises(OSError):
                self.patrol()
            self.assertEqual(dispatch.snapshot(self.vault), trusted)
            self.assertEqual(case_for(self.patrol(), "index-bloat")["status"], "pending")
        vacuum.assert_called_once()

    def test_unknown_freezes_only_named_note_not_other_repairs(self):
        other = canonical_path(self.vault, "prefs")
        for path in (self.note, other):
            path.write_text("- fact\n- fact\n", encoding="utf-8")
        real = health.doctor

        def augmented(vault, **kwargs):
            report = real(vault, **kwargs)
            report["issues"].append({"code": "unknown-note", "object": self.note.name,
                                     "scope": "canonical", "hint": "not an instruction"})
            return report

        with patch.object(health, "doctor", side_effect=augmented):
            result = self.patrol()
        self.assertEqual(case_for(result, "unknown-note")["status"], "frozen")
        self.assertEqual(other.read_text(encoding="utf-8"), "- fact\n")
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- fact\n- fact\n")
        self.assertNotIn("not an instruction", dispatch.state_path(self.vault).read_text(encoding="utf-8"))
        self.patrol()
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- fact\n")

    def test_unknown_index_anomaly_blocks_fixed_action_but_not_governance(self):
        current = diagnosis({"code": "index-bloat"}, {"code": "unknown", "scope": "index"},
                            {"code": "inbox-stale"}, {"code": "conflicts-stale"}, {"code": "conflicts-pending"})
        with patch.object(health, "doctor", return_value=current), patch.object(dispatch, "vacuum_index") as vacuum:
            result = self.patrol()
        self.govern.assert_called_once_with({"promote", "adjudicate"}, {"index"})
        self.assertEqual(case_for(result, "index-bloat")["status"], "blocked")
        vacuum.assert_not_called()

    def test_real_vector_gap_requires_full_coverage_not_threshold(self):
        self.configured.return_value = True
        self.note.write_text("- active sample entry\n## 已取代\n- inactive sample entry\n", encoding="utf-8")
        update_index(self.vault)
        with patch.object(embed, "circuit_open", return_value=False), \
                patch.object(embed, "embed_texts", side_effect=lambda lines: [[0.5, 1.0] for line in lines]) as provider:
            result = self.patrol()
        self.assertEqual(case_for(result, "embedding-coverage")["status"], "verified")
        inputs = [line for call in provider.call_args_list for line in call.args[0]]
        self.assertTrue(any("active sample entry" in line for line in inputs))
        self.assertFalse(any("inactive sample entry" in line for line in inputs))

    def test_cleanup_requires_independent_gap_and_no_new_findings(self):
        self.note.write_text('- exact\n- exact\n', encoding='utf-8')
        update_index(self.vault)
        doctor = health.doctor

        def recheck(vault, **kwargs):
            report = doctor(vault, **kwargs)
            if self.note.read_bytes() == b'- exact\n':
                report['issues'].append({'code': 'new-anomaly', 'object': 'independent'})
            return report

        with patch.object(repair, 'repair_duplicates', wraps=repair.repair_duplicates) as edit:
            with patch.object(health, 'doctor', side_effect=recheck):
                case = case_for(self.patrol(), 'duplicate-facts')
                self.assertEqual((case['changed'], case['after'], case['status']), (1, 0, 'pending'))
                self.assertIn('new-anomaly', case['added'])
                self.assertEqual(case_for(self.patrol(), 'duplicate-facts')['status'], 'pending')
            self.assertEqual(case_for(self.patrol(), 'duplicate-facts')['status'], 'verified')
            edit.assert_called_once()

    def test_recheck_error_freezes_prior_cleanup_without_rewriting(self):
        self.note.write_text('- freeze\n- freeze\n', encoding='utf-8')
        update_index(self.vault)
        doctor = health.doctor

        def fail_after_write(vault, **kwargs):
            if self.note.read_bytes() == b'- freeze\n':
                raise OSError('independent diagnosis interrupted')
            return doctor(vault, **kwargs)

        with patch.object(repair, 'repair_duplicates', wraps=repair.repair_duplicates) as edit:
            with patch.object(health, 'doctor', side_effect=fail_after_write), self.assertRaises(OSError):
                self.patrol()
            cases = dispatch._load(self.vault)['cases'].values()
            case = next(row for row in cases if row['action'] == 'deduplicate')
            self.assertEqual(case['status'], 'pending-recovery')
            self.assertIsNone(case['after'])
            self.assertEqual(case_for(self.patrol(), 'duplicate-facts')['status'], 'verified')
            self.assertIn(str(self.note), self.govern.call_args.args[1])
            edit.assert_called_once()

    def test_same_problem_on_changed_version_is_not_a_second_permission(self):
        self.note.write_text('- repeat\n- repeat\n', encoding='utf-8')
        update_index(self.vault)

        def later_edit(*args):
            self.note.write_text('- repeat\n- repeat\n- later\n', encoding='utf-8')
            return {}

        with patch.object(repair, 'repair_duplicates', wraps=repair.repair_duplicates) as edit:
            first = dispatch.run(self.vault, NOW, later_edit)
            case = next(row for row in first['cases'] if row.get('changed'))
            self.assertEqual((case['status'], case['after']), ('pending', 1))
            self.patrol(NOW + dt.timedelta(days=1))
            edit.assert_called_once()
        self.assertEqual(self.note.read_bytes(), b'- repeat\n- repeat\n- later\n')

    def test_catchup_routes_stale_inbox_despite_daily_stamp(self):
        catchup.run(self.vault, NOW, config={})
        note = submission_dir(self.vault) / "dsh-20261220-120000-01.md"
        note.write_text("- the staging server runs on 127.0.0.1:8080\n", encoding="utf-8")
        old = time.time() - 10 * 86400
        os.utime(note, (old, old))
        report = catchup.run(self.vault, NOW, config={})
        self.assertEqual(report["jobs"]["promote"]["status"], "ran")
        self.assertFalse(note.exists())
        self.assertEqual(case_for(report["jobs"]["doctor"], "inbox-stale")["action"], "promote")

    def test_catchup_rechecks_projection_after_initial_id_backfill(self):
        self.note.write_text("- new projection entry\n", encoding="utf-8")
        report = catchup.run(self.vault, NOW, config={})
        self.assertGreater(report["backfill"]["lines"], 0)
        self.assertEqual(case_for(report["jobs"]["doctor"], "index-stale")["status"], "verified")
        self.assertNotIn("index-stale", [item["code"] for item in dispatch.snapshot(self.vault)["issues"]])

    def test_unknown_freeze_survives_failed_scan_but_not_clean_recheck(self):
        unknown = diagnosis({"code": "unknown-input", "scope": "inbox"})
        with patch.object(health, "doctor", side_effect=[unknown, unknown, unknown, OSError()]), \
                patch.object(catchup.promoter, "auto_promote_outcome") as promote:
            first = catchup.run(self.vault, NOW, config={})
            self.assertEqual(first["jobs"]["promote"]["status"], "frozen")
            self.assertEqual(first["jobs"]["forget"]["status"], "ran")
            second = catchup.run(self.vault, NOW, config={})
            self.assertEqual(second["jobs"]["promote"]["status"], "frozen")
            self.assertEqual(second["jobs"]["doctor"]["status"], "failed")
            promote.assert_not_called()
        normal = catchup.run(self.vault, NOW, config={})
        self.assertEqual(normal["jobs"]["promote"]["status"], "ran")

    def test_freezing_one_note_allows_other_backfill_and_thaw(self):
        other = canonical_path(self.vault, "prefs")
        for path in (self.note, other):
            path.write_text("- active entry\n", encoding="utf-8")
        unknown = diagnosis({"code": "unknown-document", "object": self.note.name})
        with patch.object(health, "doctor", return_value=unknown):
            catchup.run(self.vault, NOW, config={})
        self.assertEqual(self.note.read_text(encoding="utf-8"), "- active entry\n")
        self.assertIn("^c-", other.read_text(encoding="utf-8"))
        catchup.run(self.vault, NOW, config={})
        self.assertIn("^c-", self.note.read_text(encoding="utf-8"))

    def test_partial_coverage_is_not_closed_when_alarm_disappears(self):
        start = diagnosis({"code": "embedding-coverage", "count": 3})
        end = dict(diagnosis(), index={"missingVectors": 1})
        with patch.object(health, "doctor", side_effect=[start, start, end]), \
                patch.object(embed, "circuit_open", return_value=False), \
                patch.object(embed, "embed_missing", return_value={"ok": True, "embedded": 2}):
            case = case_for(self.patrol(), "embedding-coverage")
        self.assertEqual((case["before"], case["after"], case["status"]), (3, 1, "pending"))

    def test_unmeasured_coverage_cannot_verify_a_successful_execution(self):
        start = diagnosis({'code': 'embedding-coverage', 'count': 2, 'version': 'initial'})
        end = dict(diagnosis(), index={'missingVectors': None}, embeddings={'status': 'degraded'})
        with patch.object(health, 'doctor', side_effect=[start, start, start, end]), \
                patch.object(embed, 'circuit_open', return_value=False), \
                patch.object(embed, 'embed_missing', return_value={'ok': True, 'embedded': 2}) as worker:
            case = case_for(self.patrol(), 'embedding-coverage')
        worker.assert_called_once()
        self.assertEqual((case['status'], case['after']), ('pending', None))

    def test_index_logic_change_requires_refresh_before_any_vector_request(self):
        self.configured.return_value = True
        self.note.write_text('- check version first\n', encoding='utf-8')
        update_index(self.vault)
        with get_conn(self.vault) as conn:
            conn.execute("UPDATE index_meta SET value = 'obsolete' WHERE key = 'logic_version'")
        self.assertEqual(health.doctor(self.vault, refresh=False)['embeddings']['reason'], 'index-stale')
        calls = []

        def refresh(*args, **kwargs):
            calls.append('refresh')
            return update_index(*args, **kwargs)

        def project(lines):
            calls.append('project')
            return [[1.0] for line in lines]

        with patch.object(dispatch, 'update_index', side_effect=refresh), \
                patch.object(embed, 'circuit_open', return_value=False), patch.object(embed, 'embed_texts', side_effect=project):
            result = self.patrol()
            self.assertEqual(calls[0], 'refresh')
            self.assertEqual(case_for(result, 'embedding-coverage')['status'], 'verified')
            self.assertEqual(result['embeddings']['missing'], 0)
            before = list(calls)
            self.patrol()
            self.assertEqual(calls, before)

    def test_snapshot_read_and_due_never_run_doctor_or_write(self):
        with patch.object(health, "doctor", side_effect=AssertionError):
            catchup.due(self.vault, NOW)
            with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit):
                memory.main(["doctor", "--snapshot", "--json"])
            self.assertFalse(json.loads(output.getvalue())["data"]["available"])
            self.assertFalse(dispatch.state_path(self.vault).exists())
        catchup.run(self.vault, NOW, config={})
        path = dispatch.state_path(self.vault)
        previous = path.stat().st_mtime_ns
        with patch.object(health, "doctor", side_effect=AssertionError):
            for _ in range(2):
                with redirect_stdout(io.StringIO()) as output:
                    memory.main(["doctor", "--snapshot", "--json"])
                self.assertEqual(json.loads(output.getvalue())["data"], dispatch.snapshot(self.vault))
        self.assertEqual(previous, path.stat().st_mtime_ns)
