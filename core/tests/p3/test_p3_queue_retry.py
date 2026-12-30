# -*- coding: utf-8 -*-
"""P3: retry queue semantics — idempotency, backoff, cap, human items, atomicity."""
from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p3_support as s  # noqa: E402

from unified_memory.app.lifecycle import tasks  # noqa: E402
from unified_memory.app.lifecycle.adapters import AdapterError  # noqa: E402
from unified_memory.infra import taskqueue  # noqa: E402

KIND = "adapter:fake"
PAYLOAD = {"version": "1", "request": {"event": "promote", "sources": ["a.md"]}}
T0 = 1_800_000_000.0


class RetryQueueTest(unittest.TestCase):
    def setUp(self):
        self.root = s.Root()
        self.addCleanup(self.root.cleanup)
        self.root.pin_in_process(self)
        self.root.seed(submissions=False)
        self.vault = self.root.vault

    def items(self):
        return taskqueue.load(self.vault)["items"]

    def test_no_evidence_attempts_and_delivery_uncertainty_precedes_legacy_text(self):
        item = tasks.record_failure(self.vault, KIND, PAYLOAD, 'needs_human', 'conflict', T0)
        self.assertEqual(item['attempts'], 0)
        before = taskqueue.queue_path(self.vault).read_bytes()
        tasks.due(self.vault, T0 + 3600)
        self.assertEqual(before, taskqueue.queue_path(self.vault).read_bytes())
        tasks.retry(self.vault, key=None, all_due=True, handlers={}, now=T0 + 3600)
        self.assertEqual(self.items()[item['key']]['status'], tasks.QUARANTINED)
        self.assertEqual(self.items()[item['key']]['attempts'], 0)
        sealed = tasks.record_failure(self.vault, KIND, {'invalid': True}, 'permanent', 'invalid', T0)
        self.assertIn('sealed_at', sealed)

    def test_each_attempt_has_a_distinct_receipt_under_one_operation(self):
        first = tasks.record_failure(self.vault, KIND, PAYLOAD, 'transient', 'offline', T0)
        tasks.retry(self.vault, key=first['key'], all_due=False, handlers={KIND: lambda payload: True}, now=T0 + 300)
        history = self.items()[first['key']]['history']
        self.assertEqual([row['result'] for row in history], ['transient', 'done'])
        self.assertEqual(len({row['id'] for row in history}), 2)

    def test_same_failure_twice_is_one_item(self):
        a = tasks.record_failure(self.vault, KIND, PAYLOAD, "transient", "timeout", now=T0)
        b = tasks.record_failure(self.vault, KIND, dict(PAYLOAD), "transient", "timeout", now=T0 + 1)
        self.assertEqual(a["key"], b["key"])
        self.assertEqual(len(self.items()), 1)
        item = self.items()[a["key"]]
        self.assertEqual(item["attempts"], 2)
        self.assertEqual(item["status"], tasks.RETRYABLE)
        self.assertLessEqual(item["first_at"], item["last_attempt_at"])

    def test_backoff_doubles_and_the_cap_makes_it_permanent(self):
        self.assertEqual([tasks.backoff_seconds(n) for n in (1, 2, 3)], [300, 600, 1200])
        self.assertEqual(tasks.backoff_seconds(30), tasks.BACKOFF_CAP_S)
        for n in range(tasks.MAX_ATTEMPTS):
            item = tasks.record_failure(self.vault, KIND, PAYLOAD, "transient", "down", now=T0 + n)
        self.assertEqual(item["status"], tasks.FAILED_PERMANENT)
        self.assertIn("retry cap reached", item["reason"])
        self.assertIsNone(item["next_attempt_after"])

    def test_error_classes_map_to_states(self):
        human = tasks.record_failure(self.vault, KIND, {"x": 1}, "needs_human", "ambiguous", now=T0)
        perm = tasks.record_failure(self.vault, KIND, {"x": 2}, "permanent", "bad input", now=T0)
        self.assertEqual(human["status"], tasks.WAITING_HUMAN)
        self.assertEqual(perm["status"], tasks.FAILED_PERMANENT)

    def test_retry_respects_backoff_then_succeeds_once(self):
        key = tasks.record_failure(self.vault, KIND, PAYLOAD, "transient", "down", now=T0)["key"]
        calls = []
        handlers = {KIND: lambda payload: calls.append(payload)}
        status, data = tasks.retry(self.vault, key=key, all_due=False, handlers=handlers, now=T0 + 10)
        self.assertEqual((status, data["results"][0]["result"], calls), ("nothing_due", "backoff", []))
        status, data = tasks.retry(self.vault, key=key, all_due=False, handlers=handlers, now=T0 + 301)
        self.assertEqual((status, len(calls)), ("ok", 1))
        self.assertEqual(self.items()[key]["status"], tasks.DONE)
        status, data = tasks.retry(self.vault, key=key, all_due=False, handlers=handlers, now=T0 + 9999)
        self.assertEqual(data["results"][0]["result"], "already_done")
        self.assertEqual(len(calls), 1, "a done item never runs again")
        again = tasks.record_failure(self.vault, KIND, PAYLOAD, "transient", "late echo", now=T0 + 10000)
        self.assertEqual(again["status"], tasks.DONE, "a done item is not reopened")

    def test_failed_retry_counts_an_attempt(self):
        key = tasks.record_failure(self.vault, KIND, PAYLOAD, "transient", "down", now=T0)["key"]

        def still_down(_payload):
            raise AdapterError("transient", "still down")
        status, data = tasks.retry(self.vault, key=None, all_due=True, handlers={KIND: still_down}, now=T0 + 400)
        self.assertEqual(status, "failed")
        self.assertEqual(self.items()[key]["attempts"], 2)

    def test_human_and_permanent_items_are_never_retried(self):
        human = tasks.record_failure(self.vault, KIND, {"x": 1}, "needs_human", "ambiguous", now=T0)["key"]
        calls = []
        status, data = tasks.retry(self.vault, key=human, all_due=False,
                                   handlers={KIND: calls.append}, now=T0 + 99999)
        self.assertEqual((data["results"][0]["result"], calls), ("refused", []))
        status, data = tasks.retry(self.vault, key=None, all_due=True, handlers={KIND: calls.append}, now=T0 + 99999)
        self.assertEqual((status, calls), ("nothing_due", []))

    def test_unknown_key_and_missing_handler(self):
        status, data = tasks.retry(self.vault, key="feedfacefeedfacefeedface", all_due=False, handlers={})
        self.assertEqual(status, "failed")
        key = tasks.record_failure(self.vault, "adapter:gone", {"y": 1}, "transient", "x", now=T0)["key"]
        status, data = tasks.retry(self.vault, key=key, all_due=False, handlers={}, now=T0 + 400)
        self.assertEqual(data["results"][0]["result"], "unavailable")
        self.assertEqual(self.items()[key]["attempts"], 1, "an absent handler is not an attempt")

    def test_queue_view_is_read_only_and_shows_other_queues(self):
        tasks.record_failure(self.vault, KIND, PAYLOAD, "transient", "down", now=T0)
        before = s.snapshot(self.root.path / "state", self.vault)
        code, out, _ = s.run_main("queue", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(s.diff(before, s.snapshot(self.root.path / "state", self.vault)), [])
        data = s.envelope(out)["data"]
        self.assertEqual(data["retry_queue"]["counts"], {"retryable": 1})
        self.assertEqual(data["retry_queue"]["items"][0]["payload_keys"], ["request", "version"])
        self.assertIn("conflicts_waiting_human", data)

    def test_save_failure_keeps_the_old_queue_and_leaves_no_temp_file(self):
        tasks.record_failure(self.vault, KIND, PAYLOAD, "transient", "down", now=T0)
        path = taskqueue.queue_path(self.vault)
        before = path.read_bytes()
        with mock.patch("unified_memory.infra.vault.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                tasks.record_failure(self.vault, KIND, {"other": 1}, "transient", "down", now=T0)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual([p.name for p in path.parent.iterdir() if p.name.endswith(".tmp")], [])

    def test_concurrent_failures_do_not_lose_updates(self):
        def worker(i):
            tasks.record_failure(self.vault, KIND, PAYLOAD, "transient", f"t{i}", now=T0)
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        item = next(iter(self.items().values()))
        self.assertEqual(item["attempts"], 4)
        self.assertEqual(item["status"], tasks.FAILED_PERMANENT if 4 >= tasks.MAX_ATTEMPTS else tasks.RETRYABLE)

    def test_retry_cli_requires_a_target_or_confirmation(self):
        self.assertEqual(s.run_main("retry")[0], 2)
        self.assertEqual(s.run_main("retry", "--all-due")[0], 2)
        self.assertEqual(s.run_main("retry", "--all-due", "--yes", "--json")[0], 0)


if __name__ == "__main__":
    unittest.main()
