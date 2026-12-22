# -*- coding: utf-8 -*-
"""Wiring-level end-to-end checks for the P1 Hermes adapter.

A promoter (the synthetic fixture by default; a real-script copy when
``UNIFIED_MEMORY_HERMES_PROMOTER`` names one) is installed in a temporary
Hermes home and wired with ``promoter_wiring.render_wired`` -- both ``main()``
and ``run()`` delegate to the adapter -- then driven through its own
``main()``.  Vault, Hermes home, state, journal, submission inbox and daily
archive are temporary; TDAI never leaves the process.

These are fixture tests of the future wiring, not production verification.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "core"))
sys.path.insert(0, str(REPO / "integrations" / "hermes"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_promoter_fixture as fixture  # noqa: E402
import hermes_run_adapter as adapter  # noqa: E402
import unclassified_handoff as handoff  # noqa: E402
from unified_memory.infra import journal as infra_journal  # noqa: E402
from unified_memory.infra import vault as infra_vault  # noqa: E402


NORMAL_FACT = "长期配置：归档目录固定在 C:\\Users\\test-user\\ExampleVault\\50-Agent-Context。"
UNCLASSIFIED_FACT = "长期保留：跨会话里对同一对象的称呼保持一致，避免每次重新询问。"
UNCLASSIFIED_FACT_2 = "长期保留：同类任务完成后统一使用同一套命名口径，避免反复解释。"
DIGEST_FACT = "长期配置：digest 产出的提交目录固定在 Agent提交区 根目录。"
CONFLICT_FACT = "长期规则：用户偏好不喜欢简洁回复，喜欢详细长回复。"
CONFLICT_EXISTING = "- 长期规则：用户偏好喜欢简洁回复，不喜欢详细长回复。（写入 2026-12-01｜来源：测试）"
PENDING_ENTRY_KEYS = set(adapter.PENDING_ENTRY_FIELDS)


class _IsolatedHermes(unittest.TestCase):
    """Temp Hermes home + vault + journal with an installed promoter."""

    wired = True

    def setUp(self):
        self.root = fixture.make_root("p1-wiring-e2e-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.env = fixture.isolated_env(self.root)
        self._env = patch.dict(os.environ, self.env)
        self._env.start()
        self.addCleanup(self._env.stop)
        self.vault = self.root / "vault"
        self.journal_dir = self.root / "journal"
        self.script = fixture.install_promoter(self.root, wired=self.wired)
        name = f"p1_wired_promoter_{id(self)}"
        self.hm = fixture.load_promoter(self.script, self.root, self.env, name)
        self.addCleanup(sys.modules.pop, name, None)
        self.digest_calls = []

        def fake_digest(vault=None, limit=8, dry_run=False):
            self.digest_calls.append({"limit": limit, "dry_run": dry_run})
            return {"ok": True, "fake": True}

        self.hm.run_digest = fake_digest
        self.hm.SUBMISSION_DONE.mkdir(parents=True, exist_ok=True)
        self.hm.ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        self.fallback = self.vault / "50-Agent-Context" / "情境信息" / "未归类事实.md"
        self.preference = self.vault / "50-Agent-Context" / "我的偏好摘要.md"

    # -- helpers ---------------------------------------------------------

    def _main(self, *args, digest=False):
        argv = ["--days", "2", *args]
        if not digest:
            argv.insert(0, "--no-digest")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.hm.main(argv)
        return code, json.loads(out.getvalue())

    def _submit(self, name, lines):
        path = self.hm.SUBMISSION_DIR / name
        path.write_text("".join(f"- {line}\n" for line in lines), encoding="utf-8")
        return path

    def _daily(self, name, turns):
        path = self.hm.ARCHIVE_DIR / name
        body = f"# Hermes 自动会话归档 {Path(name).stem}\n\n> 自动由 post_llm_call hook 写入。\n"
        for event_id, fact in turns:
            body += (
                f"\n## 12:00:00 turn `{event_id}`\n"
                "### 候选长期事实 / 待整理重点\n"
                f"- {fact}\n"
            )
        path.write_text(body, encoding="utf-8")
        return path

    def _key(self, path):
        return f"{Path(path).parent.name}/{Path(path).name}"

    def _age_out(self, path, days=10):
        old = time.time() - days * 86400
        os.utime(path, (old, old))
        self.assertNotIn(path, list(self.hm.iter_recent_daily_files(2)))

    def _state(self):
        if not self.hm.STATE.exists():
            return {"processed_event_ids": []}
        return json.loads(self.hm.STATE.read_text(encoding="utf-8"))

    def _processed(self):
        return self._state().get("processed_event_ids", [])

    def _pending(self):
        return self._state().get("pending_daily_sources", {})

    def _fallback_text(self):
        return self.fallback.read_text(encoding="utf-8") if self.fallback.exists() else ""

    def _canonical_text(self):
        parts = []
        raw_dirs = {"Agent提交区", Path(self.hm.ARCHIVE_DIR).name}
        for path in sorted(self.vault.rglob("*.md")):
            if raw_dirs & set(path.parts):
                continue
            if path.name in ("事实冲突待裁决.md", "事实冲突已裁决.md"):
                continue
            parts.append(path.read_text(encoding="utf-8"))
        return "\n".join(parts)

    def _where(self, fact):
        return {
            str(path.relative_to(self.vault)): path.read_text(encoding="utf-8").count(fact)
            for path in self.vault.rglob("*.md")
            if fact in path.read_text(encoding="utf-8")
        }

    def _snapshot(self):
        return {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        }

    def _tdai_messages(self):
        return [m["content"] for _, payload in self.hm.TDAI_SENT for m in payload.get("messages", [])]

    def _seed_conflict(self):
        self.preference.write_text(
            self.preference.read_text(encoding="utf-8").rstrip() + "\n" + CONFLICT_EXISTING + "\n",
            encoding="utf-8",
        )

    def assert_state_contract(self, facts=()):
        if not self.hm.STATE.exists():
            return
        raw = self.hm.STATE.read_text(encoding="utf-8")
        state = json.loads(raw)
        self.assertEqual(adapter.validate_state(state), "")
        pending = state.get("pending_daily_sources", {})
        for key, entry in pending.items():
            folder, name = key.split("/")
            self.assertEqual(Path(name).name, name, "pending key must be <folder>/<file>")
            self.assertNotRegex(key, r"[\\:]")
            self.assertLessEqual(set(entry), PENDING_ENTRY_KEYS)
            self.assertIn(entry["reason"], adapter.PENDING_REASONS)
            if "fingerprint" in entry:
                self.assertRegex(entry["fingerprint"], r"^sha256:[0-9a-f]{16}$")
        pending_raw = json.dumps(pending, ensure_ascii=False)
        self.assertNotIn(str(self.root), raw)
        self.assertNotIn(str(self.root).replace("\\", "\\\\"), raw)
        self.assertNotRegex(pending_raw, r"[A-Za-z]:\\")
        for fact in (NORMAL_FACT, UNCLASSIFIED_FACT, UNCLASSIFIED_FACT_2, CONFLICT_FACT, *facts):
            self.assertNotIn(fact, raw)
        for pattern, _repl in self.hm.SECRET_PATTERNS:
            self.assertIsNone(pattern.search(pending_raw), "secret-shaped text in pending state")


class WiredRunEndToEndTest(_IsolatedHermes):
    def test_normal_submission_promotes_archives_and_records_state(self):
        sub = self._submit("codex-20261221-010000-01.md", [NORMAL_FACT])

        code, result = self._main()

        self.assertEqual(code, 0)
        self.assertIn(NORMAL_FACT, self._canonical_text())
        self.assertFalse(sub.exists())
        self.assertTrue((self.hm.SUBMISSION_DONE / sub.name).exists())
        self.assertEqual(self._processed(), [sub.stem])
        self.assertEqual(result["submissions_archived"], 1)
        self.assertTrue(any(NORMAL_FACT in m for m in self._tdai_messages()), self._tdai_messages())
        self.assert_state_contract()

    def test_unclassified_submission_hands_off_once_with_provenance(self):
        first = self._submit("codex-20261221-010100-01.md", [UNCLASSIFIED_FACT])

        code, result = self._main()

        self.assertEqual(code, 0)
        self.assertEqual(result["handoff"]["handed_off"], 1)
        text = self._fallback_text()
        self.assertIn(UNCLASSIFIED_FACT, text)
        self.assertIn(f"[[Agent提交区/{first.name}]]", text)
        self.assertTrue((self.hm.SUBMISSION_DONE / first.name).exists())
        self.assertEqual(self._processed(), [first.stem])

        code, again = self._main()
        self.assertEqual(again["candidates_new"], 0)
        second = self._submit("codex-20261221-010101-01.md", [UNCLASSIFIED_FACT])
        code, repeat = self._main()
        self.assertEqual(repeat["candidate_statuses"][0]["status"], "handoff_duplicate")
        self.assertTrue((self.hm.SUBMISSION_DONE / second.name).exists())
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)
        self.assert_state_contract()

    def test_failed_handoff_holds_source_then_recovers(self):
        sub = self._submit("codex-20261221-010200-01.md", [UNCLASSIFIED_FACT])
        with patch.object(handoff, "apply_changes", side_effect=OSError("disk busy")):
            code, first = self._main()

        self.assertEqual(first["candidate_statuses"][0]["status"], "held_handoff_failed")
        self.assertTrue(sub.exists())
        self.assertNotIn(sub.stem, self._processed())

        code, second = self._main()
        self.assertEqual(second["candidate_statuses"][0]["status"], "handoff_done")
        self.assertFalse(sub.exists())
        self.assertEqual(self._processed(), [sub.stem])
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)
        self.assert_state_contract()

    def test_conflict_is_queued_not_adjudicated_and_does_not_block_others(self):
        self._seed_conflict()
        preference_before = self.preference.read_bytes()
        conflict = self._submit("claude-20261221-010300-01.md", [CONFLICT_FACT])
        normal = self._submit("codex-20261221-010301-01.md", [NORMAL_FACT])

        for _ in range(2):
            code, result = self._main()
            statuses = {item["text"]: item["status"] for item in result["candidate_statuses"]}
            self.assertEqual(statuses[CONFLICT_FACT], "held_conflict")
            self.assertTrue(conflict.exists())
            self.assertNotIn(conflict.stem, self._processed())

        queue = self.hm.CONFLICT_QUEUE.read_text(encoding="utf-8")
        self.assertEqual(queue.count(f"新提交：{CONFLICT_FACT}"), 1)
        self.assertIn("[待裁决]", queue)
        self.assertEqual(self.preference.read_bytes(), preference_before)
        adjudicated = self.hm.ADJUDICATED_FILE
        self.assertFalse(adjudicated.exists() and CONFLICT_FACT in adjudicated.read_text(encoding="utf-8"))
        self.assertFalse(normal.exists())
        self.assertIn(normal.stem, self._processed())
        self.assert_state_contract()

    def test_daily_source_recovers_from_pending_after_leaving_window(self):
        event = "a1" * 8
        daily = self._daily("2026-12-10.md", [(event, UNCLASSIFIED_FACT)])
        with patch.object(handoff, "apply_changes", side_effect=OSError("disk busy")):
            self._main()
        self.assertEqual(self._pending()[self._key(daily)]["reason"], "held")
        self.assert_state_contract()
        self._age_out(daily)

        code, result = self._main()

        self.assertEqual(result["pending_daily_retried"], [self._key(daily)])
        self.assertEqual(result["processed_event_ids"], [event])
        self.assertNotIn("pending_daily_sources", self._state())
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)
        self.assertIn(f"[[{daily.parent.name}/{daily.stem}]]，事件 `{event}`", self._fallback_text())

    def test_crash_after_pending_registration_recovers_without_duplicates(self):
        ok_event, other_event = "b1" * 8, "b2" * 8
        daily = self._daily(
            "2026-12-11.md", [(ok_event, NORMAL_FACT), (other_event, UNCLASSIFIED_FACT)]
        )
        with patch.object(self.hm, "mark_inbox_processed", side_effect=RuntimeError("killed")):
            with self.assertRaises(RuntimeError):
                self._main()
        self.assertEqual(self._pending()[self._key(daily)]["reason"], "in_progress")
        self.assertEqual(self._processed(), [])
        self.assert_state_contract()
        self._age_out(daily)

        code, result = self._main()

        statuses = {item["event_id"]: item["status"] for item in result["candidate_statuses"]}
        self.assertEqual(statuses, {ok_event: "duplicate", other_event: "handoff_duplicate"})
        self.assertEqual(sorted(self._processed()), [ok_event, other_event])
        self.assertNotIn("pending_daily_sources", self._state())
        self.assertEqual(self._canonical_text().count(NORMAL_FACT), 1, self._where(NORMAL_FACT))
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)

    def test_lost_journal_commit_is_rolled_back_and_rewritten_once(self):
        sub = self._submit("codex-20261221-010400-01.md", [UNCLASSIFIED_FACT])
        with patch.object(infra_vault, "_journal_write_commit", side_effect=OSError("commit lost")):
            self._main()
        self.assertIn(UNCLASSIFIED_FACT, self._fallback_text())
        self.assertTrue(sub.exists())

        code, result = self._main()

        self.assertTrue(result["journal_recovery"]["recovered"])
        self.assertEqual(result["candidate_statuses"][0]["status"], "handoff_done")
        kinds = [r["kind"] for r in infra_journal._read(infra_journal.journal_path(self.vault))]
        self.assertEqual(kinds[-4:], ["intent", "rollback", "intent", "commit"])
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)
        self.assertEqual(self._processed(), [sub.stem])

    def test_archive_move_failure_keeps_source_and_event_open(self):
        stuck = self._submit("codex-20261221-010500-01.md", [NORMAL_FACT, UNCLASSIFIED_FACT])
        original_replace = Path.replace

        def guarded(path_self, target):
            if Path(path_self) == stuck:
                raise PermissionError("file in use")
            return original_replace(path_self, target)

        with patch.object(Path, "replace", guarded):
            code, first = self._main()
        self.assertEqual(first["archive_failed_sources"], [str(stuck)])
        self.assertTrue(stuck.exists())
        self.assertNotIn(stuck.stem, self._processed())

        code, second = self._main()
        self.assertFalse(stuck.exists())
        self.assertEqual(self._processed(), [stuck.stem])
        self.assertEqual(self._canonical_text().count(NORMAL_FACT), 1)
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)

    def test_dry_run_writes_nothing_and_creates_no_missing_notes(self):
        self._seed_conflict()
        self.fallback.unlink(missing_ok=True)
        self.hm.CONFLICT_QUEUE.unlink(missing_ok=True)
        self._submit("codex-20261221-010700-01.md", [NORMAL_FACT, UNCLASSIFIED_FACT, CONFLICT_FACT])
        event = "c1" * 8
        daily = self._daily("2026-12-12.md", [(event, UNCLASSIFIED_FACT_2)])
        self._age_out(daily)
        self.hm.write_json(self.hm.STATE, {
            "processed_event_ids": [],
            "pending_daily_sources": {self._key(daily): {"reason": "held", "since": "2026-12-12"}},
        })
        self.hm.INBOX.write_text(f"- [ ] 2026-12-12 turn `{event}`\n", encoding="utf-8")
        before = self._snapshot()

        code, result = self._main("--dry-run", digest=True)

        self.assertEqual(code, 0)
        self.assertTrue(result["dry_run"])
        self.assertEqual(self.digest_calls, [{"limit": 8, "dry_run": True}])
        self.assertEqual(result["pending_daily_retried"], [self._key(daily)])
        statuses = {item["text"]: item["status"] for item in result["candidate_statuses"]}
        self.assertEqual(statuses[UNCLASSIFIED_FACT_2], "handoff_done")
        self.assertEqual(statuses[CONFLICT_FACT], "held_conflict")
        self.assertEqual(self._snapshot(), before)
        self.assertFalse(self.fallback.exists())
        self.assertFalse(self.hm.CONFLICT_QUEUE.exists())
        self.assertFalse(self.journal_dir.exists())


class DefaultCliStatePrecheckTest(_IsolatedHermes):
    """P1 fix 1: the state is validated before digest / TDAI / promotion."""

    BAD_STATES = {
        "invalid JSON": "{broken",
        "not an object": "[]",
        "processed ids not a list": json.dumps({"processed_event_ids": "e1"}),
        "processed ids not strings": json.dumps({"processed_event_ids": [1, 2]}),
        "pending not an object": json.dumps({"processed_event_ids": [], "pending_daily_sources": []}),
        "pending key escapes": json.dumps({"processed_event_ids": [],
                                           "pending_daily_sources": {"../x/2026-12-01.md": {}}}),
        "pending entry not an object": json.dumps({"processed_event_ids": [],
                                                   "pending_daily_sources": {"会话归档/2026-12-01.md": 1}}),
        "pending reason unknown": json.dumps({"processed_event_ids": [], "pending_daily_sources": {
            "会话归档/2026-12-01.md": {"reason": "approved_by_bot"}}}),
    }

    def _writing_digest(self):
        """A digest that, like the real one, writes into Agent提交区."""
        def digest(vault=None, limit=8, dry_run=False):
            self.digest_calls.append({"limit": limit, "dry_run": dry_run})
            self._submit("hermes-digest-20261222-000000-01.md", [DIGEST_FACT])
            return {"ok": True, "written": 1}
        return digest

    def test_default_cli_rejects_bad_state_before_digest_and_side_effects(self):
        self.hm.run_digest = self._writing_digest()
        retry = patch.object(self.hm, "retry_pending_tdai", side_effect=AssertionError("TDAI retry ran"))
        sub = self._submit("codex-20261222-000100-01.md", [NORMAL_FACT])
        for label, content in self.BAD_STATES.items():
            with self.subTest(label):
                self.hm.STATE.write_text(content, encoding="utf-8")
                before = self._snapshot()
                with retry:
                    code, result = self._main(digest=True)
                self.assertEqual(code, adapter.EXIT_STATE_ERROR)
                self.assertFalse(result["ok"])
                self.assertTrue(result["state_error"])
                self.assertEqual(result["aborted"], "state_error")
                self.assertEqual(self.digest_calls, [])
                self.assertEqual(self._snapshot(), before)
        self.assertTrue(sub.exists())
        self.assertEqual(self.hm.TDAI_SENT, [])

    def test_no_digest_cli_rejects_bad_state_too(self):
        self.hm.STATE.write_text("{broken", encoding="utf-8")
        before = self._snapshot()
        code, result = self._main()
        self.assertEqual(code, adapter.EXIT_STATE_ERROR)
        self.assertEqual(self._snapshot(), before)

    def test_legacy_state_without_p1_fields_runs_normally(self):
        self.hm.write_json(self.hm.STATE, {"processed_event_ids": ["legacy-event"], "updated_at": "x"})
        sub = self._submit("codex-20261222-000200-01.md", [NORMAL_FACT])
        code, result = self._main(digest=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.digest_calls), 1)
        self.assertEqual(sorted(self._processed()), sorted(["legacy-event", sub.stem]))

    def test_digest_output_is_promoted_in_the_same_run(self):
        self.hm.run_digest = self._writing_digest()
        code, result = self._main(digest=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.digest_calls), 1)
        statuses = {item["text"]: item["status"] for item in result["candidate_statuses"]}
        self.assertEqual(statuses, {DIGEST_FACT: "promoted"})
        self.assertIn(DIGEST_FACT, self._canonical_text())

    def test_repair_existing_keeps_its_contract_and_is_not_gated(self):
        self.hm.STATE.write_text("{broken", encoding="utf-8")
        corrupt = self.hm.STATE.read_bytes()
        calls = []
        self.hm.repair_existing_auto_notes = lambda dry_run=False: calls.append(dry_run) or {
            "changed_count": 0, "removed_items": 0}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.hm.main(["--repair-existing"])
        self.assertEqual(code, 0)
        self.assertEqual(calls, [False])
        self.assertEqual(json.loads(out.getvalue())["changed_count"], 0)
        self.assertEqual(self.hm.STATE.read_bytes(), corrupt)
        self.assertEqual(self.digest_calls, [])


class WiringContractTest(_IsolatedHermes):
    """Contracts the future production wiring must satisfy."""

    STAGES = (
        "load_json", "run_digest", "retry_pending_tdai", "iter_submission_files",
        "parse_submission_file", "iter_recent_daily_files", "parse_daily_file", "write_json",
        "append_grouped", "enqueue_conflicts", "archive_processed_submissions",
        "mark_inbox_processed", "sync_tdai",
    )

    def _seed_mixed_run(self):
        self._seed_conflict()
        self._submit("codex-20261221-020000-01.md", [NORMAL_FACT])
        self._submit("claude-20261221-020001-01.md", [CONFLICT_FACT])
        self._submit("codex-20261221-020002-01.md", [UNCLASSIFIED_FACT])
        daily = self._daily("2026-12-13.md", [("d1" * 8, UNCLASSIFIED_FACT_2)])
        self._age_out(daily)
        self._daily("2026-12-21.md", [("d2" * 8, "长期配置：窗口内 daily 的目录固定在会话归档文件夹。")])
        self.hm.write_json(self.hm.STATE, {
            "processed_event_ids": ["legacy-event"],
            "custom_legacy_field": 1,
            "pending_daily_sources": {self._key(daily): {"reason": "held", "since": "2026-12-13"}},
        })
        return daily

    def _record_stages(self):
        calls = []
        patches = []
        for name in self.STAGES:
            original = getattr(self.hm, name)

            def wrapper(*args, _name=name, _original=original, **kwargs):
                calls.append((_name, args))
                return _original(*args, **kwargs)

            patches.append(patch.object(self.hm, name, wrapper))
        original_handoff = handoff.handoff_unclassified

        def handoff_wrapper(*args, **kwargs):
            calls.append(("handoff_unclassified", args))
            return original_handoff(*args, **kwargs)

        patches.append(patch.object(handoff, "handoff_unclassified", handoff_wrapper))
        return calls, patches

    def test_entry_delegates_every_stage_in_order(self):
        daily = self._seed_mixed_run()
        calls, patches = self._record_stages()
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            code, result = self._main(digest=True)

        names = [name for name, _ in calls]
        for stage in (*self.STAGES, "handoff_unclassified"):
            self.assertIn(stage, names, f"stage {stage} never ran")

        def first(name):
            return names.index(name)

        writes = [i for i, n in enumerate(names) if n == "write_json"]
        self.assertGreaterEqual(len(writes), 2, "pending pre-registration + final state write")
        order = [
            first("load_json"),
            first("run_digest"),
            first("retry_pending_tdai"),
            first("iter_recent_daily_files"),
            writes[0],
            first("parse_daily_file"),
            first("append_grouped"),
            first("handoff_unclassified"),
            first("archive_processed_submissions"),
            first("mark_inbox_processed"),
            writes[-1],
            first("sync_tdai"),
        ]
        self.assertEqual(order, sorted(order), f"stage order broken: {names}")
        self.assertLess(first("append_grouped"), first("enqueue_conflicts"))
        parsed_daily = [Path(args[0]).name for name, args in calls if name == "parse_daily_file"]
        self.assertIn(daily.name, parsed_daily, "pending daily outside the window was not read")
        state = self._state()
        self.assertEqual(state["custom_legacy_field"], 1)
        self.assertIn("legacy-event", state["processed_event_ids"])
        self.assertNotIn("claude-20261221-020001-01", state["processed_event_ids"])
        self.assertNotIn("pending_daily_sources", state)
        self.assert_state_contract()

    def test_state_contract_on_legacy_state_without_pending_field(self):
        self.hm.write_json(self.hm.STATE, {"processed_event_ids": ["legacy-event"]})
        daily = self._daily("2026-12-14.md", [("e1" * 8, UNCLASSIFIED_FACT)])
        with patch.object(handoff, "apply_changes", side_effect=OSError("disk busy")):
            self._main()
        state = self._state()
        self.assertEqual(state["processed_event_ids"], ["legacy-event"])
        self.assertEqual(list(state["pending_daily_sources"]), [self._key(daily)])
        self.assert_state_contract()


class LegacyBackHalfIsInsufficientTest(_IsolatedHermes):
    """Why the wiring must replace the entry wholesale, not run()'s back half."""

    wired = False

    def test_legacy_entry_never_reads_pending_daily_outside_window(self):
        daily = self._daily("2026-12-15.md", [("f1" * 8, UNCLASSIFIED_FACT)])
        self._age_out(daily)
        pending = {self._key(daily): {"reason": "held", "since": "2026-12-15"}}
        self.hm.write_json(self.hm.STATE, {"processed_event_ids": [], "pending_daily_sources": pending})
        parsed = []
        original = self.hm.parse_daily_file

        def spy(path, migrate_secrets=True):
            parsed.append(Path(path).name)
            return original(path, migrate_secrets=migrate_secrets)

        with patch.object(self.hm, "parse_daily_file", spy):
            self._main()

        self.assertNotIn(daily.name, parsed)
        self.assertEqual(self._pending(), pending)
        self.assertNotIn(UNCLASSIFIED_FACT, self._fallback_text())

    def test_legacy_entry_runs_digest_before_noticing_a_bad_state(self):
        self.hm.STATE.write_text("{broken", encoding="utf-8")
        code, result = self._main(digest=True)
        self.assertEqual(len(self.digest_calls), 1, "legacy main runs the digest unconditionally")


class DeclarationConsistencyTest(unittest.TestCase):
    """Repo docs must describe the P1 wiring state honestly."""

    def test_user_docs_do_not_overstate_p1_or_doctor(self):
        docs = {
            path: path.read_text(encoding="utf-8")
            for path in (
                REPO / "README.md",
                REPO / "README.zh.md",
                REPO / "docs" / "ARCHITECTURE.md",
                REPO / "docs" / "DEPLOY.md",
                REPO / "docs" / "SECURITY.md",
                REPO / "integrations" / "hermes" / "README.md",
                REPO / "integrations" / "codex" / "AGENTS.md",
                REPO / "integrations" / "claude" / "CLAUDE.md",
            )
        }
        for path, text in docs.items():
            if "hermes_run_adapter" in text:
                self.assertRegex(
                    text, r"not\s+(yet\s+)?wired|未接线",
                    f"{path} mentions the adapter without its status",
                )
            self.assertNotRegex(text, r"(?i)hermes_run_adapter[^\n]*(deployed|已部署|已接线)")
            self.assertNotIn("single read-only pass", text, f"{path}: doctor refreshes derived data")
            self.assertNotIn("`memory doctor`（只读）", text, f"{path}: doctor refreshes derived data")

    def test_default_tests_do_not_depend_on_a_local_hermes_install(self):
        tests = Path(__file__).resolve().parent
        for path in sorted(tests.glob("test_hermes_*.py")) + [tests / "hermes_promoter_fixture.py"]:
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(?i)appdata[\\/]+local[\\/]+hermes", path.name)


if __name__ == "__main__":
    unittest.main()
