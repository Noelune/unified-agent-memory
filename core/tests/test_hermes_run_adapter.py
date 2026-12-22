# -*- coding: utf-8 -*-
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
CONFLICT_FACT = "长期规则：用户偏好不喜欢简洁回复，喜欢详细长回复。"


class HermesRunAdapterTest(unittest.TestCase):
    def setUp(self):
        self.root = fixture.make_root("p1-run-adapter-")
        self.addCleanup(shutil.rmtree, self.root, True)
        env = fixture.isolated_env(self.root)
        self._env = patch.dict(os.environ, env)
        self._env.start()
        self.addCleanup(self._env.stop)
        self.vault = self.root / "vault"
        self.hermes = self.root / "hermes"
        script = fixture.install_promoter(self.root, wired=False)
        name = f"p1_adapter_promoter_{id(self)}"
        self.dmp = fixture.load_promoter(script, self.root, env, name)
        self.addCleanup(sys.modules.pop, name, None)
        self.dmp.SUBMISSION_DONE.mkdir(parents=True, exist_ok=True)
        self.dmp.ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        self.fallback = self.vault / "50-Agent-Context" / "情境信息" / "未归类事实.md"
        self._patch_external_effects = patch.multiple(
            self.dmp,
            retry_pending_tdai=lambda dry_run=False: {"ok": True, "skipped": True},
            sync_tdai=lambda changed=None, dry_run=False: {"ok": True, "skipped": True},
            extract_candidates=lambda text, source: [],
            append_candidates=lambda vault, candidates, dry_run=False: 0,
        )
        self._patch_external_effects.start()
        self.addCleanup(self._patch_external_effects.stop)

    def _key(self, path):
        return f"{Path(path).parent.name}/{Path(path).name}"

    def _write_submission(self, name, lines):
        path = self.dmp.SUBMISSION_DIR / name
        path.write_text("".join(f"- {line}\n" for line in lines), encoding="utf-8")
        return path

    def _state(self):
        if not self.dmp.STATE.exists():
            return {"processed_event_ids": []}
        return json.loads(self.dmp.STATE.read_text(encoding="utf-8"))

    def _run(self, *, dry_run=False, limit=100):
        return adapter.run_with_handoff(self.dmp, days=2, dry_run=dry_run, limit=limit)

    def _fallback_text(self):
        return self.fallback.read_text(encoding="utf-8") if self.fallback.exists() else ""

    def _canonical_text(self):
        parts = []
        for path in sorted((self.vault / "50-Agent-Context").rglob("*.md")):
            if {"Agent提交区", Path(self.dmp.ARCHIVE_DIR).name} & set(path.parts):
                continue
            parts.append(path.read_text(encoding="utf-8"))
        return "\n".join(parts)

    def _snapshot(self):
        return {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }

    def _write_daily(self, name, turns):
        path = self.dmp.ARCHIVE_DIR / name
        body = "# daily\n"
        for event_id, fact in turns:
            body += (
                f"\n## 12:00:00 turn `{event_id}`\n\n"
                "### 候选长期事实 / 待整理重点\n"
                f"- {fact}\n"
            )
        path.write_text(body, encoding="utf-8")
        return path

    def _age_out(self, path, days=10):
        old = time.time() - days * 86400
        os.utime(path, (old, old))
        self.assertNotIn(path, list(self.dmp.iter_recent_daily_files(2)))

    def _pending(self):
        return self._state().get("pending_daily_sources", {})

    def _spy_daily_parse(self):
        calls = []
        original = self.dmp.parse_daily_file

        def spy(path, migrate_secrets=True):
            calls.append(Path(path).name)
            return original(path, migrate_secrets=migrate_secrets)

        return calls, patch.object(self.dmp, "parse_daily_file", side_effect=spy)

    def test_failed_daily_source_recovers_after_leaving_window(self):
        event = "d" * 16
        daily = self._write_daily("2026-12-10.md", [(event, UNCLASSIFIED_FACT)])
        with patch.object(handoff, "apply_changes", side_effect=OSError("temporary")):
            first = self._run()
        self.assertEqual(first["candidate_statuses"][0]["status"], "held_handoff_failed")
        self.assertEqual(self._pending()[self._key(daily)]["reason"], "held")
        self._age_out(daily)

        second = self._run()

        self.assertEqual(second["pending_daily_retried"], [self._key(daily)])
        self.assertEqual(second["candidate_statuses"][0]["status"], "handoff_done")
        self.assertEqual(second["processed_event_ids"], [event])
        self.assertEqual(second["pending_daily_closed"], [self._key(daily)])
        self.assertEqual(self._state()["processed_event_ids"], [event])
        self.assertNotIn("pending_daily_sources", self._state())
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)

    def test_pending_and_window_copy_of_same_source_parsed_once(self):
        event = "e" * 16
        daily = self._write_daily("2026-12-11.md", [(event, NORMAL_FACT)])
        self.dmp.write_json(self.dmp.STATE, {
            "processed_event_ids": [],
            "pending_daily_sources": {
                daily.name: {"reason": "held", "fingerprint": "sha256:0000000000000000"},
            },
        })
        calls, spy = self._spy_daily_parse()
        with spy:
            result = self._run()

        self.assertEqual(calls, [daily.name])
        self.assertEqual(result["candidates_new"], 1)
        self.assertEqual(result["pending_daily_retried"], [])
        self.assertEqual(result["pending_daily_changed"], [self._key(daily)])
        self.assertEqual(self._canonical_text().count(NORMAL_FACT), 1)
        self.assertEqual(self._state()["processed_event_ids"], [event])
        self.assertNotIn("pending_daily_sources", self._state())

    def test_still_failing_daily_source_is_persisted_without_new_processed_ids(self):
        event = "f" * 16
        daily = self._write_daily("2026-12-12.md", [(event, UNCLASSIFIED_FACT)])
        # Legacy state without the pending field.
        self.dmp.write_json(self.dmp.STATE, {"processed_event_ids": ["legacy-event"]})
        legacy_bytes = self.dmp.STATE.read_bytes()

        with patch.object(handoff, "apply_changes", side_effect=OSError("temporary")):
            first = self._run()

        self.assertEqual(first["processed_event_ids"], [])
        self.assertNotEqual(self.dmp.STATE.read_bytes(), legacy_bytes)
        state = self._state()
        self.assertEqual(state["processed_event_ids"], ["legacy-event"])
        entry = state["pending_daily_sources"][self._key(daily)]
        self.assertEqual(entry["reason"], "held")
        self.assertTrue(entry["fingerprint"].startswith("sha256:"))
        raw = self.dmp.STATE.read_text(encoding="utf-8")
        self.assertNotIn(UNCLASSIFIED_FACT, raw)
        self.assertNotIn(str(self.root), raw)
        self.assertNotIn(str(self.root).replace("\\", "\\\\"), raw)

        self._age_out(daily)
        with patch.object(handoff, "apply_changes", side_effect=OSError("still down")):
            second = self._run()
        self.assertEqual(second["pending_daily_retried"], [self._key(daily)])
        # Idempotent except the rotation stamp, which records each attempt.
        def stable(pending):
            return {k: {f: v for f, v in e.items() if f != "attempted_at"} for k, e in pending.items()}

        self.assertEqual(stable(self._pending()), stable(state["pending_daily_sources"]))
        key = self._key(daily)
        self.assertGreater(
            self._pending()[key]["attempted_at"], state["pending_daily_sources"][key]["attempted_at"]
        )
        self.assertEqual(self._state()["processed_event_ids"], ["legacy-event"])

    def test_closed_pending_source_is_not_reread_until_new_event_in_window(self):
        first_event, new_event = "1" * 16, "2" * 16
        daily = self._write_daily("2026-12-13.md", [(first_event, UNCLASSIFIED_FACT)])
        with patch.object(handoff, "apply_changes", side_effect=OSError("temporary")):
            self._run()
        self._age_out(daily)
        self._run()
        self.assertNotIn("pending_daily_sources", self._state())

        calls, spy = self._spy_daily_parse()
        with spy:
            idle = self._run()
        self.assertEqual(calls, [])
        self.assertEqual(idle["candidates_new"], 0)

        self._write_daily(
            daily.name,
            [(first_event, UNCLASSIFIED_FACT), (new_event, UNCLASSIFIED_FACT_2)],
        )
        with spy:
            revived = self._run()
        self.assertEqual(calls, [daily.name])
        self.assertEqual(revived["candidates_new"], 1)
        self.assertEqual(
            sorted(self._state()["processed_event_ids"]), [first_event, new_event]
        )
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT_2), 1)

    def test_partially_failed_daily_source_stays_pending_across_window(self):
        ok_event, bad_event = "3" * 16, "4" * 16
        daily = self._write_daily(
            "2026-12-14.md", [(ok_event, NORMAL_FACT), (bad_event, UNCLASSIFIED_FACT)]
        )
        with patch.object(handoff, "apply_changes", side_effect=OSError("temporary")):
            first = self._run()
        statuses = {item["event_id"]: item["status"] for item in first["candidate_statuses"]}
        self.assertEqual(statuses[ok_event], "promoted")
        self.assertEqual(statuses[bad_event], "held_handoff_failed")
        self.assertEqual(self._state()["processed_event_ids"], [])
        self.assertEqual(self._pending()[self._key(daily)]["reason"], "held")
        self._age_out(daily)

        second = self._run()

        statuses = {item["event_id"]: item["status"] for item in second["candidate_statuses"]}
        self.assertEqual(statuses[ok_event], "duplicate")
        self.assertEqual(statuses[bad_event], "handoff_done")
        self.assertEqual(sorted(self._state()["processed_event_ids"]), [ok_event, bad_event])
        self.assertNotIn("pending_daily_sources", self._state())
        self.assertEqual(self._canonical_text().count(NORMAL_FACT), 1)
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)

    def test_limit_deferred_daily_source_recovers_after_leaving_window(self):
        early, late = "5" * 16, "6" * 16
        self._write_daily("2026-12-15.md", [(early, UNCLASSIFIED_FACT_2)])
        deferred = self._write_daily("2026-12-16.md", [(late, UNCLASSIFIED_FACT)])

        first = self._run(limit=1)

        self.assertEqual(first["deferred_sources"], [str(deferred)])
        self.assertEqual(self._state()["processed_event_ids"], [early])
        self.assertEqual(self._pending()[self._key(deferred)]["reason"], "deferred")
        self.assertNotIn(UNCLASSIFIED_FACT, self._fallback_text())
        self._age_out(deferred)

        second = self._run(limit=1)

        self.assertEqual(second["pending_daily_retried"], [self._key(deferred)])
        self.assertEqual(sorted(self._state()["processed_event_ids"]), [early, late])
        self.assertNotIn("pending_daily_sources", self._state())
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)

    def test_dry_run_reports_aged_pending_source_without_writing(self):
        event = "7" * 16
        daily = self._write_daily("2026-12-17.md", [(event, UNCLASSIFIED_FACT)])
        self.dmp.INBOX.write_text(f"- [ ] 2026-12-17 turn `{event}`\n", encoding="utf-8")
        with patch.object(handoff, "apply_changes", side_effect=OSError("temporary")):
            self._run()
        self._age_out(daily)
        before = self._snapshot()

        result = self._run(dry_run=True)

        self.assertEqual(result["pending_daily_retried"], [self._key(daily)])
        self.assertEqual(result["candidate_statuses"][0]["status"], "handoff_done")
        self.assertEqual(result["pending_daily_closed"], [self._key(daily)])
        self.assertEqual(self._snapshot(), before)

    def test_missing_pending_source_and_corrupt_state_are_reported_not_dropped(self):
        self.dmp.write_json(self.dmp.STATE, {
            "processed_event_ids": [],
            "pending_daily_sources": {"2026-12-01.md": {"reason": "held"}},
        })
        result = self._run()
        legacy_key = self._key(self.dmp.ARCHIVE_DIR / "2026-12-01.md")
        self.assertEqual(result["pending_daily_missing"], [legacy_key])
        self.assertIn(legacy_key, self._pending())

        self.dmp.STATE.write_text("{not json", encoding="utf-8")
        corrupt = self.dmp.STATE.read_bytes()
        self._write_daily("2026-12-18.md", [("8" * 16, NORMAL_FACT)])
        broken = self._run()
        self.assertFalse(broken["ok"])
        self.assertTrue(broken["state_error"])
        self.assertEqual(broken["processed_event_ids"], [])
        self.assertEqual(self.dmp.STATE.read_bytes(), corrupt)
        self.assertNotIn(NORMAL_FACT, self._canonical_text())

    def _assert_nothing_closed(self, result, daily, fact):
        self.assertEqual(result["processed_event_ids"], [])
        self.assertEqual(result["candidates_new"], 0)
        self.assertEqual(result["inbox_marked"], 0)
        self.assertIn(self._key(daily), self._pending())
        self.assertEqual(self._pending()[self._key(daily)]["reason"], "parse_failed")
        self.assertNotIn(fact, self._canonical_text())
        self.assertEqual(
            [p.name for p in self.dmp.SUBMISSION_DONE.iterdir() if p.name != ".gitkeep"], []
        )

    def test_pending_daily_with_malformed_structure_stays_pending(self):
        daily = self.dmp.ARCHIVE_DIR / "2026-12-01.md"
        daily.write_text(
            "# Hermes 自动会话归档 2026-12-01\n\n"
            "## 12:00 turn `not-a-hex-id`\n\n"
            "### 候选长期事实 / 待整理重点\n"
            f"- {UNCLASSIFIED_FACT}\n",
            encoding="utf-8",
        )
        self._age_out(daily)
        self.dmp.write_json(self.dmp.STATE, {
            "processed_event_ids": ["legacy-event"],
            "pending_daily_sources": {daily.name: {"reason": "held", "since": "2026-12-01"}},
        })
        self.dmp.INBOX.write_text("- [ ] 2026-12-01 turn `0123456789abcdef`\n", encoding="utf-8")
        inbox_before = self.dmp.INBOX.read_bytes()

        for _ in range(2):
            result = self._run()
            self.assertEqual(
                result["pending_daily_parse_failed"], {self._key(daily): "malformed turn header"}
            )
            self._assert_nothing_closed(result, daily, UNCLASSIFIED_FACT)
            self.assertEqual(self._state()["processed_event_ids"], ["legacy-event"])
            self.assertEqual(self.dmp.INBOX.read_bytes(), inbox_before)
            self.assertNotIn(UNCLASSIFIED_FACT, self._fallback_text())

    def test_swallowed_parser_read_error_keeps_pending_source(self):
        event = "9" * 16
        daily = self._write_daily("2026-12-02.md", [(event, UNCLASSIFIED_FACT)])
        self._age_out(daily)
        self.dmp.write_json(self.dmp.STATE, {
            "processed_event_ids": [],
            "pending_daily_sources": {daily.name: {"reason": "held"}},
        })
        original_read_text = Path.read_text

        def failing_read_text(path_self, *args, **kwargs):
            if Path(path_self) == daily:
                raise OSError("sharing violation")
            return original_read_text(path_self, *args, **kwargs)

        with patch.object(Path, "read_text", failing_read_text):
            result = self._run()

        self.assertEqual(
            result["pending_daily_parse_failed"],
            {self._key(daily): "parser returned 0 of 1 candidates"},
        )
        self._assert_nothing_closed(result, daily, UNCLASSIFIED_FACT)

        recovered = self._run()
        self.assertEqual(recovered["processed_event_ids"], [event])
        self.assertNotIn("pending_daily_sources", self._state())

    def test_malformed_window_daily_is_reported_but_empty_daily_closes(self):
        broken = self.dmp.ARCHIVE_DIR / "2026-12-03.md"
        broken.write_text(
            "## 12:00:00 turn `abcdef0123456789`\n\n"
            "### 候选长期事实 / 待整理重点\n"
            f"- {NORMAL_FACT}\n",
            encoding="utf-8",
        )
        header_only = self.dmp.ARCHIVE_DIR / "2026-12-04.md"
        header_only.write_text(
            "# Hermes 自动会话归档 2026-12-04\n\n> 自动由 post_llm_call hook 写入。\n",
            encoding="utf-8",
        )
        no_facts = self.dmp.ARCHIVE_DIR / "2026-12-05.md"
        no_facts.write_text(
            "# Hermes 自动会话归档 2026-12-05\n\n"
            "## 12:00:00 turn `aaaabbbbccccdddd`\n"
            "### 候选长期事实 / 待整理重点\n"
            "- 未检测到明显长期事实；保留本轮摘要供人工/下次整理判断。\n",
            encoding="utf-8",
        )
        free_text = self.dmp.ARCHIVE_DIR / "2026-12-06.md"
        free_text.write_text("random notes without any turn\n", encoding="utf-8")

        result = self._run()

        self.assertEqual(result["pending_daily_parse_failed"], {
            self._key(broken): "malformed turn header",
            self._key(free_text): "unrecognized daily format",
        })
        self.assertEqual(sorted(self._pending()), [self._key(broken), self._key(free_text)])
        self._assert_nothing_closed(result, broken, NORMAL_FACT)

    def test_daily_read_failures_are_observable_and_never_clear_state(self):
        event = "ab" * 8
        self.dmp.write_json(self.dmp.STATE, {"processed_event_ids": ["legacy-event"]})
        unreadable = self._write_daily("2026-12-07.md", [(event, UNCLASSIFIED_FACT)])
        original_read_bytes = Path.read_bytes

        def failing_read_bytes(path_self):
            if Path(path_self) == unreadable:
                raise PermissionError("locked")
            return original_read_bytes(path_self)

        with patch.object(Path, "read_bytes", failing_read_bytes):
            first = self._run()
        self.assertEqual(first["pending_daily_unreadable"], [self._key(unreadable)])
        self.assertEqual(self._pending()[self._key(unreadable)]["reason"], "unreadable")
        self.assertEqual(self._state()["processed_event_ids"], ["legacy-event"])

        # Deleted between the scan read and the parser read.
        original_parse = self.dmp.parse_daily_file

        def delete_then_parse(path, migrate_secrets=True):
            Path(path).unlink()
            return original_parse(path, migrate_secrets=migrate_secrets)

        with patch.object(self.dmp, "parse_daily_file", side_effect=delete_then_parse):
            second = self._run()
        self.assertEqual(
            second["pending_daily_parse_failed"], {self._key(unreadable): "vanished during scan"}
        )
        self.assertIn(self._key(unreadable), self._pending())
        third = self._run()
        self.assertEqual(third["pending_daily_missing"], [self._key(unreadable)])
        self.assertIn(self._key(unreadable), self._pending())
        self.assertEqual(self._state()["processed_event_ids"], ["legacy-event"])

        # Content changed while the parser was reading it.
        changing = self._write_daily("2026-12-08.md", [("cd" * 8, UNCLASSIFIED_FACT_2)])

        def append_then_parse(path, migrate_secrets=True):
            if Path(path) == changing:
                with open(path, "a", encoding="utf-8") as handle:
                    handle.write("\n")
            return original_parse(path, migrate_secrets=migrate_secrets)

        with patch.object(self.dmp, "parse_daily_file", side_effect=append_then_parse):
            fourth = self._run()
        self.assertEqual(
            fourth["pending_daily_parse_failed"], {self._key(changing): "changed during scan"}
        )
        self.assertEqual(self._pending()[self._key(changing)]["reason"], "parse_failed")
        self.assertNotIn(UNCLASSIFIED_FACT_2, self._fallback_text())
        fifth = self._run()
        self.assertEqual(fifth["processed_event_ids"], ["cd" * 8])
        self.assertNotIn(self._key(changing), self._pending())
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT_2), 1)

    def test_dry_run_with_parse_failure_writes_nothing(self):
        broken = self.dmp.ARCHIVE_DIR / "2026-12-09.md"
        broken.write_text(
            "## 12:00:00 turn `abcdef0123456789`\n\n"
            "### 候选长期事实 / 待整理重点\n"
            f"- {NORMAL_FACT}\n",
            encoding="utf-8",
        )
        before = self._snapshot()

        result = self._run(dry_run=True)

        self.assertEqual(result["pending_daily_parse_failed"], {self._key(broken): "malformed turn header"})
        self.assertEqual(result["pending_daily_sources"], [self._key(broken)])
        self.assertEqual(self._snapshot(), before)

    # -- P1 fix 2: a raising parser is attributed to its own source -----------

    def test_raising_parser_is_isolated_registered_and_recovers_after_window(self):
        bad_event, good_event = "e0" * 8, "e1" * 8
        bad = self._write_daily("2026-12-16.md", [(bad_event, UNCLASSIFIED_FACT)])
        good = self._write_daily("2026-12-17.md", [(good_event, UNCLASSIFIED_FACT_2)])
        sub = self._write_submission("codex-20261222-030000-01.md", [NORMAL_FACT])
        original = self.dmp.parse_daily_file

        def raising(path, migrate_secrets=True):
            if Path(path) == bad:
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "secret-bearing detail")
            return original(path, migrate_secrets=migrate_secrets)

        with patch.object(self.dmp, "parse_daily_file", side_effect=raising):
            first = self._run()

        self.assertEqual(
            first["pending_daily_parse_failed"], {self._key(bad): "parser raised UnicodeDecodeError"}
        )
        self.assertNotIn("secret-bearing", json.dumps(self._state(), ensure_ascii=False))
        self.assertEqual(sorted(first["processed_event_ids"]), sorted([good_event, sub.stem]))
        self.assertEqual(self._pending()[self._key(bad)]["reason"], "parse_failed")
        self.assertNotIn(bad_event, self._state()["processed_event_ids"])
        self.assertNotIn(self._key(good), self._pending())
        self._age_out(bad)

        second = self._run()

        self.assertEqual(second["processed_event_ids"], [bad_event])
        self.assertNotIn("pending_daily_sources", self._state())
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)
        self.assertEqual(self._run()["candidates_new"], 0)

    def test_new_source_is_registered_before_parse_so_an_interrupt_is_recoverable(self):
        event = "e2" * 8
        daily = self._write_daily("2026-12-18.md", [(event, UNCLASSIFIED_FACT)])

        with patch.object(self.dmp, "parse_daily_file", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self._run()

        self.assertEqual(self._pending()[self._key(daily)]["reason"], "in_progress")
        self.assertEqual(self._state()["processed_event_ids"], [])
        self._age_out(daily)

        recovered = self._run()

        self.assertEqual(recovered["pending_daily_retried"], [self._key(daily)])
        self.assertEqual(recovered["processed_event_ids"], [event])
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)
        self.assertNotIn("pending_daily_sources", self._state())

    # -- P1 fix 3: fair turn between old pending and fresh sources ------------

    def _normal_fact(self, i):
        return f"长期配置：项目{i}的工作目录固定在 D:\\work\\p{i}。"

    def test_old_pending_is_not_starved_by_a_full_submission_inbox(self):
        limit = 2
        old_event = "f0" * 8
        old = self._write_daily("2026-12-01.md", [(old_event, UNCLASSIFIED_FACT)])
        counter = iter(range(1, 100))

        def add_submissions(n):
            return [
                self._write_submission(f"codex-20261222-04{i:04d}-01.md", [self._normal_fact(i)])
                for i in (next(counter) for _ in range(n))
            ]

        add_submissions(3)
        first = self._run(limit=limit)
        self.assertIn(self._key(old), first["pending_daily_sources"])
        self.assertEqual(self._pending()[self._key(old)]["reason"], "deferred")
        self._age_out(old)

        rounds = []
        for _ in range(4):
            add_submissions(limit)
            result = self._run(limit=limit)
            rounds.append(result)
            self.assertGreater(result["submissions_archived"], 0, "fresh submissions must progress")
            if old_event in self._state()["processed_event_ids"]:
                break
        self.assertIn(old_event, self._state()["processed_event_ids"])
        self.assertLessEqual(len(rounds), 2, "old pending must lead within two rounds")
        self.assertEqual(rounds[-1]["pending_daily_turn"]["used"], "pending")

    def test_persistently_failing_large_pending_cannot_block_new_submissions(self):
        limit = 2
        facts = [f"长期保留：第{i}类事项的称呼保持一致，避免每次重新询问。" for i in range(3)]
        stuck = self._write_daily("2026-12-02.md", [(f"{i}a" * 8, f) for i, f in enumerate(facts)])
        original_apply = handoff.apply_changes

        def failing_for_stuck(*args, **kwargs):
            changeset = args[1] if len(args) > 1 else kwargs.get("changeset")
            if any(f in changeset.changes[0].after_text for f in facts):
                raise OSError("target note locked")
            return original_apply(*args, **kwargs)

        submitted = []
        with patch.object(handoff, "apply_changes", side_effect=failing_for_stuck):
            self._run(limit=limit)
            self.assertEqual(self._pending()[self._key(stuck)]["reason"], "held")
            self._age_out(stuck)
            for round_no in range(6):
                submitted += [
                    self._write_submission(f"codex-20261222-05{round_no}{i}-01.md",
                                           [self._normal_fact(50 + round_no * 10 + i)])
                    for i in range(limit)
                ]
                self._run(limit=limit)

        archived = [s for s in submitted if not s.exists()]
        self.assertGreaterEqual(len(archived), len(submitted) // 2,
                                "fresh sources must get at least every other round")
        self.assertTrue(all(not s.exists() for s in submitted[: 2 * limit]),
                        "early submissions must not wait forever")
        self.assertEqual(self._pending()[self._key(stuck)]["reason"], "held")
        self.assertNotIn(facts[0], self._fallback_text())

    def test_pending_reasons_separate_system_failure_user_wait_and_delay(self):
        system = self._write_daily("2026-12-03.md", [("aa" * 8, UNCLASSIFIED_FACT)])
        waiting = self._write_daily("2026-12-04.md", [("bb" * 8, CONFLICT_FACT)])
        delayed = self._write_daily("2026-12-05.md", [("cc" * 8, UNCLASSIFIED_FACT_2)])
        original_append = self.dmp.append_grouped

        def append_with_conflict(candidates, dry_run=False):
            result = original_append(candidates, dry_run=dry_run)
            result["conflicts"] = [{"text": CONFLICT_FACT, "day": "2026-12-04", "source": str(waiting),
                                    "origin": "hermes", "conflict": "- old", "target_rel": "x.md"}]
            return result

        with patch.object(handoff, "apply_changes", side_effect=OSError("down")), \
                patch.object(self.dmp, "append_grouped", side_effect=append_with_conflict):
            self._run(limit=2)
        reasons = {key: entry["reason"] for key, entry in self._pending().items()}
        self.assertEqual(reasons, {
            self._key(system): "held",
            self._key(waiting): "held_conflict",
            self._key(delayed): "deferred",
        })

    # -- archive folder rename: no silent substitution -----------------------

    def _switch_archive_folder(self, name):
        new = self.vault / "50-Agent-Context" / name
        new.mkdir(parents=True, exist_ok=True)
        self.dmp.ARCHIVE_DIR = new
        self.dmp.INBOX = new / "_待整理重点.md"
        return new

    def test_pending_from_old_folder_is_read_from_its_original_file(self):
        old_dir = self._switch_archive_folder("Hermes会话自动归档")
        original = self._write_daily("2026-12-10.md", [("ab" * 8, UNCLASSIFIED_FACT)])
        with patch.object(handoff, "apply_changes", side_effect=OSError("down")):
            self._run()
        self.assertIn("Hermes会话自动归档/2026-12-10.md", self._pending())
        self._age_out(original)

        new_dir = self._switch_archive_folder("会话归档")
        same_name = self._write_daily("2026-12-10.md", [("cd" * 8, UNCLASSIFIED_FACT_2)])
        result = self._run()

        self.assertEqual(sorted(result["processed_event_ids"]), ["ab" * 8, "cd" * 8])
        text = self._fallback_text()
        self.assertIn(f"[[Hermes会话自动归档/2026-12-10]]，事件 `{'ab' * 8}`", text)
        self.assertIn(f"[[会话归档/2026-12-10]]，事件 `{'cd' * 8}`", text)
        self.assertNotIn("pending_daily_sources", self._state())
        self.assertTrue(original.exists() and same_name.exists() and old_dir != new_dir)

    def test_renamed_folder_with_identical_file_is_relocated_by_fingerprint(self):
        old_dir = self._switch_archive_folder("Hermes会话自动归档")
        original = self._write_daily("2026-12-11.md", [("ef" * 8, UNCLASSIFIED_FACT)])
        with patch.object(handoff, "apply_changes", side_effect=OSError("down")):
            self._run()
        new_dir = self._switch_archive_folder("会话归档")
        moved = new_dir / original.name
        shutil.move(str(original), str(moved))
        self._age_out(moved)

        result = self._run()

        self.assertEqual(result["pending_daily_relocated"],
                         {"Hermes会话自动归档/2026-12-11.md": "会话归档/2026-12-11.md"})
        self.assertEqual(result["processed_event_ids"], ["ef" * 8])
        self.assertNotIn("pending_daily_sources", self._state())
        self.assertFalse(any(old_dir.glob("2026-*.md")))

    def test_same_name_with_different_content_is_never_substituted(self):
        self._switch_archive_folder("Hermes会话自动归档")
        original = self._write_daily("2026-12-12.md", [("01" * 8, UNCLASSIFIED_FACT)])
        with patch.object(handoff, "apply_changes", side_effect=OSError("down")):
            self._run()
        old_key = "Hermes会话自动归档/2026-12-12.md"
        original.unlink()
        self._switch_archive_folder("会话归档")
        impostor = self._write_daily("2026-12-12.md", [("02" * 8, UNCLASSIFIED_FACT_2)])
        self._age_out(impostor)

        result = self._run()

        self.assertEqual(result["pending_daily_ambiguous"], [old_key])
        self.assertIn(old_key, self._pending())
        self.assertNotIn("01" * 8, self._state()["processed_event_ids"])
        self.assertNotIn("02" * 8, self._state()["processed_event_ids"],
                         "the impostor must not be read in place of the original")

    def test_limit_never_splits_a_source(self):
        single = self._write_submission("a-20261219-100100-01.md", [UNCLASSIFIED_FACT_2])
        double = self._write_submission(
            "b-20261219-100101-01.md", [NORMAL_FACT, UNCLASSIFIED_FACT]
        )

        first = self._run(limit=2)

        self.assertEqual(first["deferred_sources"], [str(double)])
        self.assertEqual(first["candidates_new"], 1)
        self.assertFalse(single.exists())
        self.assertTrue(double.exists())
        self.assertFalse((self.dmp.SUBMISSION_DONE / double.name).exists())
        self.assertEqual(self._state()["processed_event_ids"], [single.stem])
        self.assertNotIn(UNCLASSIFIED_FACT, self._canonical_text())
        self.assertNotIn(NORMAL_FACT, self._canonical_text())

        # A source larger than the limit is taken whole, never truncated.
        second = self._run(limit=1)

        self.assertEqual(second["candidates_new"], 2)
        self.assertEqual(second["deferred_sources"], [])
        statuses = {item["text"]: item["status"] for item in second["candidate_statuses"]}
        self.assertEqual(statuses[NORMAL_FACT], "promoted")
        self.assertEqual(statuses[UNCLASSIFIED_FACT], "handoff_done")
        self.assertFalse(double.exists())
        self.assertTrue((self.dmp.SUBMISSION_DONE / double.name).exists())
        self.assertIn(UNCLASSIFIED_FACT, self._fallback_text())
        self.assertIn(NORMAL_FACT, self._canonical_text())
        self.assertEqual(
            sorted(self._state()["processed_event_ids"]),
            sorted([single.stem, double.stem]),
        )

    def test_lost_journal_commit_is_recovered_then_rewritten_not_duplicate(self):
        submission = self._write_submission(
            "hermes-20261219-100200-01.md", [UNCLASSIFIED_FACT]
        )
        with patch.object(infra_vault, "_journal_write_commit", side_effect=OSError("commit lost")):
            first = self._run()

        self.assertEqual(first["candidate_statuses"][0]["status"], "held_handoff_failed")
        self.assertIn(UNCLASSIFIED_FACT, self._fallback_text())  # uncommitted residue
        self.assertIsNotNone(infra_journal.pending_intent(self.vault))
        self.assertTrue(submission.exists())
        self.assertEqual(self._state(), {"processed_event_ids": []})

        second = self._run()

        self.assertTrue(second["journal_recovery"]["recovered"])
        self.assertEqual(second["candidate_statuses"][0]["status"], "handoff_done")
        self.assertEqual(second["handoff"]["handed_off"], 1)
        self.assertEqual(second["handoff"]["duplicates"], 0)
        self.assertIsNone(infra_journal.pending_intent(self.vault))
        kinds = [r["kind"] for r in infra_journal._read(infra_journal.journal_path(self.vault))]
        self.assertEqual(kinds[-4:], ["intent", "rollback", "intent", "commit"])
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)
        self.assertFalse(submission.exists())
        self.assertTrue((self.dmp.SUBMISSION_DONE / submission.name).exists())
        self.assertEqual(self._state()["processed_event_ids"], [submission.stem])
        # The written fact is committed: a later recovery must not remove it.
        self.assertFalse(infra_journal.recover(self.vault)["recovered"])
        self.assertIn(UNCLASSIFIED_FACT, self._fallback_text())

    def test_archive_move_failure_keeps_every_event_pending(self):
        stuck = self._write_submission(
            "hermes-20261219-100300-01.md", [NORMAL_FACT, UNCLASSIFIED_FACT]
        )
        moved = self._write_submission(
            "hermes-20261219-100301-01.md", [UNCLASSIFIED_FACT_2]
        )
        original_replace = Path.replace

        def guarded_replace(path_self, target):
            if Path(path_self) == stuck:
                raise PermissionError("file in use")
            return original_replace(path_self, target)

        marked = []
        original_mark = self.dmp.mark_inbox_processed

        def spy_mark(ids, dry_run=False):
            marked.append(set(ids))
            return original_mark(ids, dry_run=dry_run)

        with patch.object(Path, "replace", guarded_replace), \
                patch.object(self.dmp, "mark_inbox_processed", side_effect=spy_mark):
            first = self._run()

        self.assertEqual(first["archive_failed_sources"], [str(stuck)])
        self.assertTrue(stuck.exists())
        self.assertFalse((self.dmp.SUBMISSION_DONE / stuck.name).exists())
        self.assertNotIn(stuck.stem, self._state()["processed_event_ids"])
        self.assertNotIn(stuck.stem, first["processed_event_ids"])
        self.assertTrue(all(stuck.stem not in ids for ids in marked))
        self.assertFalse(moved.exists())
        self.assertEqual(self._state()["processed_event_ids"], [moved.stem])

        second = self._run()

        self.assertEqual(second["candidates_new"], 2)
        statuses = {item["text"]: item["status"] for item in second["candidate_statuses"]}
        self.assertEqual(statuses[NORMAL_FACT], "duplicate")
        self.assertEqual(statuses[UNCLASSIFIED_FACT], "handoff_duplicate")
        self.assertFalse(stuck.exists())
        self.assertTrue((self.dmp.SUBMISSION_DONE / stuck.name).exists())
        self.assertEqual(
            sorted(self._state()["processed_event_ids"]),
            sorted([stuck.stem, moved.stem]),
        )
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)

    def test_failed_event_holds_every_event_of_same_source(self):
        ok_event, bad_event = "a" * 16, "b" * 16
        daily = self._write_daily(
            "2026-12-19.md", [(ok_event, NORMAL_FACT), (bad_event, UNCLASSIFIED_FACT)]
        )
        self.dmp.INBOX.write_text(
            f"- [ ] 2026-12-19 turn `{ok_event}`\n- [ ] 2026-12-19 turn `{bad_event}`\n",
            encoding="utf-8",
        )
        inbox_before = self.dmp.INBOX.read_bytes()

        with patch.object(handoff, "apply_changes", side_effect=OSError("temporary")):
            first = self._run()

        statuses = {item["event_id"]: item["status"] for item in first["candidate_statuses"]}
        self.assertEqual(statuses[ok_event], "promoted")
        self.assertEqual(statuses[bad_event], "held_handoff_failed")
        self.assertIn(str(daily), first["held_sources"])
        self.assertEqual(first["processed_event_ids"], [])
        self.assertEqual(first["inbox_marked"], 0)
        self.assertEqual(self._state()["processed_event_ids"], [])
        self.assertEqual(list(self._state()["pending_daily_sources"]), [self._key(daily)])
        self.assertEqual(self.dmp.INBOX.read_bytes(), inbox_before)

        second = self._run()

        self.assertEqual(sorted(second["processed_event_ids"]), [ok_event, bad_event])
        self.assertEqual(second["inbox_marked"], 2)
        self.assertEqual(sorted(self._state()["processed_event_ids"]), [ok_event, bad_event])
        self.assertEqual(self._fallback_text().count(UNCLASSIFIED_FACT), 1)

    def test_dry_run_with_missing_fallback_creates_nothing(self):
        self.fallback.unlink(missing_ok=True)
        self._write_submission(
            "hermes-20261219-100400-01.md", [NORMAL_FACT, UNCLASSIFIED_FACT]
        )
        self._write_daily("2026-12-19.md", [("c" * 16, UNCLASSIFIED_FACT_2)])
        self.dmp.INBOX.write_text(f"- [ ] 2026-12-19 turn `{'c' * 16}`\n", encoding="utf-8")
        before = self._snapshot()

        result = self._run(dry_run=True)

        self.assertTrue(result["dry_run"])
        statuses = {item["text"]: item["status"] for item in result["candidate_statuses"]}
        self.assertEqual(statuses[UNCLASSIFIED_FACT], "handoff_done")
        self.assertEqual(statuses[UNCLASSIFIED_FACT_2], "handoff_done")
        self.assertFalse(self.fallback.exists())
        self.assertFalse((self.root / "journal").exists())
        self.assertEqual(self._snapshot(), before)

    def test_mixed_batch_failed_handoff_does_not_mark_state(self):
        self._write_submission(
            "codex-20261219-100000-01.md",
            [NORMAL_FACT, UNCLASSIFIED_FACT],
        )
        with patch.object(handoff, "apply_changes", side_effect=OSError("temporary")):
            result = self._run()

        failed = next(
            item for item in result["candidate_statuses"]
            if item["text"] == UNCLASSIFIED_FACT
        )
        self.assertEqual(failed["status"], "held_handoff_failed")
        self.assertEqual(self._state(), {"processed_event_ids": []})
        self.assertFalse((self.dmp.SUBMISSION_DONE / "codex-20261219-100000-01.md").exists())
        self.assertTrue((self.dmp.SUBMISSION_DIR / "codex-20261219-100000-01.md").exists())
        self.assertNotIn(UNCLASSIFIED_FACT, self.fallback.read_text(encoding="utf-8") if self.fallback.exists() else "")

    def test_retry_after_failure_writes_once_then_marks_precise_state(self):
        submission = self._write_submission(
            "hermes-20261219-100001-01.md",
            [NORMAL_FACT, UNCLASSIFIED_FACT],
        )
        with patch.object(handoff, "apply_changes", side_effect=OSError("temporary")):
            first = self._run()
        self.assertEqual(self._state(), {"processed_event_ids": []})
        self.assertTrue(submission.exists())

        second = self._run()
        self.assertEqual(second["handoff"]["handed_off"], 1)
        state = self._state()
        self.assertEqual(state["processed_event_ids"], ["hermes-20261219-100001-01"])
        self.assertFalse(submission.exists())
        self.assertTrue((self.dmp.SUBMISSION_DONE / submission.name).exists())
        self.assertEqual(
            self.fallback.read_text(encoding="utf-8").count(UNCLASSIFIED_FACT), 1
        )

        before = self.fallback.read_text(encoding="utf-8")
        third = self._run()
        self.assertEqual(third["candidates_new"], 0)
        self.assertEqual(third["handoff"]["handed_off"], 0)
        self.assertEqual(self.fallback.read_text(encoding="utf-8"), before)

    def test_partial_unclassified_success_does_not_release_failed_sibling(self):
        submission = self._write_submission(
            "hermes-20261219-100002-01.md",
            [UNCLASSIFIED_FACT, UNCLASSIFIED_FACT_2],
        )

        def selective_fail(*args, **kwargs):
            changeset = args[1] if len(args) > 1 else kwargs.get("changeset")
            text = changeset.changes[0].after_text
            if UNCLASSIFIED_FACT_2 in text:
                raise OSError("second candidate failed")
            return original_apply(*args, **kwargs)

        original_apply = handoff.apply_changes
        with patch.object(handoff, "apply_changes", side_effect=selective_fail):
            result = self._run()

        statuses = {item["text"]: item["status"] for item in result["candidate_statuses"]}
        self.assertEqual(statuses[UNCLASSIFIED_FACT], "handoff_done")
        self.assertEqual(statuses[UNCLASSIFIED_FACT_2], "held_handoff_failed")
        self.assertEqual(self._state(), {"processed_event_ids": []})
        self.assertTrue(submission.exists())
        self.assertFalse((self.dmp.SUBMISSION_DONE / submission.name).exists())
        fallback_text = self.fallback.read_text(encoding="utf-8")
        self.assertIn(UNCLASSIFIED_FACT, fallback_text)
        self.assertNotIn(UNCLASSIFIED_FACT_2, fallback_text)

    def test_canonical_duplicate_completes_handoff_without_rewrite(self):
        canonical = self.vault / "50-Agent-Context" / "常用路径与环境.md"
        canonical.write_text(
            canonical.read_text(encoding="utf-8").rstrip()
            + f"\n- {UNCLASSIFIED_FACT}（写入 2026-12-19｜来源：测试）\n",
            encoding="utf-8",
        )
        submission = self._write_submission(
            "hermes-20261219-100003-01.md", [UNCLASSIFIED_FACT]
        )
        before = canonical.read_text(encoding="utf-8")

        result = self._run()

        self.assertEqual(result["handoff"]["duplicates"], 1)
        self.assertEqual(result["handoff"]["handed_off"], 0)
        self.assertEqual(self._state()["processed_event_ids"], ["hermes-20261219-100003-01"])
        self.assertTrue((self.dmp.SUBMISSION_DONE / submission.name).exists())
        self.assertFalse(submission.exists())
        self.assertEqual(canonical.read_text(encoding="utf-8"), before)
        self.assertFalse(self.fallback.exists() and UNCLASSIFIED_FACT in self.fallback.read_text(encoding="utf-8"))

    def test_dry_run_writes_no_persistent_state(self):
        submission = self._write_submission(
            "hermes-20261219-100004-01.md",
            [NORMAL_FACT],
        )
        inbox_note = self.dmp.ARCHIVE_DIR / "2026-12-19.md"
        inbox_note.write_text(
            "## 12:00:00 turn `abcdef0123456789`\n\n"
            "### 候选长期事实 / 待整理重点\n"
            f"- {UNCLASSIFIED_FACT}\n",
            encoding="utf-8",
        )
        before = {
            "fallback": self.fallback.read_bytes() if self.fallback.exists() else None,
            "submission": submission.read_bytes(),
            "inbox_note": inbox_note.read_bytes(),
            "env": (self.vault / "50-Agent-Context" / "常用路径与环境.md").read_bytes(),
        }

        result = self._run(dry_run=True)

        self.assertTrue(result["dry_run"])
        self.assertEqual(self._state(), {"processed_event_ids": []})
        self.assertEqual(submission.read_bytes(), before["submission"])
        self.assertEqual(inbox_note.read_bytes(), before["inbox_note"])
        self.assertEqual((self.vault / "50-Agent-Context" / "常用路径与环境.md").read_bytes(), before["env"])
        self.assertFalse((self.dmp.SUBMISSION_DONE / submission.name).exists())

    def test_normal_and_conflict_paths_are_preserved(self):
        normal_submission = self._write_submission(
            "hermes-20261219-100005-01.md", [NORMAL_FACT]
        )
        conflict_submission = self._write_submission(
            "hermes-20261219-100006-01.md", [CONFLICT_FACT]
        )
        original_append = self.dmp.append_grouped

        def append_with_conflict(candidates, dry_run=False):
            result = original_append(candidates, dry_run=dry_run)
            result["conflicts"] = [{
                "text": CONFLICT_FACT,
                "day": "2026-12-19",
                "source": str(conflict_submission),
                "origin": "submission",
                "conflict": "- 长期配置：端口是 8080，服务名是 alpha。（写入 2026-12-18｜来源：测试）",
                "target_rel": "50-Agent-Context\\常用路径与环境.md",
            }]
            return result

        with patch.object(self.dmp, "append_grouped", side_effect=append_with_conflict):
            result = self._run()

        self.assertGreaterEqual(result["added_items"], 1)
        self.assertGreaterEqual(len(result.get("conflicts") or []), 1)
        self.assertGreaterEqual(result["conflicts_queued"], 1)
        self.assertFalse(normal_submission.exists())
        self.assertTrue((self.dmp.SUBMISSION_DONE / normal_submission.name).exists())
        self.assertTrue(conflict_submission.exists())
        self.assertFalse((self.dmp.SUBMISSION_DONE / conflict_submission.name).exists())
        self.assertIn("待裁决", self.dmp.CONFLICT_QUEUE.read_text(encoding="utf-8"))
        self.assertIn("hermes-20261219-100005-01", self._state()["processed_event_ids"])
        self.assertNotIn("hermes-20261219-100006-01", self._state()["processed_event_ids"])


if __name__ == "__main__":
    unittest.main()
