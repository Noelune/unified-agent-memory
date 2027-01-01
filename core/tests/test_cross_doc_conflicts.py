# -*- coding: utf-8 -*-
"""Cross-document conflict detection (batch A).

The target-note comparison could never see a contradiction that lived in a
different canonical note: "同步端口为 9443" classifies into env while the old
"同步端口为 8443" sat in rules — invisible forever. review() now recalls
corpus-wide candidates and applies the same subject/value rules.
"""
from __future__ import annotations

import io
import json
import sqlite3
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import promoter

from unified_memory.app.govern.queue import read_conflicts
from unified_memory.infra.vault import canonical_dir, canonical_path, read_maybe, situation_dir

OLD_LINE = "- 同步端口为 8443（写入 2026-01-01｜来源：Agent提交区/old-20260101-01.md）\n"

def _submit(vault: Path, name: str, fact: str) -> None:
    inbox = canonical_dir(vault) / "Agent提交区"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / name).write_text("- " + fact + "\n", encoding="utf-8")

class CrossDocConflictTests(unittest.TestCase):
    def setUp(self) -> None:
        self.vault = make_scratch_vault()

    def tearDown(self) -> None:
        destroy_scratch(self.vault)

    def test_contradiction_in_another_note_is_queued(self) -> None:
        rules = canonical_path(self.vault, "rules")
        rules.write_text(
            rules.read_text(encoding="utf-8") + "\n" + OLD_LINE, encoding="utf-8"
        )
        _submit(self.vault, "tester-20260101-01.md", "同步端口为 9443")
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["cross_conflicts"], 1)
        self.assertFalse(any(p["fact"] == "同步端口为 9443" for p in result["pending"]))
        entries = read_conflicts(self.vault)
        self.assertTrue(
            any(
                e.get("新") == "同步端口为 9443" and e.get("跨文档") == "工程执行规则.md"
                for e in entries
            )
        )

    def test_final_lexical_search_failure_blocks_promotion(self) -> None:
        from unittest.mock import patch

        rules = canonical_path(self.vault, "rules")
        rules.write_text(read_maybe(rules) + "\n" + OLD_LINE, encoding="utf-8")
        fact = "同步端口为 9443"
        source = "tester-20260101-01.md"
        _submit(self.vault, source, fact)
        failure = OSError("lexical search unavailable")
        with patch("unified_memory.app.govern.review.lexical_search", side_effect=failure) as search:
            try:
                result = promoter.review(self.vault, verbose=False)
            except RuntimeError as error:
                self.assertIs(error.__cause__, failure)
            else:
                promoter.write_pending_list(self.vault, result)
                promoter.apply_pending(self.vault, verbose=False)

        search.assert_called()
        self.assertEqual(read_conflicts(self.vault), [])
        self.assertFalse(
            fact in read_maybe(canonical_path(self.vault, "env")),
            f"Promoted {fact} despite failed cross-document search",
        )
        self.assertTrue((canonical_dir(self.vault) / "Agent提交区" / source).exists())

    def test_database_error_inside_lexical_search_blocks_auto_promotion(self) -> None:
        from unittest.mock import patch
        from unified_memory.app.govern.review import CrossDocCheckError
        from unified_memory.infra.schedule import read_schedule_state

        rules = canonical_path(self.vault, "rules")
        rules.write_text(read_maybe(rules) + "\n" + OLD_LINE, encoding="utf-8")
        source = "tester-20260101-01.md"
        _submit(self.vault, source, "同步端口为 9443")
        promoter.review(self.vault, verbose=False)
        entries = read_conflicts(self.vault)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["新"], "同步端口为 9443")
        self.assertEqual(entries[0]["跨文档"], "工程执行规则.md")

        failure = sqlite3.DatabaseError("index query failed")

        class FailingConnection:
            def execute(self, *_args, **_kwargs):
                raise failure

            def close(self):
                return None

        with patch("unified_memory.infra.store.search_queries.get_conn", return_value=FailingConnection()):
            with self.assertRaises(CrossDocCheckError) as raised:
                promoter.auto_promote_outcome(self.vault)

        self.assertIs(raised.exception.__cause__, failure)
        self.assertTrue((canonical_dir(self.vault) / "Agent提交区" / source).exists())
        self.assertNotIn("同步端口为 9443", read_maybe(canonical_path(self.vault, "env")))
        self.assertNotIn("last_promote", read_schedule_state(self.vault))

    def test_same_sentence_in_another_note_is_not_a_conflict(self) -> None:
        rules = canonical_path(self.vault, "rules")
        rules.write_text(
            rules.read_text(encoding="utf-8")
            + "\n- 备份目录是 D:/backups（写入 2026-01-01｜来源：Agent提交区/old-20260101-01.md）\n",
            encoding="utf-8",
        )
        _submit(self.vault, "tester-20260101-01.md", "备份目录是 D:/backups")
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["cross_conflicts"], 0)
        self.assertTrue(
            any(p["fact"] == "备份目录是 D:/backups" for p in result["pending"])
        )
        self.assertEqual(read_conflicts(self.vault), [])

    def test_lookalike_templates_are_not_conflicts(self) -> None:
        rules = canonical_path(self.vault, "rules")
        rules.write_text(
            rules.read_text(encoding="utf-8")
            + "\n- 默认模型是 openrouter/free（写入 2026-01-01｜来源：Agent提交区/old-20260101-01.md）\n",
            encoding="utf-8",
        )
        _submit(self.vault, "tester-20260101-01.md", "可用模型是 openrouter/free")
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["cross_conflicts"], 0)
        self.assertEqual(read_conflicts(self.vault), [])

    def test_target_note_conflict_still_works(self) -> None:
        env = canonical_path(self.vault, "env")
        env.write_text(
            env.read_text(encoding="utf-8")
            + "\n- 同步端口为 8443（写入 2026-01-01｜来源：Agent提交区/old-20260101-01.md）\n",
            encoding="utf-8",
        )
        _submit(self.vault, "tester-20260101-01.md", "同步端口为 9443")
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["conflicts"], 1)
        entries = read_conflicts(self.vault)
        self.assertTrue(any(e.get("新") == "同步端口为 9443" for e in entries))
        # Same-note hits carry no 跨文档 field.
        self.assertTrue(all(not e.get("跨文档") for e in entries))

class GovernanceFailureRecoveryTests(unittest.TestCase):
    """P0-2 / P0-3: ledger failures must stay retryable and stale propagation
    entries must resolve the final ACTIVE successor, never an intermediate."""

    def setUp(self) -> None:
        self.vault = make_scratch_vault()
        self.rules = canonical_path(self.vault, "rules")
        self.env = canonical_path(self.vault, "env")

    def tearDown(self) -> None:
        destroy_scratch(self.vault)

    def _seed_rules_and_queue(self):
        self.rules.write_text(
            self.rules.read_text(encoding="utf-8") + "\n" + OLD_LINE, encoding="utf-8"
        )
        from unified_memory.app.maintain import backfill as backfill_mod

        backfill_mod.run_backfill(self.vault)
        _submit(self.vault, "tester-20260101-01.md", "同步端口为 9443")
        promoter.review(self.vault, verbose=False)
        entries = read_conflicts(self.vault)
        self.assertEqual(len(entries), 1, entries)
        return entries[0]

    def _propagation_entry(self, replacements=("备份目录改用 D:/backups",)):
        for doc, fact in (
            (self.env, "备份目录是 C:/backups"),
            (self.rules, "备份目录在 C:/backups"),
        ):
            doc.write_text(
                read_maybe(doc)
                + "\n- "
                + fact
                + "（写入 2026-01-01｜来源：Agent提交区/old.md）\n",
                encoding="utf-8",
            )
        from unified_memory.app.maintain import backfill as backfill_mod

        backfill_mod.run_backfill(self.vault)
        for i, fact in enumerate(replacements, 1):
            _submit(self.vault, f"tester-20260101-0{i}.md", fact)
            reviewed = promoter.review(self.vault, verbose=False)
            promoter.write_pending_list(self.vault, reviewed)
            promoter.apply_pending(self.vault, verbose=False)
        return read_conflicts(self.vault)

    def _ledger(self):
        from unified_memory.infra.store import get_conn

        conn = get_conn(self.vault)
        try:
            claims = {
                row["text"]: dict(row)
                for row in conn.execute("SELECT id, text, status, valid_to FROM claims").fetchall()
            }
            links = [dict(r) for r in conn.execute("SELECT src, dst, kind FROM links").fetchall()]
            events = [dict(r) for r in conn.execute("SELECT op, target FROM events").fetchall()]
            occ = [dict(r) for r in conn.execute("SELECT claim_id, doc FROM occurrences").fetchall()]
        finally:
            conn.close()
        return claims, links, events, occ

    def test_ledger_failure_keeps_entry_and_retry_completes(self):
        from unittest.mock import patch
        from unified_memory.app.govern import decide as decide_mod

        entry = self._seed_rules_and_queue()
        src = canonical_dir(self.vault) / "Agent提交区" / entry["来源"]
        with patch.object(decide_mod, "_ledger_after_replace", side_effect=OSError("injected ledger failure")):
            with self.assertRaises(OSError):
                decide_mod.decide(self.vault, entry, "用新")

        self.assertEqual(len(read_conflicts(self.vault)), 1, "entry must stay queued after ledger failure")
        self.assertTrue(src.is_file(), "source must stay in the inbox until the ruling is complete")
        log_path = situation_dir(self.vault) / "事实冲突已裁决.md"
        self.assertEqual(read_maybe(log_path).count("裁决：用新"), 1, "log written once before ledger failure")

        retry = decide_mod.decide(self.vault, entry, "用新")
        self.assertTrue(retry["ok"], retry)
        self.assertEqual(read_conflicts(self.vault), [])
        self.assertFalse(src.exists())
        self.assertTrue((canonical_dir(self.vault) / "Agent提交区" / "已处理" / entry["来源"]).is_file())
        claims, links, events, _occ = self._ledger()
        self.assertEqual(claims["同步端口为 8443"]["status"], "superseded")
        self.assertIsNotNone(claims["同步端口为 8443"]["valid_to"])
        self.assertEqual(claims["同步端口为 9443"]["status"], "active")
        old_id, new_id = claims["同步端口为 8443"]["id"], claims["同步端口为 9443"]["id"]
        self.assertEqual(
            [l for l in links if l["src"] == old_id and l["dst"] == new_id and l["kind"] == "supersedes"],
            [{"src": old_id, "dst": new_id, "kind": "supersedes"}],
        )
        self.assertEqual(len([e for e in events if e["target"] == old_id and e["op"] == "supersede"]), 1)
        log = read_maybe(situation_dir(self.vault) / "事实冲突已裁决.md")
        self.assertEqual(log.count("裁决：用新"), 1)

        again = decide_mod.decide(self.vault, entry, "用新")
        self.assertFalse(again["ok"])
        self.assertEqual(again["reason"], "not-found")

    def _record_only_notes(self):
        return {
            path: path.read_bytes() if path.exists() else None
            for path in (self.rules, self.env)
        }

    def _seed_record_only(self):
        from unified_memory.domain.conflict import entry_key

        entry = self._seed_rules_and_queue()
        self.source = canonical_dir(self.vault) / "Agent提交区" / entry["来源"]
        self.submitted = self.source.read_bytes()
        return entry_key(entry), self._record_only_notes()

    def _decide_by_key(self, key, choice):
        import json
        from unified_memory.app.govern.commands import cmd_decide

        return json.loads(cmd_decide(str(self.vault), key, choice, as_json=True))["data"]

    def _interrupt_record_only(self, operation):
        from unittest.mock import patch
        from unified_memory.app.govern import decide as decide_mod

        key, notes = self._seed_record_only()
        original = getattr(decide_mod, operation)

        def interrupt_after_write(*args, **kwargs):
            original(*args, **kwargs)
            raise OSError(f"interrupted after {operation}")

        with patch.object(decide_mod, operation, side_effect=interrupt_after_write):
            with self.assertRaisesRegex(OSError, f"interrupted after {operation}"):
                self._decide_by_key(key, "保留旧")

        log = read_maybe(situation_dir(self.vault) / "事实冲突已裁决.md")
        self.assertEqual(log.count("｜裁决：保留旧｜"), 1)
        self.assertEqual(self._record_only_notes(), notes)
        return key, notes

    def _assert_record_only_effects(self, choice, stage):
        from unified_memory.infra.store import audit_rows

        log = read_maybe(situation_dir(self.vault) / "事实冲突已裁决.md")
        logged = stage != "prepared"
        self.assertEqual(log.count("｜裁决："), int(logged))
        self.assertEqual(log.count(f"｜裁决：{choice}｜"), int(logged))
        self.assertEqual(len(read_conflicts(self.vault)), int(stage in ("prepared", "logged")))
        archive = self.source.parent / "已处理"
        copies = list(archive.glob(f"{self.source.stem}*.md"))
        if stage in ("archived", "audited"):
            self.assertFalse(self.source.exists())
            self.assertEqual(copies, [archive / self.source.name])
            self.assertEqual(copies[0].read_bytes(), self.submitted)
        else:
            self.assertEqual(copies, [])
            self.assertEqual(self.source.read_bytes(), self.submitted)
        actions = [row["action"] for row in audit_rows(self.vault) if row["action"].startswith("decide:")]
        self.assertEqual(actions, [f"decide:{choice}"] if stage == "audited" else [])

    def _assert_record_only_resumes(self, key, notes, choice="保留旧"):
        from unified_memory.app.govern import decision_tx

        result = self._decide_by_key(key, choice)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["applied"])
        self._assert_record_only_effects(choice, "audited")
        self.assertFalse(decision_tx.record_path(self.vault, key).exists())
        self.assertEqual(self._record_only_notes(), notes)

        duplicate = self._decide_by_key(key, choice)
        self.assertFalse(duplicate["ok"], duplicate)
        self.assertEqual(duplicate["reason"], "not-found")
        self._assert_record_only_effects(choice, "audited")
        self.assertFalse(decision_tx.record_path(self.vault, key).exists())
        self.assertEqual(self._record_only_notes(), notes)

    def test_record_only_does_not_match_old_value_prefix(self):
        from unified_memory.app.govern.queue import record_adjudication
        from unified_memory.domain.conflict import entry_key

        entry = self._seed_rules_and_queue()
        previous = {**entry, "旧": entry["旧"] + "0"}
        record_adjudication(self.vault, previous, "保留旧")

        result = self._decide_by_key(entry_key(entry), "保留旧")
        self.assertTrue(result["ok"], result)
        log = read_maybe(situation_dir(self.vault) / "事实冲突已裁决.md")
        rulings = [line.partition("｜裁决：")[2] for line in log.splitlines() if "｜裁决：" in line]
        self.assertEqual(rulings, [
            f"保留旧｜新：{entry['新']}｜旧：{previous['旧']}",
            f"保留旧｜新：{entry['新']}｜旧：{entry['旧']}",
        ])

    def test_record_only_resumes_after_adjudication_write(self):
        key, notes = self._interrupt_record_only("record_adjudication")
        self.assertEqual(len(read_conflicts(self.vault)), 1)
        self._assert_record_only_resumes(key, notes)

    def test_record_only_resumes_by_key_after_dequeue(self):
        key, notes = self._interrupt_record_only("remove_conflict")
        self.assertEqual(read_conflicts(self.vault), [])
        self._assert_record_only_resumes(key, notes)

    def test_record_only_resumes_after_archive(self):
        key, notes = self._interrupt_record_only("archive_settled_source")
        self._assert_record_only_effects("保留旧", "archived")
        self._assert_record_only_resumes(key, notes)

    def test_record_only_resumes_after_audit(self):
        key, notes = self._interrupt_record_only("_record_decision_audit")
        self._assert_record_only_effects("保留旧", "audited")
        self._assert_record_only_resumes(key, notes)

    def _check_record_only_stage_save(self, stage, timing):
        from unittest.mock import patch
        from unified_memory.app.govern import decision_tx

        key, notes = self._seed_record_only()
        stages = ("prepared", "logged", "dequeued", "archived", "audited")
        save = decision_tx.save_decision
        message = f"interrupted {timing} saving {stage}"

        def interrupt_save(vault, tx):
            if tx["stage"] != stage:
                return save(vault, tx)
            if timing == "after":
                save(vault, tx)
            raise OSError(message)

        with patch.object(decision_tx, "save_decision", side_effect=interrupt_save):
            with self.assertRaisesRegex(OSError, message):
                self._decide_by_key(key, "跳过")

        saved_index = stages.index(stage) - int(timing == "before")
        pending = decision_tx.load_decision(self.vault, key)
        if saved_index < 0:
            self.assertFalse(decision_tx.record_path(self.vault, key).exists())
        else:
            self.assertIsNotNone(pending)
            self.assertEqual(pending["stage"], stages[saved_index])
            self.assertEqual(pending["choice"], "跳过")
        self.assertEqual(self._record_only_notes(), notes)
        self._assert_record_only_effects("跳过", stage)
        self._assert_record_only_resumes(key, notes, "跳过")

    def test_record_only_before_prepared_save(self):
        self._check_record_only_stage_save("prepared", "before")

    def test_record_only_after_prepared_save(self):
        self._check_record_only_stage_save("prepared", "after")

    def test_record_only_before_logged_save(self):
        self._check_record_only_stage_save("logged", "before")

    def test_record_only_after_logged_save(self):
        self._check_record_only_stage_save("logged", "after")

    def test_record_only_before_dequeued_save(self):
        self._check_record_only_stage_save("dequeued", "before")

    def test_record_only_after_dequeued_save(self):
        self._check_record_only_stage_save("dequeued", "after")

    def test_record_only_before_archived_save(self):
        self._check_record_only_stage_save("archived", "before")

    def test_record_only_after_archived_save(self):
        self._check_record_only_stage_save("archived", "after")

    def test_record_only_before_audited_save(self):
        self._check_record_only_stage_save("audited", "before")

    def test_record_only_after_audited_save(self):
        self._check_record_only_stage_save("audited", "after")

    def test_pending_record_only_blocks_replace_before_dequeue(self):
        from unified_memory.app.govern import decision_tx

        key, notes = self._interrupt_record_only("record_adjudication")
        pending = decision_tx.load_decision(self.vault, key)
        queued = read_conflicts(self.vault)
        log_path = situation_dir(self.vault) / "事实冲突已裁决.md"
        log_before = log_path.read_bytes()

        refused = self._decide_by_key(key, "用新")
        self.assertFalse(refused["ok"], refused)
        self.assertEqual(refused["reason"], "in-progress")
        self.assertIsNotNone(pending)
        self.assertEqual(decision_tx.load_decision(self.vault, key), pending)
        self.assertEqual(read_conflicts(self.vault), queued)
        self.assertEqual(log_path.read_bytes(), log_before)
        self.assertEqual(self._record_only_notes(), notes)
        self._assert_record_only_resumes(key, notes)

    def test_pending_replace_blocks_record_only_before_dequeue(self):
        from unittest.mock import patch
        from unified_memory.app.govern import decide as decide_mod, decision_tx

        entry = self._seed_rules_and_queue()
        key = decision_tx.key_for(entry)
        with patch.object(decide_mod, "remove_conflict", side_effect=OSError("dequeue interrupted")):
            with self.assertRaisesRegex(OSError, "dequeue interrupted"):
                decide_mod.decide(self.vault, entry, "用新")

        pending = decision_tx.load_decision(self.vault, key)
        self.assertIsNotNone(pending)
        self.assertEqual(pending["stage"], "carriers")
        self.assertEqual(read_conflicts(self.vault), [entry])
        log_path = situation_dir(self.vault) / "事实冲突已裁决.md"
        log = read_maybe(log_path)
        self.assertEqual(log.count("裁决：用新"), 1)

        blocked = decide_mod.decide(self.vault, entry, "保留旧")
        self.assertEqual(blocked["reason"], "in-progress", blocked)
        self.assertFalse(blocked["ok"])
        self.assertEqual(read_maybe(log_path), log)
        self.assertEqual(read_conflicts(self.vault), [entry])
        self.assertEqual(decision_tx.load_decision(self.vault, key), pending)

        retry = decide_mod.decide(self.vault, entry, "用新")
        self.assertTrue(retry["ok"], retry)
        self.assertEqual(read_conflicts(self.vault), [])
        self.assertIsNone(decision_tx.load_decision(self.vault, key))
        self.assertEqual(read_maybe(log_path), log)

    def test_propagation_ledger_failure_resumes_and_completes(self):
        from unittest.mock import patch
        from unified_memory.app.govern import decide as decide_mod

        entries = self._propagation_entry()
        entry = entries[0]
        self.assertEqual(entry["来源"], "supersede-scan")
        with patch.object(decide_mod, "_ledger_after_replace", side_effect=OSError("ledger down")):
            with self.assertRaises(OSError):
                decide_mod.decide(self.vault, entry, "用新")
        self.assertEqual(len(read_conflicts(self.vault)), 1)

        retry = decide_mod.decide(self.vault, entry, "用新")
        self.assertTrue(retry["ok"], retry)
        self.assertEqual(read_conflicts(self.vault), [])
        rules_text = read_maybe(self.rules)
        self.assertNotIn("备份目录在 C:/backups", rules_text.partition("## 已取代")[0])
        self.assertIn("备份目录在 C:/backups", rules_text.partition("## 已取代")[2])
        claims, links, events, _occ = self._ledger()
        carrier_id = claims["备份目录在 C:/backups"]["id"]
        final_id = claims["备份目录改用 D:/backups"]["id"]
        self.assertEqual(claims["备份目录在 C:/backups"]["status"], "superseded")
        self.assertIsNotNone(claims["备份目录在 C:/backups"]["valid_to"])
        self.assertEqual(claims["备份目录改用 D:/backups"]["status"], "active")
        self.assertEqual(
            [l for l in links if l["src"] == carrier_id and l["dst"] == final_id and l["kind"] == "supersedes"],
            [{"src": carrier_id, "dst": final_id, "kind": "supersedes"}],
        )
        self.assertEqual(len([e for e in events if e["target"] == carrier_id and e["op"] == "supersede"]), 1)
        log = read_maybe(situation_dir(self.vault) / "事实冲突已裁决.md")
        self.assertEqual(log.count("裁决：用新"), 1)

    def test_decide_archive_failure_resumes_on_retry(self):
        from unittest.mock import patch
        from unified_memory.app.govern import decide as decide_mod
        from unified_memory.app.govern import promote as promote_mod

        entry = self._seed_rules_and_queue()
        src = canonical_dir(self.vault) / "Agent提交区" / entry["来源"]
        real_move = promote_mod.shutil.move

        def fail_once(*args, **kwargs):
            raise OSError("archive down")

        with patch.object(promote_mod.shutil, "move", side_effect=fail_once):
            with self.assertRaises(OSError):
                decide_mod.decide(self.vault, entry, "用新")

        self.assertEqual(read_conflicts(self.vault), [], "ruling complete, archive pending")
        self.assertTrue(src.is_file(), "source remains until archive succeeds")
        # Retry must resume from the pending decision, not return not-found.
        retry = decide_mod.decide(self.vault, entry, "用新")
        self.assertTrue(retry["ok"], retry)
        self.assertFalse(src.exists())
        self.assertTrue((canonical_dir(self.vault) / "Agent提交区" / "已处理" / entry["来源"]).is_file())

    def test_retry_does_not_remove_a_rewritten_conflict_with_same_id(self):
        from unittest.mock import patch
        from unified_memory.app.govern import decide as decide_mod, decision_tx

        self._seed_rules_and_queue()
        queue_path = situation_dir(self.vault) / "事实冲突待裁决.md"
        lines = queue_path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if line.startswith("- [ ] 冲突"):
                fields = json.loads(line[len("- [ ] 冲突 "):])
                fields["id"] = "stable-decision-id"
                lines[index] = "- [ ] 冲突 " + json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
                break
        queue_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        original = read_conflicts(self.vault)[0]
        key = decision_tx.key_for(original)

        with patch.object(decide_mod, "remove_conflict", side_effect=OSError("dequeue interrupted")):
            with self.assertRaisesRegex(OSError, "dequeue interrupted"):
                decide_mod.decide(self.vault, original, "保留旧")

        rewritten_lines = queue_path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(rewritten_lines):
            if line.startswith("- [ ] 冲突"):
                fields = json.loads(line[len("- [ ] 冲突 "):])
                fields["旧"] = "同步端口为 7443"
                rewritten_lines[index] = "- [ ] 冲突 " + json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
                break
        queue_path.write_text("\n".join(rewritten_lines) + "\n", encoding="utf-8")

        result = decide_mod.decide(self.vault, original, "保留旧")

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "conflict-changed")
        self.assertEqual(decision_tx.key_for(read_conflicts(self.vault)[0]), key)
        self.assertEqual(read_conflicts(self.vault)[0]["旧"], "同步端口为 7443")
        self.assertTrue(decision_tx.record_path(self.vault, key).is_file())

    def test_unreadable_decision_record_rejects_an_opposite_ruling(self):
        from unified_memory.app.govern import decision_tx

        key, _notes = self._interrupt_record_only("remove_conflict")
        record = decision_tx.record_path(self.vault, key)
        record.write_text("{", encoding="utf-8")

        result = self._decide_by_key(key, "用新")

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "transaction-unreadable")
        self.assertTrue(record.is_file())
        self.assertFalse(read_maybe(self.rules).count("同步端口为 9443"))

    def test_refused_decision_record_remains_resumable(self):
        from unittest.mock import patch
        from unified_memory.app.govern import decision_tx

        key, _notes = self._interrupt_record_only("remove_conflict")
        record = decision_tx.record_path(self.vault, key)
        real_read_text = Path.read_text

        def deny_record(path, *args, **kwargs):
            if path == record:
                raise PermissionError("decision record denied")
            return real_read_text(path, *args, **kwargs)

        with patch.object(Path, "read_text", deny_record):
            result = self._decide_by_key(key, "用新")

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "transaction-unreadable")
        self.assertTrue(record.is_file())

    def test_independent_same_facts_keep_separate_rulings_and_audits(self):
        from unified_memory.app.govern import decide as decide_mod
        from unified_memory.app.govern.queue import append_conflict
        from unified_memory.infra.store import audit_rows

        append_conflict(
            self.vault, "同步端口为 9443", "同步端口为 8443", "first.md", "env",
            extra={"id": "queue-one"},
        )
        append_conflict(
            self.vault, "同步端口为 9443", "同步端口为 8443", "second.md", "env",
            extra={"id": "queue-two"},
        )
        entries = read_conflicts(self.vault)
        self.assertEqual({entry["id"] for entry in entries}, {"queue-one", "queue-two"})

        self.assertTrue(decide_mod.decide(self.vault, entries[0], "保留旧", why="first reason")["ok"])
        self.assertTrue(decide_mod.decide(self.vault, entries[1], "保留旧", why="second reason")["ok"])

        log = read_maybe(situation_dir(self.vault) / "事实冲突已裁决.md")
        self.assertEqual(log.count("｜裁决：保留旧｜"), 2)
        self.assertIn("first reason", log)
        self.assertIn("second reason", log)
        audits = [row for row in audit_rows(self.vault) if row["action"] == "decide:保留旧"]
        self.assertEqual(len(audits), 2)
        self.assertTrue(any("first reason" in row["detail"] for row in audits))
        self.assertTrue(any("second reason" in row["detail"] for row in audits))
        self.assertEqual(read_conflicts(self.vault), [])

    def test_retry_does_not_archive_same_name_new_source(self):
        from unittest.mock import patch
        from unified_memory.app.govern import decide as decide_mod
        from unified_memory.app.govern import promote as promote_mod

        entry = self._seed_rules_and_queue()
        source = canonical_dir(self.vault) / "Agent提交区" / entry["来源"]
        with patch.object(promote_mod.shutil, "move", side_effect=OSError("archive interrupted")):
            with self.assertRaisesRegex(OSError, "archive interrupted"):
                decide_mod.decide(self.vault, entry, "用新")

        source.write_text("- 同步端口为 7443\n", encoding="utf-8")
        reviewed = promoter.review(self.vault, verbose=False)
        self.assertEqual(reviewed["conflicts"], 1)

        retry = decide_mod.decide(self.vault, entry, "用新")

        self.assertTrue(retry["ok"], retry)
        self.assertTrue(source.is_file())
        self.assertEqual(read_maybe(source), "- 同步端口为 7443\n")
        self.assertTrue(any(item["新"] == "同步端口为 7443" for item in read_conflicts(self.vault)))

    def test_propagation_after_two_replacements_uses_final_successor(self):
        from unified_memory.app.govern import decide as decide_mod

        entries = self._propagation_entry(("备份目录改用 D:/backups", "备份目录改用 E:/backups"))
        queued = [e for e in entries if e["来源"] == "supersede-scan"]
        entry = next(e for e in queued if e["旧"] == "备份目录是 C:/backups")
        result = decide_mod.decide(self.vault, entry, "用新")
        self.assertTrue(result["ok"], result)

        active_rules = read_maybe(self.rules).partition("## 已取代")[0]
        active_env = read_maybe(self.env).partition("## 已取代")[0]
        self.assertNotIn("备份目录在 C:/backups", active_rules)
        self.assertIn("备份目录在 C:/backups", read_maybe(self.rules).partition("## 已取代")[2])
        self.assertIn("备份目录改用 E:/backups", active_env)
        self.assertNotIn("备份目录改用 D:/backups", active_rules, "retired intermediate must not be re-activated")
        self.assertNotIn("备份目录改用 D:/backups", active_env, "D must not be active in env")
        claims, links, _events, occ = self._ledger()
        d = claims["备份目录改用 D:/backups"]
        e = claims["备份目录改用 E:/backups"]
        carrier = claims["备份目录在 C:/backups"]["id"]
        self.assertEqual(d["status"], "superseded")
        self.assertEqual(e["status"], "active")
        self.assertEqual(
            [l for l in links if l["src"] == carrier and l["dst"] == e["id"] and l["kind"] == "supersedes"],
            [{"src": carrier, "dst": e["id"], "kind": "supersedes"}],
        )
        self.assertFalse([o for o in occ if o["claim_id"] == d["id"] and "工程执行规则.md" in o["doc"]])

    def test_propagation_refuses_missing_successor(self):
        from unified_memory.app.govern import decide as decide_mod

        entries = self._propagation_entry()
        entry = dict(entries[0])
        entry["疑似旧值复述"] = "0000000000000000"
        before_rules = read_maybe(self.rules)
        before_env = read_maybe(self.env)
        result = decide_mod.decide(self.vault, entry, "用新")
        self.assertFalse(result["ok"])
        self.assertTrue(result["reason"].startswith("replacement"), result)
        self.assertEqual(len(read_conflicts(self.vault)), 1)
        self.assertEqual(read_maybe(self.rules), before_rules)
        self.assertEqual(read_maybe(self.env), before_env)

    def test_propagation_refuses_retired_successor_chain(self):
        from unified_memory.app.govern import decide as decide_mod
        from unified_memory.infra.store import get_conn

        entries = self._propagation_entry()
        entry = entries[0]
        conn = get_conn(self.vault)
        try:
            row = conn.execute("SELECT id FROM claims WHERE text = ?", ("备份目录改用 D:/backups",)).fetchone()
            conn.execute("UPDATE claims SET status = 'superseded', valid_to = '2026-12-18' WHERE id = ?", (row["id"],))
            conn.execute("DELETE FROM links WHERE src = ?", (row["id"],))
            conn.commit()
        finally:
            conn.close()
        before_rules = read_maybe(self.rules)
        result = decide_mod.decide(self.vault, entry, "用新")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "replacement-retired")
        self.assertEqual(len(read_conflicts(self.vault)), 1)
        self.assertEqual(read_maybe(self.rules), before_rules)

    def test_propagation_refuses_ambiguous_successor(self):
        from unified_memory.app.govern import decide as decide_mod
        from unified_memory.infra.store import get_conn

        entries = self._propagation_entry()
        entry = entries[0]
        conn = get_conn(self.vault)
        try:
            row = conn.execute("SELECT id FROM claims WHERE text = ?", ("备份目录改用 D:/backups",)).fetchone()
            conn.execute(
                "INSERT INTO claims (id, text, type, status, scope, valid_from, valid_to, recorded_at)"
                " VALUES ('feedfacefeedface', '备份目录改用 F:/backups', 'fact', 'active', 'default', '2026-12-18', NULL, '2026-12-18T00:00:00')"
            )
            conn.execute(
                "INSERT INTO links (src, dst, kind, decided_by, decided_at) VALUES (?, 'feedfacefeedface', 'supersedes', 'test', '2026-12-18')",
                (row["id"],),
            )
            conn.commit()
        finally:
            conn.close()
        before_rules = read_maybe(self.rules)
        result = decide_mod.decide(self.vault, entry, "用新")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "replacement-ambiguous")
        self.assertEqual(len(read_conflicts(self.vault)), 1)
        self.assertEqual(read_maybe(self.rules), before_rules)

    def test_propagation_refuses_successor_not_active_in_canonical(self):
        from unified_memory.app.govern import decide as decide_mod
        from unified_memory.infra.store import get_conn

        entries = self._propagation_entry()
        entry = entries[0]
        # The ledger still says D is active, but the canonical line is gone
        # (moved to history without a superseding claim).
        text = read_maybe(self.env)
        head, sep, tail = text.partition("## 已取代")
        moved = "\n".join(ln for ln in head.splitlines() if "备份目录改用 D:/backups" not in ln)
        if sep:
            self.env.write_text(moved + "\n\n## 已取代" + tail, encoding="utf-8")
        else:
            self.env.write_text(moved + "\n\n## 已取代\n\n- 备份目录改用 D:/backups\n", encoding="utf-8")
        before_rules = read_maybe(self.rules)
        result = decide_mod.decide(self.vault, entry, "用新")
        self.assertFalse(result["ok"], result)
        self.assertIn(result["reason"], ("replacement-inactive", "replacement-missing"))
        self.assertEqual(len(read_conflicts(self.vault)), 1)
        self.assertEqual(read_maybe(self.rules), before_rules)


if __name__ == "__main__":
    unittest.main()


class CrossDocDecideTests(unittest.TestCase):
    """M01: 用新 on a cross-document conflict must retire the old fact in the
    note that actually holds it, not only in the classification target."""

    def setUp(self) -> None:
        self.vault = make_scratch_vault()
        self.rules = canonical_path(self.vault, "rules")
        self.env = canonical_path(self.vault, "env")
        self._seed_rules(OLD_LINE)

    def tearDown(self) -> None:
        destroy_scratch(self.vault)

    def _seed_rules(self, line: str) -> None:
        self.rules.write_text(
            self.rules.read_text(encoding="utf-8") + "\n" + line, encoding="utf-8"
        )
        from unified_memory.app.maintain import backfill as backfill_mod

        backfill_mod.run_backfill(self.vault)

    def _queue(self, fact: str = "同步端口为 9443", name: str = "tester-20260101-01.md"):
        _submit(self.vault, name, fact)
        promoter.review(self.vault, verbose=False)
        entries = read_conflicts(self.vault)
        self.assertEqual(len(entries), 1, entries)
        return entries[0]

    def _active(self, path: Path) -> str:
        return read_maybe(path).partition("## 已取代")[0]

    def _history(self, path: Path) -> str:
        return read_maybe(path).partition("## 已取代")[2]

    def _drop_line(self, path: Path, needle: str) -> None:
        kept = [ln for ln in read_maybe(path).splitlines() if needle not in ln]
        path.write_text("\n".join(kept) + "\n", encoding="utf-8")

    def test_use_new_retires_old_fact_in_the_cross_doc_note(self) -> None:
        from unified_memory.app.govern import decide as decide_mod
        from unified_memory.app.system import search_index
        from unified_memory.infra.store import get_conn

        entry = self._queue()
        self.assertEqual(entry["目标"], "env")
        self.assertEqual(entry["跨文档"], "工程执行规则.md")
        env_before = read_maybe(self.env)

        result = decide_mod.decide(self.vault, entry, "用新", why="9443 是当前值")

        self.assertTrue(result["ok"], result)
        self.assertTrue(result["applied"])
        self.assertTrue(result["target"].endswith("工程执行规则.md"), result["target"])
        rules_text = read_maybe(self.rules)
        self.assertIn("同步端口为 9443", self._active(self.rules))
        self.assertNotIn("同步端口为 8443", self._active(self.rules))
        self.assertIn("同步端口为 8443", self._history(self.rules))
        # The minimal cross-doc replacement writes into the confirmed old note;
        # 并存 is the decision that uses the classification target (env).
        self.assertEqual(read_maybe(self.env), env_before)
        self.assertEqual(read_conflicts(self.vault), [])
        log = read_maybe(situation_dir(self.vault) / "事实冲突已裁决.md")
        self.assertIn("用新", log)

        hits = search_index("同步端口", 10, self.vault)
        snippets = " ".join(row["snippet"] for row in hits["results"])
        self.assertIn("同步端口为 9443", snippets)
        self.assertNotIn("同步端口为 8443", snippets)

        conn = get_conn(self.vault)
        try:
            old_rows = conn.execute(
                "SELECT id, status, valid_to FROM claims WHERE text = ?", ("同步端口为 8443",)
            ).fetchall()
            new_rows = conn.execute(
                "SELECT id, status, valid_to FROM claims WHERE text = ?", ("同步端口为 9443",)
            ).fetchall()
            self.assertEqual(len(old_rows), 1)
            self.assertEqual(old_rows[0]["status"], "superseded")
            self.assertIsNotNone(old_rows[0]["valid_to"])
            self.assertEqual(len(new_rows), 1, "the new claim must be written once")
            self.assertEqual(new_rows[0]["status"], "active")
            link = conn.execute(
                "SELECT kind FROM links WHERE src = ? AND dst = ?",
                (old_rows[0]["id"], new_rows[0]["id"]),
            ).fetchone()
            self.assertIsNotNone(link)
            self.assertEqual(link["kind"], "supersedes")
            occ = conn.execute(
                "SELECT doc, line FROM occurrences WHERE claim_id = ?", (new_rows[0]["id"],)
            ).fetchall()
            self.assertEqual(len(occ), 1)
            self.assertEqual(occ[0]["doc"], "工程执行规则.md")
        finally:
            conn.close()

        # The old line keeps its identity in history (moved, not erased).
        from unified_memory.domain.markdown import claim_id_of

        history_lines = [ln for ln in self._history(self.rules).splitlines() if "同步端口为 8443" in ln]
        self.assertEqual(len(history_lines), 1)
        self.assertTrue(claim_id_of(history_lines[0]))
        new_lines = [ln for ln in self._active(self.rules).splitlines() if "同步端口为 9443" in ln]
        self.assertEqual(len(new_lines), 1)
        self.assertTrue(claim_id_of(new_lines[0]))

    def test_decide_recovers_pending_journal_before_conflict_lookup(self) -> None:
        from unified_memory.app.govern import decide as decide_mod
        from unified_memory.domain.model import Change, ChangeSet
        from unified_memory.infra import journal, vault as vault_mod

        entry = self._queue()
        before = self.rules.read_text(encoding="utf-8")
        after = "".join(
            line for line in before.splitlines(keepends=True)
            if "同步端口为 8443" not in line
        )
        changeset = ChangeSet(
            actor="test", reason="uncommitted decision source",
            changes=(Change(op="rewrite_doc", doc=self.rules,
                            before_text=before, after_text=after),),
        )
        journal.write_intent(self.vault, changeset)
        vault_mod.atomic_write(self.rules, after)

        result = decide_mod.decide(self.vault, entry, "用新")

        self.assertTrue(result["ok"], result)
        self.assertEqual(read_conflicts(self.vault), [])
        self.assertIn("同步端口为 8443", self._history(self.rules))
        records = journal._read(journal.journal_path(self.vault))
        self.assertEqual([record["kind"] for record in records[-2:]], ["intent", "rollback"])

    def test_keep_both_cross_doc_writes_new_to_target_and_keeps_old(self) -> None:
        from unified_memory.app.govern import decide as decide_mod

        entry = self._queue()
        result = decide_mod.decide(self.vault, entry, "并存")

        self.assertTrue(result["ok"], result)
        self.assertTrue(result["applied"])
        self.assertTrue(result["target"].endswith("常用路径与环境.md"), result["target"])
        self.assertIn("同步端口为 9443", self._active(self.env))
        self.assertIn("同步端口为 8443", self._active(self.rules))
        self.assertNotIn("同步端口为 9443", self._active(self.rules))
        self.assertEqual(read_conflicts(self.vault), [])

    def test_same_doc_use_new_and_keep_both(self) -> None:
        from unified_memory.app.govern import decide as decide_mod

        env_old = "- 同步端口为 7443（写入 2026-01-01｜来源：Agent提交区/old-20260101-02.md）\n"
        self.env.write_text(read_maybe(self.env) + "\n" + env_old, encoding="utf-8")
        from unified_memory.app.maintain import backfill as backfill_mod

        backfill_mod.run_backfill(self.vault)
        entry = self._queue()
        self.assertEqual(entry["目标"], "env")
        self.assertFalse(entry.get("跨文档"))
        result = decide_mod.decide(self.vault, entry, "并存")
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["target"].endswith("常用路径与环境.md"))
        self.assertIn("同步端口为 9443", self._active(self.env))
        self.assertIn("同步端口为 7443", self._active(self.env))
        self.assertEqual(read_conflicts(self.vault), [])

        # 用新 on the same shape retires the old line in place.
        self._submit_named("tester-20260101-02.md", "同步端口为 9543")
        promoter.review(self.vault, verbose=False)
        entries = read_conflicts(self.vault)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["目标"], "env")
        result = decide_mod.decide(self.vault, entry, "用新")
        self.assertTrue(result["ok"], result)
        active = self._active(self.env)
        self.assertIn("同步端口为 9543", active)
        self.assertNotIn("同步端口为 7443", active)
        self.assertIn("同步端口为 7443", self._history(self.env))

    def _submit_named(self, name: str, fact: str) -> None:
        _submit(self.vault, name, fact)

    def test_use_new_refuses_when_old_fact_was_moved(self) -> None:
        from unified_memory.app.govern import decide as decide_mod

        entry = self._queue()
        coord = canonical_path(self.vault, "coord")
        coord.write_text(
            read_maybe(coord)
            + "\n- 同步端口为 8443（写入 2026-01-01｜来源：Agent提交区/old-20260101-01.md）\n",
            encoding="utf-8",
        )
        self._drop_line(self.rules, "8443")
        rules_before = read_maybe(self.rules)
        coord_before = read_maybe(coord)

        result = decide_mod.decide(self.vault, entry, "用新")

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "old-moved")
        self.assertEqual(read_maybe(self.rules), rules_before)
        self.assertEqual(read_maybe(coord), coord_before)
        self.assertEqual(len(read_conflicts(self.vault)), 1)
        self.assertFalse((situation_dir(self.vault) / "事实冲突已裁决.md").exists())

    def test_use_new_refuses_when_old_fact_already_retired(self) -> None:
        from unified_memory.app.govern import decide as decide_mod

        entry = self._queue()
        self._drop_line(self.rules, "8443")
        self.rules.write_text(
            read_maybe(self.rules) + "\n## 已取代\n\n" + OLD_LINE, encoding="utf-8"
        )
        rules_before = read_maybe(self.rules)

        result = decide_mod.decide(self.vault, entry, "用新")

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "old-retired")
        self.assertEqual(read_maybe(self.rules), rules_before)
        self.assertEqual(len(read_conflicts(self.vault)), 1)

    def test_use_new_refuses_when_old_fact_is_duplicated_across_notes(self) -> None:
        from unified_memory.app.govern import decide as decide_mod

        entry = self._queue()
        coord = canonical_path(self.vault, "coord")
        coord.write_text(read_maybe(coord) + "\n" + OLD_LINE, encoding="utf-8")
        rules_before = read_maybe(self.rules)
        coord_before = read_maybe(coord)

        result = decide_mod.decide(self.vault, entry, "用新")

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "old-ambiguous")
        self.assertEqual(read_maybe(self.rules), rules_before)
        self.assertEqual(read_maybe(coord), coord_before)
        self.assertEqual(len(read_conflicts(self.vault)), 1)

    def test_use_new_refuses_when_old_fact_is_missing(self) -> None:
        from unified_memory.app.govern import decide as decide_mod

        entry = self._queue()
        self._drop_line(self.rules, "8443")
        rules_before = read_maybe(self.rules)

        result = decide_mod.decide(self.vault, entry, "用新")

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "old-not-found")
        self.assertEqual(read_maybe(self.rules), rules_before)
        self.assertEqual(len(read_conflicts(self.vault)), 1)

    def test_duplicate_click_returns_not_found_and_only_one_ruling(self) -> None:
        from unified_memory.app.govern import decide as decide_mod

        entry = self._queue()
        first = decide_mod.decide(self.vault, entry, "用新")
        self.assertTrue(first["ok"], first)

        second = decide_mod.decide(self.vault, entry, "用新")

        self.assertFalse(second["ok"])
        self.assertEqual(second["reason"], "not-found")
        self.assertEqual(read_conflicts(self.vault), [])
        log = read_maybe(situation_dir(self.vault) / "事实冲突已裁决.md")
        self.assertEqual(log.count("裁决：用新"), 1)
        self.assertEqual(read_maybe(self.rules).count("同步端口为 9443"), 1)
        self.assertEqual(self._history(self.rules).count("同步端口为 8443"), 1)

    def test_cmd_decide_uses_real_queue_key_for_both_clicks(self) -> None:
        from unified_memory.app.govern.commands import cmd_decide
        from unified_memory.domain.conflict import entry_key
        import json

        entry = self._queue()
        key = entry_key(entry)
        first = json.loads(cmd_decide(str(self.vault), key, "用新", as_json=True))
        self.assertTrue(first["ok"], first)
        self.assertTrue(first["data"]["applied"])
        second = json.loads(cmd_decide(str(self.vault), key, "用新", as_json=True))
        self.assertFalse(second["ok"])
        self.assertEqual(second["data"]["reason"], "not-found")
        self.assertEqual(read_conflicts(self.vault), [])

    def test_adjudicate_keeps_entry_and_shows_real_reason_for_location_failure(self) -> None:
        from unittest.mock import patch
        from unified_memory.app.govern.decide import adjudicate

        self._queue()
        self._drop_line(self.rules, "8443")
        out = io.StringIO()
        with patch("builtins.input", return_value="用新"), redirect_stdout(out):
            adjudicate(self.vault)

        printed = out.getvalue()
        self.assertIn("old-not-found", printed)
        self.assertNotIn("treated as 跳过", printed)
        self.assertEqual(len(read_conflicts(self.vault)), 1)
        log_path = situation_dir(self.vault) / "事实冲突已裁决.md"
        self.assertNotIn("跳过", read_maybe(log_path) if log_path.exists() else "")

    def test_adjudicate_still_treats_unknown_choice_as_skip(self) -> None:
        from unittest.mock import patch
        from unified_memory.app.govern.decide import adjudicate

        self._queue()
        out = io.StringIO()
        with patch("builtins.input", return_value="用旧的"), redirect_stdout(out):
            adjudicate(self.vault)

        printed = out.getvalue()
        self.assertIn("unknown choice", printed)
        self.assertEqual(read_conflicts(self.vault), [])
        self.assertIn("跳过", read_maybe(situation_dir(self.vault) / "事实冲突已裁决.md"))

    def test_use_new_on_propagation_entry_retires_the_carrier(self) -> None:
        from unified_memory.app.govern import decide as decide_mod
        from unified_memory.infra.store import get_conn

        # Old fact lives in env; a paraphrase (carrier) lives in rules. A
        # supersession in env queues the carrier as a propagation entry whose
        # 目标 is the carrier's note and whose 跨文档 is the old note.
        self.env.write_text(
            read_maybe(self.env)
            + "\n- 备份目录是 C:/backups（写入 2026-01-01｜来源：Agent提交区/old-20260101-01.md）\n",
            encoding="utf-8",
        )
        self.rules.write_text(
            read_maybe(self.rules)
            + "\n- 备份目录在 C:/backups（写入 2026-01-01｜来源：Agent提交区/old-20260101-02.md）\n",
            encoding="utf-8",
        )
        from unified_memory.app.maintain import backfill as backfill_mod

        backfill_mod.run_backfill(self.vault)
        _submit(self.vault, "tester-20260101-03.md", "备份目录改用 D:/backups")
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["supersessions"], 1)
        promoter.write_pending_list(self.vault, result)
        promoter.apply_pending(self.vault, verbose=False)

        entries = read_conflicts(self.vault)
        self.assertEqual(len(entries), 1, entries)
        entry = entries[0]
        self.assertEqual(entry["来源"], "supersede-scan")
        self.assertEqual(entry["新"], "备份目录在 C:/backups")
        self.assertEqual(entry["旧"], "备份目录是 C:/backups")
        self.assertEqual(entry["目标"], "工程执行规则.md")
        self.assertEqual(entry["跨文档"], "常用路径与环境.md")

        decided = decide_mod.decide(self.vault, entry, "用新")
        self.assertTrue(decided["ok"], decided)
        self.assertTrue(decided["applied"])
        rules_text = read_maybe(self.rules)
        self.assertNotIn("备份目录在 C:/backups", self._active(self.rules))
        self.assertIn("备份目录在 C:/backups", self._history(self.rules))
        # The replacement value stays once, in env; no cross-doc duplicate.
        env_text = read_maybe(self.env)
        self.assertEqual(env_text.count("备份目录改用 D:/backups"), 1)
        self.assertNotIn("备份目录改用 D:/backups", rules_text)
        self.assertEqual(read_conflicts(self.vault), [])

        conn = get_conn(self.vault)
        try:
            carrier = conn.execute(
                "SELECT id, status, valid_to FROM claims WHERE text = ?",
                ("备份目录在 C:/backups",),
            ).fetchone()
            replacement = conn.execute(
                "SELECT id, status FROM claims WHERE text = ?",
                ("备份目录改用 D:/backups",),
            ).fetchone()
            self.assertIsNotNone(carrier)
            self.assertEqual(carrier["status"], "superseded")
            self.assertIsNotNone(carrier["valid_to"])
            self.assertIsNotNone(replacement)
            self.assertEqual(replacement["status"], "active")
            link = conn.execute(
                "SELECT kind FROM links WHERE src = ? AND dst = ?",
                (carrier["id"], replacement["id"]),
            ).fetchone()
            self.assertIsNotNone(link)
        finally:
            conn.close()
