# -*- coding: utf-8 -*-
import threading
import unittest
from pathlib import Path, PureWindowsPath

from test_common import destroy_scratch, make_scratch_vault
from unified_memory import memory as mem_mod, promoter

from unified_memory.app.govern.queue import append_conflict, read_conflicts, remove_conflict
from unified_memory.domain.conflict import similarity
from unified_memory.infra.lock import file_lock
from unified_memory.infra.vault import canonical_dir, canonical_path, read_maybe, situation_dir

class GovernancePathTest(unittest.TestCase):
    def test_review_entry_uses_posix_relative_target(self):
        from unified_memory.app.govern.review import _entry

        vault = PureWindowsPath("C:/vault")
        target = vault / "notes" / "nested" / "ui.md"
        entry = _entry(vault, "fact", "ui", target, "source.md")
        self.assertEqual(entry["target"], "notes/nested/ui.md")
        self.assertNotIn("\\", entry["target"])
        outside = PureWindowsPath("C:/other/ui.md")
        self.assertEqual(_entry(vault, "fact", "ui", outside, "source.md")["target"], str(outside))

    def test_decide_rel_uses_posix_relative_path(self):
        from unified_memory.app.govern.decide import _rel

        vault = PureWindowsPath("C:/vault")
        note_rel = _rel(vault, vault / "notes" / "nested" / "ui.md")
        self.assertEqual(note_rel, "notes/nested/ui.md")
        self.assertNotIn("\\", note_rel)
        outside = PureWindowsPath("C:/other/ui.md")
        self.assertEqual(_rel(vault, outside), str(outside))


class PromoterTest(unittest.TestCase):
    def test_unknown_category_is_not_low_evidence_and_preview_writes_no_hold(self):
        from unified_memory.app.govern import queue
        source = self.write_inbox('uncertain.md', ['【待证】橙色山丘高约百米', '湖畔有一座古桥'])
        preview = promoter.review(self.vault, verbose=False, dry_run=True)
        self.assertEqual((preview['quarantined'], preview['conflicts']), (1, 0))
        self.assertEqual([entry['doc'] for entry in preview['pending']], ['other'])
        self.assertEqual(list(queue.pending_facts(self.vault)), [])
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        self.assertEqual(promoter.apply_pending(self.vault, verbose=False), 1)
        unknown = read_maybe(situation_dir(self.vault) / '未归类事实.md')
        self.assertIn('湖畔有一座古桥', unknown)
        self.assertNotIn('橙色山丘', unknown)
        self.assertTrue(source.is_file())
        self.assertFalse(read_conflicts(self.vault))

    def test_digest_and_review_share_a_stable_hold_across_duplicate_sources(self):
        from unified_memory.app.govern import queue
        from unified_memory.app.ingest import digest
        weak = '同步端口为 9943'
        digest._write_digest_facts(self.vault, ['【低置信】' + weak], operation='sample')
        first, = queue.pending_facts(self.vault)
        self.write_inbox('another.md', ['[待证]' + weak, '【待证】' + weak])
        for _ in range(2):
            result = promoter.auto_promote_outcome(self.vault)
            self.assertEqual((result['quarantined'], result['conflicts'], result['promoted']), (1, 0, []))
            self.assertFalse(result['held_conflict'])
        held, = queue.pending_facts(self.vault)
        self.assertEqual(held['key'], first['key'])
        self.assertEqual(len(held['sources']), 2)
        self.assertNotIn(weak, str(held))
        self.assertNotIn(weak, read_maybe(canonical_path(self.vault, 'env')))

    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def write_inbox(self, name, facts):
        path = canonical_dir(self.vault) / "Agent提交区" / name
        path.write_text("\n".join(f"- {f}" for f in facts) + "\n", encoding="utf-8")
        return path

    def seed_canonical(self, doc, fact):
        path = canonical_path(self.vault, doc)
        path.write_text(
            path.read_text(encoding="utf-8") + f"\n- {fact}（写入 2026-08-01｜来源：Agent提交区/x.md）\n",
            encoding="utf-8",
        )

    def test_bigram_similarity(self):
        self.assertEqual(similarity("hello world", "hello world"), 1.0)
        self.assertGreater(similarity("the server is on port 8080", "the server is on port 8081"), 0.5)
        self.assertLess(similarity("cats like fish", "build server on port 8080"), 0.5)

    def test_review_classifies_and_writes_pending_list(self):
        self.write_inbox("dsh-20260814-120000-01.md", ["prefers dark theme in the UI"])
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["pending"][0]["doc"], "ui")
        promoter.write_pending_list(self.vault, result)
        pending_file = situation_dir(self.vault) / "待晋升.md"
        self.assertIn("prefers dark theme", read_maybe(pending_file))

    def test_metadata_permission_error_aborts_auto_promotion_without_stamp(self):
        from unittest.mock import patch

        from unified_memory.infra.schedule import read_schedule_state

        canonical = canonical_path(self.vault, "env")
        old = "同步端口为 8443"
        new = "同步端口为 9443"
        canonical.write_text(
            read_maybe(canonical)
            + f"\n- {old}（写入 2026-01-01｜来源：Agent提交区/old.md）\n",
            encoding="utf-8",
        )
        source = self.write_inbox("tester-20260101-01.md", [new])
        promoter.review(self.vault, verbose=False)
        before = canonical.read_bytes()
        real_stat = Path.stat

        def deny_canonical(path, *args, **kwargs):
            if path == canonical:
                raise PermissionError("metadata denied")
            return real_stat(path, *args, **kwargs)

        with patch.object(Path, "stat", deny_canonical):
            with self.assertRaises(PermissionError):
                promoter.auto_promote_outcome(self.vault)

        self.assertEqual(canonical.read_bytes(), before)
        self.assertTrue(source.exists())
        self.assertNotIn("last_promote", read_schedule_state(self.vault))

    def test_pending_facts_keep_field_markers_and_fullwidth_separators(self):
        fact = "release label contains 来源:local｜目标:safe｜取代:old 溯源:test｜"
        self.write_inbox("dsh-20260814-120000-01.md", [fact])
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        self.assertEqual(promoter.parse_pending_list(self.vault)[0]["内容"], fact)

    def test_content_field_markers_use_v2_and_legacy_reader_refuses(self):
        from unittest.mock import patch

        from unified_memory.app.govern import snapshot as snapshot_mod

        fact = "prefix｜取代:old｜溯源:origin｜内容:tail"
        src = self.write_inbox("content-marker-20261227.md", [fact])
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        pending_text = read_maybe(situation_dir(self.vault) / "待晋升.md")

        self.assertIn("v2 分类:", pending_text)
        self.assertIn("<!-- review-meta-v2: ", pending_text)
        self.assertIn('"version":2', pending_text)
        self.assertEqual(promoter.parse_pending_list(self.vault)[0]["内容"], fact)

        with patch.object(snapshot_mod, "_parse_entries_with_errors", return_value=([], [])), \
                patch.object(snapshot_mod, "parse_meta", return_value=(False, None)):
            self.assertEqual(promoter.apply_pending(self.vault, verbose=False), 0)
        self.assertTrue(src.is_file())
        self.assertFalse((src.parent / "已处理" / src.name).exists())

        self.assertEqual(promoter.apply_pending(self.vault, verbose=False), 1)
        target_text = read_maybe(situation_dir(self.vault) / "未归类事实.md")
        self.assertIn(fact, target_text)
        self.assertFalse(src.exists())
        self.assertTrue((src.parent / "已处理" / src.name).is_file())

    def test_pending_supersession_preserves_literal_field_boundaries(self):
        old = "模板内容:默认使用英文配置｜内容:原文 &amp;｜溯源:旧版｜"
        new = "模板内容:改为使用中文配置｜内容:中文版｜"
        self.seed_canonical("env", old)
        self.write_inbox("agent-20260102-01.md", [new])
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        # A reader that skips escaped rows must not archive their source.
        self.assertIn("<!-- review-meta-v2: ", read_maybe(situation_dir(self.vault) / "待晋升.md"))
        entry, = promoter.parse_pending_list(self.vault)
        self.assertEqual(entry["取代"], old)
        self.assertEqual(entry["内容"], new)
        self.assertNotIn("溯源", entry)

        self.assertEqual(promoter.apply_pending(self.vault, verbose=False), 1)
        text = read_maybe(canonical_path(self.vault, "env"))
        active = promoter.active_fact_lines(text)
        self.assertIn(new, active)
        self.assertNotIn(old, active)
        self.assertIn(old, text.partition("## 已取代")[2])

    def test_review_detects_duplicate(self):
        self.seed_canonical("ui", "prefers dark theme in the UI")
        self.write_inbox("dsh-20260814-120000-01.md", ["prefers dark theme in the UI"])
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(result["pending"], [])

    def test_review_detects_conflict_and_queues_it(self):
        self.seed_canonical("ui", "prefers dark theme in the UI")
        self.write_inbox("dsh-20260814-120000-01.md", ["prefers light theme in the UI"])
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["conflicts"], 1)
        conflict_file = situation_dir(self.vault) / "事实冲突待裁决.md"
        self.assertIn("prefers light theme", read_maybe(conflict_file))

    def test_repeated_review_does_not_duplicate_the_same_conflict(self):
        self.seed_canonical("ui", "prefers dark theme in the UI")
        self.write_inbox("dsh-20260814-120000-01.md", ["prefers light theme in the UI"])
        promoter.review(self.vault, verbose=False)
        promoter.review(self.vault, verbose=False)
        self.assertEqual(len(read_conflicts(self.vault)), 1)

    def test_concurrent_conflict_appends_do_not_drop_entries(self):
        start = threading.Barrier(8)
        errors = []

        def append(index):
            try:
                start.wait()
                append_conflict(
                    self.vault,
                    f"new concurrent fact {index}",
                    f"old concurrent fact {index}",
                    f"source-{index}.md",
                    "env",
                )
            except Exception as exc:  # retain worker failures for the main assertion
                errors.append(exc)

        workers = [threading.Thread(target=append, args=(index,)) for index in range(8)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)

        self.assertEqual(errors, [])
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual({item["新"] for item in read_conflicts(self.vault)}, {f"new concurrent fact {index}" for index in range(8)})

    def test_apply_promotes_and_archives(self):
        src = self.write_inbox("dsh-20260814-120000-01.md", ["the build cache directory lives at <your-home>/.cache"])
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        n = promoter.apply_pending(self.vault, verbose=False)
        self.assertEqual(n, 1)
        env_doc = canonical_path(self.vault, "env")
        self.assertIn("build cache directory lives at <your-home>/.cache", read_maybe(env_doc))
        self.assertFalse(src.exists(), "inbox file must be archived")
        done = canonical_dir(self.vault) / "Agent提交区" / "已处理" / src.name
        self.assertTrue(done.is_file())

    def test_archive_preserves_existing_processed_file_with_the_same_name(self):
        src = self.write_inbox("dsh-20260814-120000-01.md", ["new source content"])
        done = canonical_dir(self.vault) / "Agent提交区" / "已处理"
        done.mkdir(parents=True, exist_ok=True)
        (done / src.name).write_text("old archived content\n", encoding="utf-8")
        promoter.archive_sources(self.vault, {src.name})
        archived = sorted(done.glob("dsh-20260814-120000-01*.md"))
        self.assertFalse(src.exists())
        self.assertEqual(len(archived), 2)
        self.assertEqual({p.read_text(encoding="utf-8") for p in archived}, {"old archived content\n", "- new source content\n"})

    def test_apply_archives_every_source_from_the_review_snapshot(self):
        self.seed_canonical("ui", "prefers dark theme in the UI")
        duplicate = self.write_inbox("dsh-20260814-120000-01.md", ["prefers dark theme in the UI"])
        pending = self.write_inbox("dsh-20260814-120000-02.md", ["the build cache directory lives at <your-home>/.cache"])
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        late = self.write_inbox("dsh-20260814-120000-03.md", ["arrived after review"])
        promoter.apply_pending(self.vault, verbose=False)
        done = canonical_dir(self.vault) / "Agent提交区" / "已处理"
        self.assertTrue((done / duplicate.name).is_file())
        self.assertTrue((done / pending.name).is_file())
        self.assertTrue(late.is_file(), "apply must not archive files that arrived after review")

    def test_promote_dedups_repeated_pending_entries(self):
        entries = [
            {"doc": "env", "fact": "the same fact token", "source": "x.md"},
            {"doc": "env", "fact": "the same fact token", "source": "x.md"},
        ]
        promoted = promoter.promote(self.vault, entries)
        self.assertEqual(len(promoted), 1)
        text = read_maybe(canonical_path(self.vault, "env"))
        self.assertEqual(text.count("the same fact token"), 1)

    def test_auto_promotes_in_one_step(self):
        # Use a fact that classifies to rules but is NOT a template placeholder,
        # so the assertion is real (the old test matched a template line).
        self.write_inbox("dsh-20260814-120000-01.md", ["every deploy must pass the audit gate before release"])
        n = promoter.auto_promote(self.vault, verbose=False)
        self.assertEqual(n, 1)
        rules_doc = canonical_path(self.vault, "rules")
        self.assertIn("every deploy must pass the audit gate before release", read_maybe(rules_doc))
        # It must be classified, not dumped into 未归类事实.md.
        self.assertNotIn(
            "every deploy must pass the audit gate before release",
            read_maybe(situation_dir(self.vault) / "未归类事实.md"),
        )
        # The source filename must be preserved in the write stamp.
        self.assertIn("来源：Agent提交区/dsh-20260814-120000-01.md", read_maybe(rules_doc))

    def test_file_lock_is_exclusive(self):
        
        with file_lock(self.vault):
            with self.assertRaises(TimeoutError):
                with file_lock(self.vault, timeout_s=0.3, poll_s=0.05):
                    pass

    def test_adjudicate_resolves_conflict(self):
        from unittest.mock import patch
        self.seed_canonical("ui", "prefers dark theme in the UI")
        self.write_inbox("dsh-20260814-120000-01.md", ["prefers light theme in the UI"])
        promoter.review(self.vault, verbose=False)
        with patch("builtins.input", return_value="用新"):
            promoter.adjudicate(self.vault)
        ui_doc = canonical_path(self.vault, "ui")
        self.assertIn("prefers light theme", read_maybe(ui_doc))
        adjudicated = situation_dir(self.vault) / "事实冲突已裁决.md"
        self.assertIn("用新", read_maybe(adjudicated))

    def test_adjudicate_use_new_replaces_the_conflicting_old_fact(self):
        from unittest.mock import patch
        self.seed_canonical("ui", "prefers dark theme in the UI")
        self.write_inbox("dsh-20260814-120000-01.md", ["prefers light theme in the UI"])
        promoter.review(self.vault, verbose=False)
        with patch("builtins.input", return_value="用新"):
            promoter.adjudicate(self.vault)
        text = read_maybe(canonical_path(self.vault, "ui"))
        # "Replaces" means it leaves the active region — not that the line is
        # erased. `promote` has always retired a superseded value into 已取代;
        # this path used to delete it, so the note claimed the old value had
        # never existed and the only trace was the adjudication log.
        active, _, history = text.partition("## 已取代")
        active_facts = [line for line in active.splitlines() if line.startswith("- ")]
        self.assertTrue(any("prefers light theme in the UI" in line for line in active_facts))
        self.assertFalse(any("prefers dark theme in the UI" in line for line in active_facts))
        self.assertIn("prefers dark theme in the UI", history)

    def test_adjudicate_keep_both_retains_the_conflicting_old_fact(self):
        from unittest.mock import patch
        self.seed_canonical("ui", "prefers dark theme in the UI")
        self.write_inbox("dsh-20260814-120000-01.md", ["prefers light theme in the UI"])
        promoter.review(self.vault, verbose=False)
        with patch("builtins.input", return_value="并存"):
            promoter.adjudicate(self.vault)
        facts = [line for line in read_maybe(canonical_path(self.vault, "ui")).splitlines() if line.startswith("- ")]
        self.assertTrue(any("prefers dark theme in the UI" in line for line in facts))
        self.assertTrue(any("prefers light theme in the UI" in line for line in facts))

    def test_remove_conflict_only_removes_the_exact_entry(self):
        append_conflict(self.vault, "the relay uses a local broker", "old broker fact", "a.md", "env")
        append_conflict(self.vault, "the relay uses a local broker with TLS", "other broker fact", "b.md", "env")
        first, second = read_conflicts(self.vault)
        remove_conflict(self.vault, first)
        self.assertEqual(read_conflicts(self.vault), [second])

    def test_conflict_facts_keep_fullwidth_separator_characters(self):
        fact = "feature｜fix is the release branch label"
        append_conflict(self.vault, fact, "old branch label", "a.md", "env")
        self.assertEqual(read_conflicts(self.vault)[0]["新"], fact)

    def test_review_detects_supersession_not_conflict(self):
        # A replacement cue ("instead of") with a similar fact is a supersession,
        # routed to the pending list — not to the conflict queue.
        self.seed_canonical("coord", "the relay broker listens on 19121")
        self.write_inbox("dsh-20260814-120000-01.md", ["the relay broker now listens on 19999 instead of 19121"])
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["conflicts"], 0)
        self.assertEqual(result["supersessions"], 1)
        self.assertEqual(result["pending"][0]["supersede"], "the relay broker listens on 19121")
        self.assertEqual(len(read_conflicts(self.vault)), 0)

    def test_apply_moves_superseded_fact_under_deprecated_section(self):
        self.seed_canonical("coord", "the relay broker listens on 19121")
        self.write_inbox("dsh-20260814-120000-01.md", ["the relay broker now listens on 19999 instead of 19121"])
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        promoter.apply_pending(self.vault, verbose=False)
        text = read_maybe(canonical_path(self.vault, "coord"))
        self.assertIn("the relay broker now listens on 19999", text)
        self.assertIn("## 已取代", text)
        self.assertIn("the relay broker listens on 19121", text)

    def test_chinese_fact_classifies_to_env(self):
        self.write_inbox("claude-20260814-120000-01.md", ["服务端口已改为 9090"])
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["pending"][0]["doc"], "env")

    def test_chinese_preference_classifies_to_prefs(self):
        self.write_inbox("claude-20260814-120000-01.md", ["用户偏好简体中文回复"])
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["pending"][0]["doc"], "prefs")

class HistorySectionTest(unittest.TestCase):
    """A note's 已取代 section is history, not truth.

    Every assertion here is a defect that shipped in 0.8.0. The common cause:
    three places treated "the note" as "the note's active region", and the
    boundary between the two was never named. A note that had grown a 已取代
    section once — i.e. any note that had ever been superseded — silently
    stopped accepting new facts.
    """

    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def write_inbox(self, name, facts):
        path = canonical_dir(self.vault) / "Agent提交区" / name
        path.write_text("\n".join(f"- {f}" for f in facts) + "\n", encoding="utf-8")
        return path

    def seed_with_history(self, doc, active, retired):
        path = canonical_path(self.vault, doc)
        path.write_text(
            path.read_text(encoding="utf-8")
            + f"\n- {active}（写入 2026-08-01｜来源：Agent提交区/x.md）\n"
            + "\n## 已取代\n\n"
            + f"- {retired}（写入 2026-07-01｜来源：Agent提交区/y.md）\n",
            encoding="utf-8",
        )
        return path

    def test_promote_puts_new_facts_above_the_history_heading(self):
        # The note already ends with 已取代 (a very ordinary state). Appending
        # to EOF put the new fact under that heading, where the index marks it
        # superseded — so it was written, stamped and locked, and unreachable.
        path = self.seed_with_history(
            "coord",
            "the relay broker listens on 19121",
            "the relay broker once used port 19000",
        )
        self.write_inbox("dsh-20260814-120000-01.md", ["the relay broker drains its queue every 30 seconds"])
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        promoter.apply_pending(self.vault, verbose=False)

        text = read_maybe(path)
        heading = text.index("## 已取代")
        self.assertLess(
            text.index("the relay broker drains its queue every 30 seconds"),
            heading,
            "new fact landed under 已取代 — it is now invisible to search",
        )
        self.assertGreater(text.index("the relay broker once used port 19000"), heading)

    def test_promote_leaves_exactly_one_history_section(self):
        path = self.seed_with_history("coord", "the relay broker listens on 19121", "the relay broker listens on 19000")
        # A supersession arriving at a note that already has the section must
        # merge into it, not create a second one at EOF.
        self.write_inbox(
            "dsh-20260814-120000-01.md",
            ["the relay broker now listens on 19999 instead of 19121"],
        )
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        promoter.apply_pending(self.vault, verbose=False)

        text = read_maybe(path)
        self.assertEqual(text.count("## 已取代"), 1)
        self.assertLess(text.index("the relay broker now listens on 19999"), text.index("## 已取代"))
        self.assertGreater(text.index("the relay broker listens on 19121"), text.index("## 已取代"))

    def test_review_does_not_treat_history_as_an_existing_fact(self):
        # The retired line is not in the comparison pool, so resubmitting it is
        # a new fact rather than a duplicate of itself. Reading the whole file
        # made every retired value answer "already known" and swallow the
        # submission — the revert could never be recorded.
        self.seed_with_history(
            "env",
            "the build server listens on 9090",
            "the deploy key rotates monthly on the first Monday",
        )
        self.write_inbox("dsh-20260814-120000-01.md", ["the deploy key rotates monthly on the first Monday"])
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["duplicates"], 0, "history was treated as a live fact")
        self.assertEqual(len(result["pending"]), 1)

    def test_adjudication_is_final(self):
        # `保留旧` and `跳过` leave both the inbox file and the canonical note
        # untouched, so without a record of the decision the next pass reaches
        # the same verdict forever. This is the loop the report called
        # "conflict 复现".
        self.seed_with_history("env", "the build server listens on 9090", "the build server listens on 8080")
        append_conflict(
            self.vault,
            "the build server listens on 8080",
            "the build server listens on 9090",
            "dsh-20260814-120000-01.md",
            "env",
        )
        self.assertEqual(len(read_conflicts(self.vault)), 1)

        answers = iter(["保留旧"])
        import builtins

        real_input = builtins.input
        builtins.input = lambda *_a, **_k: next(answers, "跳过")
        try:
            promoter.adjudicate(self.vault)
        finally:
            builtins.input = real_input

        self.assertEqual(len(read_conflicts(self.vault)), 0)
        self.write_inbox("dsh-20260814-120000-01.md", ["the build server listens on 8080"])
        again = promoter.review(self.vault, verbose=False)
        self.assertEqual(again["conflicts"], 0)
        self.assertEqual(len(read_conflicts(self.vault)), 0, "adjudicated conflict came back")
        self.assertEqual(again["adjudicated"], 1)

    def test_active_fact_lines_skips_history(self):
        path = self.seed_with_history("env", "active line", "retired line")
        facts = promoter.active_fact_lines(read_maybe(path))
        self.assertIn("active line", facts)
        self.assertNotIn("retired line", facts)

class SettledSourceArchiveTest(unittest.TestCase):
    """A ruled-on submission must leave the inbox — but only when it is spent.

    `decide` dequeued the conflict and wrote the note, yet left the submission
    in ``Agent提交区`` forever. `doctor` kept counting it as pending work, so the
    panel said the queue was clear while the counts said otherwise.
    """

    def setUp(self):
        self.vault = make_scratch_vault()

    def tearDown(self):
        destroy_scratch(self.vault)

    def inbox(self):
        return canonical_dir(self.vault) / "Agent提交区"

    def write_inbox(self, name, facts):
        path = self.inbox() / name
        path.write_text("\n".join(f"- {f}" for f in facts) + "\n", encoding="utf-8")
        return path

    def seed_canonical(self, doc, fact):
        path = canonical_path(self.vault, doc)
        path.write_text(
            path.read_text(encoding="utf-8") + f"\n- {fact}（写入 2026-08-01｜来源：Agent提交区/x.md）\n",
            encoding="utf-8",
        )

    def test_a_fully_ruled_submission_is_archived(self):
        self.seed_canonical("ui", "prefers dark theme in the UI")
        self.write_inbox("dsh-20260814-120000-01.md", ["prefers light theme in the UI"])
        promoter.review(self.vault, verbose=False)
        entry = read_conflicts(self.vault)[0]

        result = promoter.decide(self.vault, entry, "用新")
        self.assertTrue(result["ok"])
        self.assertEqual(read_conflicts(self.vault), [])
        # Gone from the inbox: nothing in it is undecided any more.
        self.assertFalse((self.inbox() / "dsh-20260814-120000-01.md").exists())
        self.assertTrue(
            (self.inbox() / "已处理" / "dsh-20260814-120000-01.md").exists(),
            "the submission must be archived, not deleted",
        )

    def test_a_half_ruled_submission_stays_in_the_inbox(self):
        # One ruling is not the whole file. Archiving it here would silently
        # drop the fact nobody has decided on yet, so it must stay put and be
        # picked up by the next `review --apply`.
        self.seed_canonical("ui", "prefers dark theme in the UI")
        self.write_inbox(
            "dsh-20260814-120000-02.md",
            ["prefers light theme in the UI", "the release branch is called stable"],
        )
        promoter.review(self.vault, verbose=False)
        entry = read_conflicts(self.vault)[0]

        promoter.decide(self.vault, entry, "用新")

        staying = self.inbox() / "dsh-20260814-120000-02.md"
        self.assertTrue(staying.exists(), "an undecided fact was archived away")
        self.assertIn("release branch is called stable", read_maybe(staying))

class PendingSnapshotSafetyTest(unittest.TestCase):
    """M02: apply_pending executes the review snapshot, not whatever is on disk now."""

    A = "tester-20260101-01.md"
    B = "tester-20260101-02.md"

    def setUp(self):
        self.vault = make_scratch_vault()
        self.inbox = canonical_dir(self.vault) / "Agent提交区"
        self.pending = situation_dir(self.vault) / "待晋升.md"

    def tearDown(self):
        destroy_scratch(self.vault)

    def write_inbox(self, name, facts):
        path = self.inbox / name
        path.write_text("\n".join(f"- {f}" for f in facts) + "\n", encoding="utf-8")
        return path

    def seed_canonical(self, doc, fact):
        path = canonical_path(self.vault, doc)
        path.write_text(
            path.read_text(encoding="utf-8")
            + f"\n- {fact}（写入 2026-08-01｜来源：Agent提交区/x.md）\n",
            encoding="utf-8",
        )

    def snapshot(self):
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        return result

    def test_apply_pending_accepts_reordered_entry_fields(self):
        src = self.write_inbox(self.A, ["环境路径是 C:/example/reordered"])
        self.snapshot()
        text = read_maybe(self.pending)
        normal = f"｜目标:50-Agent-Context/常用路径与环境.md｜来源:{self.A}"
        reordered = f"｜来源:{self.A}｜目标:50-Agent-Context/常用路径与环境.md"
        self.assertIn(normal, text)
        self.pending.write_text(text.replace(normal, reordered), encoding="utf-8")

        entry, = promoter.parse_pending_list(self.vault)
        self.assertEqual(entry["来源"], self.A)
        self.assertEqual(entry["目标"], "50-Agent-Context/常用路径与环境.md")

        n, _output = self.apply()

        self.assertEqual(n, 1)
        self.assertIn("环境路径是 C:/example/reordered", read_maybe(canonical_path(self.vault, "env")))
        self.assertFalse(src.exists())
        self.assertTrue((self.inbox / "已处理" / self.A).is_file())

    def test_apply_pending_rejects_entry_source_mismatch_without_archiving(self):
        from unified_memory.app.govern.snapshot import encode_meta, fingerprint_bytes

        src = self.write_inbox(self.A, ["source mismatch payload"])
        meta = encode_meta({self.A: fingerprint_bytes(src.read_bytes())}, set())
        self.pending.write_text(
            "# 待晋升清单\n\n"
            f'<!-- sources: ["{self.A}"] -->\n'
            f"{meta}\n\n"
            "- [ ] 1. 分类:env｜目标:50-Agent-Context/常用路径与环境.md"
            "｜来源:other-source.md｜内容:source mismatch payload\n",
            encoding="utf-8",
        )

        n, _output = self.apply()

        self.assertEqual(n, 0)
        self.assertNotIn("source mismatch payload", read_maybe(canonical_path(self.vault, "env")))
        self.assertTrue(src.is_file())
        self.assertFalse((self.inbox / "已处理" / self.A).exists())

    def test_apply_pending_rejects_mixed_row_and_metadata_versions(self):
        from unified_memory.app.govern.snapshot import encode_meta, fingerprint_bytes

        src = self.write_inbox(self.A, ["mixed version payload"])
        meta = encode_meta({self.A: fingerprint_bytes(src.read_bytes())}, set())
        self.pending.write_text(
            "# 待晋升清单\n\n"
            f'<!-- sources: ["{self.A}"] -->\n'
            f"{meta}\n\n"
            "- [ ] 1. v2 分类:env｜目标:50-Agent-Context/常用路径与环境.md"
            f"｜来源:{self.A}｜内容:mixed version payload\n",
            encoding="utf-8",
        )

        n, _output = self.apply()

        self.assertEqual(n, 0)
        self.assertNotIn("mixed version payload", read_maybe(canonical_path(self.vault, "env")))
        self.assertTrue(src.is_file())
        self.assertFalse((self.inbox / "已处理" / self.A).exists())

    def test_apply_pending_rejects_ambiguous_v1_supersession(self):
        from unified_memory.app.govern.snapshot import encode_meta, fingerprint_bytes

        old = "old｜内容:literal"
        self.seed_canonical("env", old)
        src = self.write_inbox(self.A, ["new source payload"])
        meta = encode_meta({self.A: fingerprint_bytes(src.read_bytes())}, set())
        self.pending.write_text(
            "# 待晋升清单\n\n"
            f'<!-- sources: ["{self.A}"] -->\n'
            f"{meta}\n\n"
            f"- [ ] 1. 分类:env｜目标:50-Agent-Context/常用路径与环境.md｜来源:{self.A}"
            "｜取代:old｜内容:literal｜内容:new\n",
            encoding="utf-8",
        )

        n, _output = self.apply()

        self.assertEqual(n, 0)
        env_text = read_maybe(canonical_path(self.vault, "env"))
        self.assertIn(old, promoter.active_fact_lines(env_text))
        self.assertNotIn("literal｜内容:new", promoter.active_fact_lines(env_text))
        self.assertNotIn(old, env_text.partition("## 已取代")[2])
        self.assertTrue(src.is_file())
        self.assertFalse((self.inbox / "已处理" / self.A).exists())

    def test_apply_pending_rejects_unparseable_row_without_archiving(self):
        from unified_memory.app.govern.snapshot import encode_meta, fingerprint_bytes

        src = self.write_inbox(self.A, ["unparseable source payload"])
        meta = encode_meta({self.A: fingerprint_bytes(src.read_bytes())}, set())
        self.pending.write_text(
            "# 待晋升清单\n\n"
            f'<!-- sources: ["{self.A}"] -->\n'
            f"{meta}\n\n"
            "- [ ] 1. not a parseable pending row\n",
            encoding="utf-8",
        )

        n, _output = self.apply()

        self.assertEqual(n, 0)
        self.assertTrue(src.is_file())
        self.assertFalse((self.inbox / "已处理" / self.A).exists())

    def apply(self):
        import io
        from contextlib import redirect_stdout

        out = io.StringIO()
        with redirect_stdout(out):
            n = promoter.apply_pending(self.vault, verbose=True)
        return n, out.getvalue()

    def schedule(self):
        from unified_memory.infra.schedule import read_schedule_state

        return read_schedule_state(self.vault)

    def test_review_records_fingerprints_and_conflicted_sources(self):
        import hashlib

        self.seed_canonical("env", "同步端口为 8443")
        src = self.write_inbox(self.A, ["同步端口为 9443", "构建产物必须经过 typecheck 才能合并"])
        result = promoter.review(self.vault, verbose=False)
        expected = hashlib.sha256(src.read_bytes()).hexdigest()
        self.assertEqual(result["source_fingerprints"][self.A], expected)
        self.assertIn(self.A, result["conflicted_sources"])
        promoter.write_pending_list(self.vault, result)

        text = read_maybe(self.pending)
        self.assertIn("<!-- sources: ", text)
        self.assertIn("<!-- review-meta: ", text)
        self.assertIn(f"来源:{self.A}", text)
        entries = promoter.parse_pending_list(self.vault)
        self.assertEqual([e["内容"] for e in entries], ["构建产物必须经过 typecheck 才能合并"])
        self.assertEqual(promoter.pending_sources(self.vault, entries), {self.A})

    def test_apply_pending_holds_a_conflicted_source_in_the_inbox(self):
        self.seed_canonical("env", "同步端口为 8443")
        src = self.write_inbox(self.A, ["同步端口为 9443"])
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["conflicts"], 1)
        promoter.write_pending_list(self.vault, result)

        n, output = self.apply()

        self.assertEqual(n, 0)
        self.assertTrue(src.is_file(), "conflicted source must stay in the inbox")
        self.assertFalse((self.inbox / "已处理" / self.A).exists())
        self.assertEqual(len(read_conflicts(self.vault)), 1)
        self.assertNotIn("9443", read_maybe(canonical_path(self.vault, "env")))
        self.assertIn(self.A, output)
        self.assertIn("last_promote", self.schedule())

    def test_apply_pending_promotes_safe_facts_but_holds_the_mixed_source(self):
        self.seed_canonical("env", "同步端口为 8443")
        src = self.write_inbox(self.A, ["同步端口为 9443", "构建产物必须经过 typecheck 才能合并"])
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)

        n, output = self.apply()

        self.assertEqual(n, 1)
        rules = read_maybe(canonical_path(self.vault, "rules"))
        self.assertIn("构建产物必须经过 typecheck 才能合并", rules)
        self.assertTrue(src.is_file(), "a source with an unresolved conflict stays in the inbox")
        self.assertFalse((self.inbox / "已处理" / self.A).exists())
        self.assertEqual(len(read_conflicts(self.vault)), 1)
        self.assertIn(self.A, output)

        # A retry does not duplicate the promoted fact and still holds the source.
        again, _ = self.apply()
        self.assertEqual(again, 0)
        self.assertEqual(read_maybe(canonical_path(self.vault, "rules")).count("typecheck"), 1)
        self.assertTrue(src.is_file())

    def test_source_edited_after_review_before_snapshot_is_not_promoted(self):
        import hashlib

        src = self.write_inbox(self.A, ["环境路径是 C:/example/old-path"])
        result = promoter.review(self.vault, verbose=False)
        old_digest = result["source_fingerprints"][self.A]
        new_text = "- 环境路径是 C:/example/new-path\n"
        src.write_text(new_text, encoding="utf-8")
        new_digest = hashlib.sha256(src.read_bytes()).hexdigest()
        self.assertNotEqual(old_digest, new_digest)

        promoter.write_pending_list(self.vault, result)

        self.assertIn(old_digest, read_maybe(self.pending))
        self.assertNotIn(new_digest, read_maybe(self.pending))
        n, output = self.apply()
        self.assertEqual(n, 0)
        env_text = read_maybe(canonical_path(self.vault, "env"))
        self.assertNotIn("old-path", env_text)
        self.assertNotIn("new-path", env_text)
        self.assertTrue(src.is_file())
        self.assertIn("new-path", read_maybe(src))
        self.assertFalse((self.inbox / "已处理" / self.A).exists())
        self.assertNotIn("last_promote", self.schedule())
        self.assertIn("re-review", output)

        # The new version is promoted after a fresh review, never from the old snapshot.
        fresh = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, fresh)
        n2, _ = self.apply()
        self.assertEqual(n2, 1)
        env_text = read_maybe(canonical_path(self.vault, "env"))
        self.assertIn("new-path", env_text)
        self.assertNotIn("old-path", env_text)
        self.assertFalse(src.exists())
        self.assertTrue((self.inbox / "已处理" / self.A).is_file())

    def test_apply_pending_reads_legacy_list_but_refuses_to_execute(self):
        self.seed_canonical("env", "同步端口为 8443")
        src = self.write_inbox(self.A, ["环境路径是 C:/example/old-path"])
        self.pending.write_text(
            "# 待晋升清单\n\n"
            '<!-- sources: ["' + self.A + '"] -->\n\n'
            f"- [ ] 1. 分类:env｜目标:50-Agent-Context/常用路径与环境.md｜来源:{self.A}｜内容:环境路径是 C:/example/old-path\n",
            encoding="utf-8",
        )
        entries = promoter.parse_pending_list(self.vault)
        self.assertEqual(len(entries), 1)
        self.assertEqual(promoter.pending_sources(self.vault, entries), {self.A})
        changeset = promoter.plan_promotion(self.vault, entries)
        self.assertEqual(len(changeset.changes), 1)

        n, output = self.apply()

        self.assertEqual(n, 0)
        self.assertNotIn("old-path", read_maybe(canonical_path(self.vault, "env")))
        self.assertTrue(src.is_file())
        self.assertNotIn("last_promote", self.schedule())
        self.assertIn("review", output)

    def test_apply_pending_refuses_corrupt_metadata(self):
        src = self.write_inbox(self.A, ["环境路径是 C:/example/old-path"])
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        text = read_maybe(self.pending)
        broken = text.replace("<!-- review-meta: ", "<!-- review-meta: {broken ", 1)
        self.pending.write_text(broken, encoding="utf-8")
        self.assertEqual(len(promoter.parse_pending_list(self.vault)), 1)

        n, output = self.apply()

        self.assertEqual(n, 0)
        self.assertNotIn("old-path", read_maybe(canonical_path(self.vault, "env")))
        self.assertTrue(src.is_file())
        self.assertNotIn("last_promote", self.schedule())
        self.assertIn("review", output)

    def test_two_sources_only_one_changed(self):
        a = self.write_inbox(self.A, ["环境路径是 C:/example/a-path"])
        b = self.write_inbox(self.B, ["备份目录是 D:/backups"])
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        b.write_text("- 备份目录是 D:/backups-new\n", encoding="utf-8")

        n, output = self.apply()

        self.assertEqual(n, 1)
        env_text = read_maybe(canonical_path(self.vault, "env"))
        self.assertIn("a-path", env_text)
        self.assertNotIn("D:/backups", env_text)
        self.assertFalse(a.exists())
        self.assertTrue((self.inbox / "已处理" / self.A).is_file())
        self.assertTrue(b.is_file(), "the changed source must stay for re-review")
        self.assertFalse((self.inbox / "已处理" / self.B).exists())
        self.assertIn("last_promote", self.schedule())
        self.assertIn(self.B, output)

    def test_deleted_and_same_name_replaced_sources_are_stale(self):
        self.write_inbox(self.A, ["环境路径是 C:/example/a-path"])
        self.write_inbox(self.B, ["备份目录是 D:/backups"])
        result = promoter.review(self.vault, verbose=False)
        promoter.write_pending_list(self.vault, result)
        (self.inbox / self.A).unlink()
        (self.inbox / self.B).write_text("- 备份目录是 E:/replaced\n", encoding="utf-8")

        n, output = self.apply()

        self.assertEqual(n, 0)
        env_text = read_maybe(canonical_path(self.vault, "env"))
        self.assertNotIn("a-path", env_text)
        self.assertNotIn("D:/backups", env_text)
        self.assertNotIn("E:/replaced", env_text)
        self.assertFalse((self.inbox / self.A).exists())
        self.assertFalse((self.inbox / "已处理" / self.A).exists())
        self.assertTrue((self.inbox / self.B).is_file())
        self.assertIn("E:/replaced", read_maybe(self.inbox / self.B))
        self.assertFalse((self.inbox / "已处理" / self.B).exists())
        self.assertNotIn("last_promote", self.schedule())
        self.assertIn("re-review", output)

    def test_pure_duplicate_source_still_archives(self):
        self.seed_canonical("ui", "prefers dark theme in the UI")
        src = self.write_inbox(self.A, ["prefers dark theme in the UI"])
        result = promoter.review(self.vault, verbose=False)
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["duplicates"], 1)
        promoter.write_pending_list(self.vault, result)

        n, output = self.apply()

        self.assertEqual(n, 0)
        self.assertFalse(src.exists())
        self.assertTrue((self.inbox / "已处理" / self.A).is_file())
        self.assertEqual(read_maybe(canonical_path(self.vault, "ui")).count("prefers dark theme"), 1)
        self.assertIn("last_promote", self.schedule())
        self.assertIn("0 fact", output)

    def test_no_snapshot_all_stale_and_valid_zero_changes_have_distinct_messages(self):
        # no snapshot at all
        _, no_snapshot = self.apply()
        # valid snapshot with zero changes (pure duplicate)
        self.seed_canonical("ui", "prefers dark theme in the UI")
        self.write_inbox(self.A, ["prefers dark theme in the UI"])
        self.snapshot()
        _, zero_changes = self.apply()
        # all-stale snapshot
        self.write_inbox(self.B, ["环境路径是 C:/example/b-path"])
        self.snapshot()
        (self.inbox / self.B).write_text("- 环境路径是 C:/example/b2-path\n", encoding="utf-8")
        _, all_stale = self.apply()

        self.assertNotEqual(no_snapshot, all_stale)
        self.assertNotEqual(no_snapshot, zero_changes)
        self.assertNotEqual(zero_changes, all_stale)

    def _edit_before_promote_run(self, entry_point):
        """Edit the source between snapshot validation and canonical write."""
        from unittest.mock import patch
        from unified_memory.app.govern import promote as promote_mod

        src = self.write_inbox(self.A, ["环境路径是 C:/example/old-path"])
        if entry_point in ("apply", "accept"):
            self.snapshot()
        real_promote = promote_mod.promote

        def edit_then_promote(vault, entries, **kwargs):
            src.write_text("- 环境路径是 C:/example/new-path\n", encoding="utf-8")
            return real_promote(vault, entries, **kwargs)

        out = []
        with patch.object(promote_mod, "promote", side_effect=edit_then_promote):
            if entry_point == "apply":
                result = (lambda: self.apply())()
                output = result[1]
                result = result[0]
            elif entry_point == "accept":
                result = promoter.accept(self.vault, self.A)
                output = ""
            else:
                import io
                from contextlib import redirect_stdout

                buf = io.StringIO()
                with redirect_stdout(buf):
                    result = promoter.auto_promote(self.vault, verbose=True)
                output = buf.getvalue()
        env_text = read_maybe(canonical_path(self.vault, "env"))
        return src, result, output, env_text

    def test_source_edited_before_promote_apply_does_not_promote_old(self):
        src, n, output, env_text = self._edit_before_promote_run("apply")
        self.assertEqual(n, 0, output)
        self.assertNotIn("old-path", env_text)
        self.assertTrue(src.is_file())
        self.assertIn("new-path", read_maybe(src))
        self.assertFalse((self.inbox / "已处理" / self.A).exists())
        self.assertIn("re-review", output)
        self.assertNotIn("last_promote", self.schedule())

    def test_source_edited_before_promote_accept_refuses_and_keeps_new(self):
        src, result, _output, env_text = self._edit_before_promote_run("accept")
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["reason"], "changed")
        self.assertEqual(result["promoted"], 0)
        self.assertNotIn("old-path", env_text)
        self.assertTrue(src.is_file())
        self.assertIn("new-path", read_maybe(src))
        self.assertFalse((self.inbox / "已处理" / self.A).exists())

    def test_source_edited_before_promote_auto_does_not_promote_or_stamp(self):
        src, n, output, env_text = self._edit_before_promote_run("auto")
        self.assertEqual(n, 0, output)
        self.assertNotIn("old-path", env_text)
        self.assertTrue(src.is_file())
        self.assertIn("new-path", read_maybe(src))
        self.assertFalse((self.inbox / "已处理" / self.A).exists())
        self.assertIn("re-review", output)
        self.assertNotIn("last_promote", self.schedule())

    def test_source_edited_at_archive_boundary_is_not_archived_as_ours(self):
        from unittest.mock import patch
        from unified_memory.app.govern import promote as promote_mod

        src = self.write_inbox(self.A, ["环境路径是 C:/example/old-path"])
        self.snapshot()
        real_move = promote_mod.shutil.move

        def edit_at_move(*args, **kwargs):
            src.write_text("- 环境路径是 C:/example/new-path\n", encoding="utf-8")
            return real_move(*args, **kwargs)

        with patch.object(promote_mod.shutil, "move", side_effect=edit_at_move):
            n, output = self.apply()

        archived = self.inbox / "已处理" / self.A
        self.assertEqual(n, 1, output)
        self.assertIn("old-path", read_maybe(canonical_path(self.vault, "env")))
        self.assertTrue(src.is_file(), "the new version must stay in the inbox")
        self.assertIn("new-path", read_maybe(src))
        self.assertTrue(archived.is_file(), "the reviewed snapshot is archived as the previous revision")
        self.assertIn("old-path", read_maybe(archived))
        self.assertNotIn("new-path", read_maybe(archived))
        self.assertIn("re-review", output)

    def test_archive_io_failure_is_partial_and_retry_recovers(self):
        from unittest.mock import patch
        from unified_memory.app.govern import promote as promote_mod

        src = self.write_inbox(self.A, ["环境路径是 C:/example/old-path"])
        self.snapshot()
        real_move = promote_mod.shutil.move
        state = {"failed": False}

        def fail_once(*args, **kwargs):
            if not state["failed"]:
                state["failed"] = True
                raise OSError("disk full")
            return real_move(*args, **kwargs)

        with patch.object(promote_mod.shutil, "move", side_effect=fail_once):
            n, output = self.apply()

        archived = self.inbox / "已处理" / self.A
        self.assertEqual(n, 1, output)
        self.assertIn("old-path", read_maybe(canonical_path(self.vault, "env")))
        self.assertFalse(archived.exists(), "failed archive must not be reported as done")
        self.assertIn("archive", output.lower())
        self.assertTrue(src.exists(), "source is returned to the inbox for retry after archive failure")

        n2, output2 = self.apply()
        self.assertEqual(n2, 0, output2)
        self.assertTrue(archived.is_file())
        self.assertFalse(src.exists())
        env_text = read_maybe(canonical_path(self.vault, "env"))
        self.assertEqual(env_text.count("old-path"), 1)

    def test_repeated_apply_is_idempotent(self):
        src = self.write_inbox(self.A, ["环境路径是 C:/example/old-path"])
        self.snapshot()
        n1, _ = self.apply()
        n2, _ = self.apply()

        self.assertEqual(n1, 1)
        self.assertEqual(n2, 0)
        env_text = read_maybe(canonical_path(self.vault, "env"))
        self.assertEqual(env_text.count("old-path"), 1)
        self.assertFalse(src.exists())
        self.assertEqual(
            sorted(p.name for p in (self.inbox / "已处理").glob(self.A)), [self.A]
        )


if __name__ == "__main__":
    unittest.main()
