import hashlib
import io
import sys
import json
import os
import shutil
import tempfile
import unittest

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
from unittest.mock import patch
from contextlib import redirect_stdout

import setup as _setup_ns

_setup_ns.__path__ = [str(Path(__file__).resolve().parents[1])]
from setup.deploy import (
    END_MARKER,
    MANAGED_STATE_FILE,
    START_MARKER,
    apply_file,
    build_section,
    detect_targets,
    replace_section,
    resolved_prefix,
)

# Captured at import, before any test redirects HOME/USERPROFILE: the real
# user's agent instruction file, whose fingerprint every guard test re-checks
# so the 647a9c0 incident (a test rewriting the real ~/.dsh/AGENTS.md) cannot
# repeat silently.
_REAL_HOME = Path(os.environ.get("USERPROFILE") or Path.home())


def _real_agents_digest():
    real = _REAL_HOME / ".dsh" / "AGENTS.md"
    if not real.exists():
        return None
    return hashlib.sha256(real.read_bytes()).hexdigest()


class DeployTests(unittest.TestCase):
    def setUp(self):
        # apply_file now reads/writes ~/.unified-memory/managed-section.json:
        # every test in this class runs with HOME/USERPROFILE in a temp dir so
        # the record never lands in the real home (647a9c0 rule).
        temp = tempfile.mkdtemp(prefix="um-deploy-home-")
        patcher = patch.dict(os.environ, {"HOME": temp, "USERPROFILE": temp})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, temp, ignore_errors=True)

    def test_marker_replacement_is_idempotent_and_preserves_unrelated_text(self):
        original = "before\n" + START_MARKER + "\nold\n" + END_MARKER + "\nafter\n"
        section = build_section("codex", "<vault>", "codex")
        once = replace_section(original, section)
        twice = replace_section(once, section)
        self.assertEqual(once, twice)
        self.assertEqual(once.count(START_MARKER), 1)
        self.assertTrue(once.startswith("before\n"))
        self.assertTrue(once.endswith("after\n"))

    def test_legacy_section_replacement_keeps_neighbouring_headings(self):
        original = "## 0. 全局\n\n保留我\n\n## 1. 统一记忆\n\n旧内容\n\n## 2. 其他\n\n也保留\n"
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertIn("## 0. 全局", once)
        self.assertIn("保留我", once)
        self.assertIn("## 2. 其他", once)
        self.assertIn("也保留", once)
        self.assertNotIn("旧内容", once)
        self.assertEqual(once.count(START_MARKER), 1)
        self.assertEqual(once.count(END_MARKER), 1)

    def test_legacy_migration_is_idempotent(self):
        # The first deploy migrates a pre-marker section, the second one finds
        # markers. Both must produce the same bytes, or every run rewrites the
        # file and takes another backup.
        original = "## 0. 全局\n\n保留我\n\n## 1. 统一记忆\n\n旧内容\n\n## 2. 其他\n\n也保留\n"
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        twice = replace_section(once, section)
        self.assertEqual(once, twice)
        self.assertTrue(once.startswith("## 0. 全局\n\n保留我\n"))

    def test_legacy_match_ignores_a_heading_that_only_mentions_the_token(self):
        # "## 关于 50-Agent-Context 的结构" is the user's own heading. Matching
        # the token anywhere inside a heading deletes a section the plugin never
        # owned.
        original = "## 关于 50-Agent-Context 的结构\n\n用户自己的说明\n\n## 2. 其他\n\n保留\n"
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertIn("用户自己的说明", once)
        self.assertIn("## 关于 50-Agent-Context 的结构", once)
        self.assertEqual(once.count(START_MARKER), 1)

    def test_legacy_match_skips_a_heading_inside_a_code_fence(self):
        # AGENTS.md files legitimately show example headings inside fences. A
        # scan that ignores fences starts deleting at the quoted line and stops
        # at the next real heading, which eats the closing fence and the user's
        # text after it — the same deletion C1 was about.
        original = (
            "## 0. 全局\n\n示例：\n\n```md\n## 统一记忆库\n\n示例文本\n```\n\n"
            "## 1. 用户正文\n\n必须保留\n"
        )
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertIn("示例文本", once)
        self.assertIn("## 1. 用户正文", once)
        self.assertIn("必须保留", once)
        self.assertEqual(once.count("```"), 2)
        self.assertEqual(once.count(START_MARKER), 1)

    def test_fence_mask_ignores_a_quoted_backtick_fence_inside_a_tilde_block(self):
        # Quoting Markdown by nesting ``` inside ~~~ is a normal habit. A
        # character-blind toggle treats the inner ``` as the closer, unmasks the
        # quoted heading that follows, and deletes everything after it.
        original = (
            "## 0. 全局\n\n示例：\n\n~~~md\n```js\n## 统一记忆库\n```\n示例文本\n~~~\n\n"
            "## 1. 用户正文\n\n必须保留\n"
        )
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertIn("示例文本", once)
        self.assertIn("## 1. 用户正文", once)
        self.assertIn("必须保留", once)
        self.assertEqual(once.count("~~~"), 2)
        self.assertEqual(once.count(START_MARKER), 1)

    def test_unclosed_fence_does_not_delete_the_rest_of_the_file(self):
        # A fence that is never closed is malformed input, not a promise that
        # everything to the end of the file is quoted: trusting it makes the
        # section run to EOF and delete every heading and paragraph after it.
        original = (
            "## 0. 全局\n\n## 统一记忆库\n\n旧内容\n\n```md\n未闭合\n\n"
            "## 1. 用户正文\n\n必须保留\n"
        )
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertIn("## 1. 用户正文", once)
        self.assertIn("必须保留", once)
        self.assertNotIn("旧内容", once)
        self.assertEqual(once.count(START_MARKER), 1)

    def test_refuses_to_append_inside_an_unclosed_fence(self):
        # If a fence opens before the old section and is never closed, appending
        # the managed section puts it inside a code block: the agent renders it
        # as sample text, the old section stays, and selfcheck still says ok.
        # Writing something that reads as code is worse than saying "fix your
        # file first", and the message names the line.
        original = "```\n引用\n\n## 统一记忆库\n- 旧\n## 9. 用户正文\n保留\n"
        section = build_section("dsh", "<vault>", "dsh")
        with self.assertRaises(ValueError) as raised:
            replace_section(original, section)
        self.assertIn("unclosed code fence", str(raised.exception))
        self.assertIn("line 1", str(raised.exception))

    def test_a_tab_indented_fence_is_an_indented_code_block(self):
        # CommonMark reads a tab indent as four columns, so "\t```" opens an
        # indented code block, not a fence. Pretending otherwise (round 5 did)
        # hides every heading below it, the stale section is never migrated and
        # the file ends up with two sections that claim the same job.
        original = (
            "## 0. 全局\n\n\t```md\n示例\n\n## 统一记忆库\n\n旧内容\n\n"
            "## 9. 用户正文\n\n必须保留\n"
        )
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertNotIn("旧内容", once)
        self.assertIn("## 9. 用户正文", once)
        self.assertIn("必须保留", once)
        self.assertEqual(once.count(START_MARKER), 1)

    def test_a_tab_indented_line_does_not_close_a_fence(self):
        # The mirror image: because "\t```" is not a fence, it cannot close one
        # either. Reading it as a closer pairs it with the real fence's opener,
        # leaves the last ``` looking like a fence nobody closed, and refuses a
        # deploy the renderer is perfectly happy with.
        original = "```\n示例\n\t```\n```\n"
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertIn("示例", once)
        self.assertEqual(once.count(START_MARKER), 1)

    def test_a_backtick_info_string_is_not_a_fence(self):
        # CommonMark: the info string of a backtick fence may not contain a
        # backtick, so this line is an ordinary paragraph. Reading it as an
        # unclosed fence refuses a deploy that has nothing wrong with it.
        original = "```md `x`\n正文\n"
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertIn("正文", once)
        self.assertEqual(once.count(START_MARKER), 1)

    def test_a_fence_opened_by_a_later_line_still_refuses(self):
        # A tab-indented line is an indented code block, so the bare ``` after
        # it opens a real fence that nothing closes. Appending there puts the
        # section inside a code block, so the deploy must refuse.
        original = "\t```md\n示例\n```\n正文\n"
        section = build_section("dsh", "<vault>", "dsh")
        with self.assertRaises(ValueError) as raised:
            replace_section(original, section)
        self.assertIn("unclosed code fence", str(raised.exception))

    def test_a_fence_line_with_trailing_text_does_not_close(self):
        # CommonMark lets a closing fence be followed only by spaces or tabs.
        # Reading "``` 说明" as a closer ends the block early, so the quoted text
        # after it is scanned as real content — that is how a quoted heading gets
        # deleted. Here the fence really is still open at EOF, so refuse.
        original = "```\n代码\n``` 说明\n## 统一记忆库\n旧\n## 9. 其他\n保留\n"
        section = build_section("dsh", "<vault>", "dsh")
        with self.assertRaises(ValueError) as raised:
            replace_section(original, section)
        self.assertIn("unclosed code fence", str(raised.exception))

    def test_a_fence_line_inside_an_html_block_is_text(self):
        # CommonMark: inside an HTML block a ``` line is literal text, not a
        # fence. Reading it as a fence refuses a file that renders fine.
        original = "<div>\n```\n</div>\n\n正文\n"
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertIn("正文", once)
        self.assertEqual(once.count(START_MARKER), 1)

    def test_a_legacy_heading_inside_pre_is_not_replaced(self):
        # <pre> content is not Markdown. Replacing a heading inside it deletes
        # the closing tag and turns the whole managed section into preformatted
        # text, while selfcheck still reports ok.
        original = "<pre>\n## 统一记忆库（旧）\n</pre>\n## 9. 用户正文\n\n必须保留\n"
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertIn("</pre>", once)
        self.assertIn("必须保留", once)
        self.assertEqual(once.count(START_MARKER), 1)

    def test_a_form_feed_does_not_start_a_new_line(self):
        # Python's splitlines() also breaks on \x0c and U+2028/U+2029; the
        # renderer does not. A heading that only looks like a line start there is
        # mid-line text, so treating it as one deletes the prose after it.
        original = "段落一\x0c## 统一记忆库（示例）\n用户正文\n## 9. 其他\n\n保留\n"
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertIn("用户正文", once)
        self.assertIn("保留", once)
        self.assertEqual(once.count(START_MARKER), 1)

    def test_a_fence_line_with_an_info_string_does_not_close_inside_a_fence(self):
        # "```python" inside an open fence is content, not a closer, so the
        # quoted heading below it is still quoted text — keep it, and put the
        # managed section after the fence closes.
        original = "```md\n```python\n## 统一记忆库（示例）\n正文\n```\n"
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertIn("## 统一记忆库（示例）", once)
        self.assertIn("正文", once)
        self.assertTrue(once.rstrip().endswith(END_MARKER))
        self.assertGreater(once.index(START_MARKER), once.index("正文"))

    def test_an_unclosed_fence_with_a_later_info_line_still_refuses(self):
        # Same reading, but nothing ever closes the fence: appending here would
        # bury the section in a code block.
        original = "```md\n```python\n"
        section = build_section("dsh", "<vault>", "dsh")
        with self.assertRaises(ValueError) as raised:
            replace_section(original, section)
        self.assertIn("unclosed code fence", str(raised.exception))

    def test_a_second_run_settles_the_append_seam(self):
        # Appending copies the file's own ending (see
        # test_mixed_line_endings_survive_a_managed_write), so a file ending in
        # a blank line keeps that blank line on the first run. The next run
        # normalises the seam once and stops there. Converging is the contract;
        # "the first run already equals the second" would mean rewriting the
        # user's last line on the first pass.
        original = "## 0. 全局\n\n"
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        twice = replace_section(once, section)
        self.assertEqual(twice, once.replace("## 0. 全局\n\n", "## 0. 全局\n", 1))
        self.assertEqual(replace_section(twice, section), twice)

    def test_a_tab_indented_fence_does_not_block_a_deploy(self):
        # A tab-indented ``` is an indented code block per CommonMark, so nobody
        # is quoting anything and there is nothing to refuse: the deploy must
        # still happen. (The wider mask only exists to protect quoted headings;
        # refusing is reserved for fences CommonMark agrees are fences.)
        original = "## 0. 全局\n\n\t```\n正文\n"
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertIn("## 0. 全局", once)
        self.assertIn("正文", once)
        self.assertEqual(once.count(START_MARKER), 1)

    def test_a_four_space_indented_fence_is_not_a_fence(self):
        # CommonMark: four spaces make an indented code block, not a fence. Read
        # as a fence, it hides every heading below it, so the legacy section is
        # never migrated and the deploy leaves two sections in one file.
        original = (
            "## 0. 全局\n\n    ```\n    code\n\n## 统一记忆库\n\n旧内容\n\n"
            "## 9. 其他\n\n也保留\n"
        )
        section = build_section("dsh", "<vault>", "dsh")
        once = replace_section(original, section)
        self.assertNotIn("旧内容", once)
        self.assertIn("## 9. 其他", once)
        self.assertIn("也保留", once)
        self.assertEqual(once.count(START_MARKER), 1)

    def test_legacy_numbering_accepts_arabic_digits(self):
        # "## 第3节 统一记忆库" and "## (1) 统一记忆库" are the same legacy heading
        # written by hand; leaving them unmigrated puts two sections in the file.
        for heading in ("## 第3节 统一记忆库", "## (1) 统一记忆库"):
            with self.subTest(heading=heading):
                original = f"## 0. 全局\n\n保留\n\n{heading}\n\n旧内容\n\n## 9. 其他\n\n也保留\n"
                section = build_section("dsh", "<vault>", "dsh")
                once = replace_section(original, section)
                self.assertNotIn("旧内容", once)
                self.assertIn("## 9. 其他", once)
                self.assertEqual(once.count(START_MARKER), 1)

    def test_apply_file_preserves_crlf_line_endings(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "AGENTS.md"
            path.write_bytes("## 自用\r\n\r\n内容\r\n".encode("utf-8"))
            section = build_section("dsh", "<vault>", "dsh")
            apply_file(path, section)
            data = path.read_bytes().decode("utf-8")
            self.assertNotIn("\n", data.replace("\r\n", ""))
            self.assertIn("内容", data)

    def test_mixed_line_endings_survive_a_managed_write(self):
        # Files edited on two machines are often mixed. Normalizing the whole
        # file to one style rewrites every line, so a one-section deploy shows
        # up as a total diff in the user's repo.
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "AGENTS.md"
            original = "## 自用\r\n\r\nA\n## 2. 其他\r\n\r\nB\n"
            path.write_bytes(original.encode("utf-8"))
            apply_file(path, build_section("dsh", "<vault>", "dsh"))
            data = path.read_bytes().decode("utf-8")
            self.assertTrue(data.startswith(original), "the user's lines are byte-identical")
            self.assertEqual(data.count("\n") - data.count("\r\n"), 2, "no bare LF line was converted")
            self.assertIn(START_MARKER, data)

    def test_apply_file_dry_run_does_not_write(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "AGENTS.md"
            path.write_text("existing\n", encoding="utf-8")
            section = build_section("dsh", "<vault>", "dsh")
            result = apply_file(path, section, dry_run=True)
            self.assertTrue(result["changed"])
            self.assertFalse(result["written"])
            self.assertEqual(path.read_text(encoding="utf-8"), "existing\n")

    def test_apply_file_creates_backup_and_second_apply_is_noop(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "CLAUDE.md"
            path.write_text("用户内容\n", encoding="utf-8")
            section = build_section("claude", "<vault>", "claude")
            first = apply_file(path, section)
            self.assertTrue(first["written"])
            self.assertTrue(first["backup"])
            content = path.read_text(encoding="utf-8")
            second = apply_file(path, section)
            self.assertFalse(second["changed"])
            self.assertEqual(path.read_text(encoding="utf-8"), content)
            self.assertEqual(content.count(START_MARKER), 1)

    def test_detect_targets_only_returns_existing_known_files(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home / ".codex").mkdir()
            (home / ".codex" / "AGENTS.md").write_text("", encoding="utf-8")
            targets = detect_targets(home)
            self.assertEqual([item["agent"] for item in targets], ["codex"])
            # detect_targets canonicalises home (deploy writes to the resolved
            # path, and an unresolved one is ambiguous on case-insensitive or
            # symlinked filesystems), so the expectation has to resolve too:
            # macOS temp dirs live under /var → /private/var, and a Windows
            # runner's temp dir is an 8.3 short name (RUNNER~1). Comparing the
            # raw temp path passed locally and failed on both those runners.
            self.assertEqual(Path(targets[0]["path"]).resolve(), (home / ".codex" / "AGENTS.md").resolve())

    def test_resolved_prefix_uses_runtime_declaration_for_dsh(self):
        with patch.dict(os.environ, {"UNIFIED_MEMORY_AGENT": "dsh-desktop"}):
            self.assertEqual(resolved_prefix("dsh"), "dsh-desktop")

    def test_resolved_prefix_falls_back_to_agent_name_without_declaration(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(resolved_prefix("dsh"), "dsh")
            self.assertEqual(resolved_prefix("codex"), "codex")

    def test_resolved_prefix_explicit_override_wins(self):
        with patch.dict(os.environ, {"UNIFIED_MEMORY_AGENT": "dsh-web"}):
            self.assertEqual(resolved_prefix("dsh", "dsh-desktop"), "dsh-desktop")

    def test_dsh_section_carries_the_derived_prefix(self):
        with patch.dict(os.environ, {"UNIFIED_MEMORY_AGENT": "dsh-web"}):
            section = build_section("dsh", "<vault>", resolved_prefix("dsh"))
        self.assertIn("`dsh-web-`", section)
        self.assertIn("--agent dsh-web", section)

    def test_rejects_relative_target_that_is_not_a_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "missing" / "AGENTS.md"
            section = build_section("dsh", "<vault>", "dsh")
            with self.assertRaises(FileNotFoundError):
                apply_file(path, section, dry_run=False)


class ManagedSectionGuardTest(unittest.TestCase):
    """升级不得静默覆盖用户改过的托管段(OPT-08)。

    Home is redirected for every test; the real ~/.dsh/AGENTS.md fingerprint
    is re-checked in tearDown so a redirect hole would fail loudly instead of
    quietly editing the user's file.
    """

    def setUp(self):
        self._real_before = _real_agents_digest()
        temp = tempfile.mkdtemp(prefix="um-deploy-guard-")
        self.home = Path(temp)
        patcher = patch.dict(os.environ, {"HOME": temp, "USERPROFILE": temp})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, temp, ignore_errors=True)

    def tearDown(self):
        self.assertEqual(
            self._real_before,
            _real_agents_digest(),
            "the real ~/.dsh/AGENTS.md must never be touched by a test",
        )

    def test_first_deploy_records_the_section_it_wrote(self):
        (self.home / ".claude").mkdir()
        path = self.home / ".claude" / "CLAUDE.md"
        path.write_text("用户内容\n", encoding="utf-8")
        section = build_section("claude", "<vault>", "claude")

        result = apply_file(path, section)

        self.assertTrue(result["written"])
        record = json.loads((self.home / ".unified-memory" / MANAGED_STATE_FILE).read_text(encoding="utf-8"))
        self.assertEqual(len(record), 1)
        key = next(iter(record))
        self.assertTrue(key.startswith("claude:"), key)
        # Same-version second deploy: already up to date, no second backup.
        second = apply_file(path, section)
        self.assertFalse(second["changed"])
        self.assertFalse(second["written"])
        self.assertEqual(len(list(path.parent.glob("CLAUDE.md.bak-*"))), 1)

    def test_a_hand_edited_section_is_left_untouched(self):
        (self.home / ".claude").mkdir()
        path = self.home / ".claude" / "CLAUDE.md"
        path.write_text("用户内容\n", encoding="utf-8")
        apply_file(path, build_section("claude", "<vault>", "claude"))

        # The user edits one line INSIDE the markers.
        data = path.read_text(encoding="utf-8")
        self.assertIn(START_MARKER, data)
        edited = data.replace(START_MARKER + "\n", START_MARKER + "\n- 用户自定义行\n", 1)
        self.assertNotEqual(edited, data)
        path.write_text(edited, encoding="utf-8")
        before = path.read_bytes()

        result = apply_file(path, build_section("claude", "<new-vault>", "claude"))

        self.assertFalse(result["written"])
        self.assertFalse(result["changed"])
        self.assertEqual(result.get("reason"), "user-modified-managed-block")
        self.assertEqual(path.read_bytes(), before, "the file must be byte-identical after the skip")
        # No new backup either — nothing was written.
        self.assertEqual(len(list(path.parent.glob("CLAUDE.md.bak-*"))), 1)

    def test_a_missing_record_is_a_fresh_install_not_a_skip(self):
        (self.home / ".claude").mkdir()
        path = self.home / ".claude" / "CLAUDE.md"
        path.write_text("用户内容\n", encoding="utf-8")
        apply_file(path, build_section("claude", "<vault>", "claude"))

        # The user cleaned up the state file; the next upgrade with new
        # defaults must still land instead of being frozen forever.
        (self.home / ".unified-memory" / MANAGED_STATE_FILE).unlink()

        result = apply_file(path, build_section("claude", "<new-vault>", "claude"))

        self.assertTrue(result["written"])
        self.assertIn("<new-vault>", path.read_text(encoding="utf-8"))
        record = json.loads((self.home / ".unified-memory" / MANAGED_STATE_FILE).read_text(encoding="utf-8"))
        self.assertEqual(len(record), 1)
        # And the recreated record matches what is now on disk.
        again = apply_file(path, build_section("claude", "<new-vault>", "claude"))
        self.assertFalse(again["changed"])


class SetupInitNoConfigTest(unittest.TestCase):
    """M05: setup init --no-config creates a sandbox without touching defaults."""

    def setUp(self):
        import tempfile

        root = Path(tempfile.mkdtemp(prefix="um-setup-init-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.root = root
        self.vault = root / "vault"
        self.home = root / "home"
        self.home.mkdir()
        self.config = self.home / ".unified-memory.yaml"
        self.config.write_text("vault: C:\\unchanged\n", encoding="utf-8")
        self.saved = os.environ.get("UNIFIED_MEMORY_VAULT")
        os.environ["UNIFIED_MEMORY_VAULT"] = str(self.vault)
        self.addCleanup(self._restore)

    def _restore(self):
        if self.saved is None:
            os.environ.pop("UNIFIED_MEMORY_VAULT", None)
        else:
            os.environ["UNIFIED_MEMORY_VAULT"] = self.saved

    def test_setup_cli_no_config_and_no_hooks(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("uam_setup_test", REPO / "setup" / "setup.py")
        module = importlib.util.module_from_spec(spec)
        import setup.deploy as deploy_mod

        sys.modules.setdefault("deploy", deploy_mod)
        import setup.deploy as deploy_mod

        with patch.dict(sys.modules, {"deploy": deploy_mod}):
            spec.loader.exec_module(module)
        before = self.config.read_bytes()
        env = {
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "UNIFIED_MEMORY_VAULT": str(self.vault),
        }
        from unified_memory import memory as mem_mod
        from unified_memory.infra import config as infra_config

        with patch.dict(os.environ, env), patch.object(module.Path, "home", return_value=self.home):
            with patch.object(infra_config, "CONFIG_PATH", self.config), patch.object(
                mem_mod, "CONFIG_PATH", self.config
            ):
                with redirect_stdout(io.StringIO()):
                    with patch.object(sys, "argv", ["setup", "init", "--vault", str(self.vault),
                                                    "--no-config", "--no-hooks"]):
                        module.main()
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse((self.home / ".claude" / "settings.json").exists())
        self.assertTrue((self.vault / "50-Agent-Context" / "上下文索引.md").is_file())


class SetupSelfcheckTest(unittest.TestCase):
    """M06: selfcheck counts submissions, not every *.md in the inbox."""

    def setUp(self):
        import tempfile

        sys.path.insert(0, str(REPO / "core" / "tests"))
        from test_common import make_scratch_vault, destroy_scratch

        self.vault = make_scratch_vault()
        self.addCleanup(destroy_scratch, self.vault)
        self.dir = Path(tempfile.mkdtemp(prefix="um-selfcheck-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.config = self.dir / "config.yaml"
        self.config.write_text(f"vault: {self.vault}\n", encoding="utf-8")

    def _run(self):
        import setup as _setup_ns

        _setup_ns.__path__ = [str(REPO / "setup")]
        import setup as _setup_ns

        _setup_ns.__path__ = [str(REPO / "setup")]
        from setup import selfcheck as selfcheck_mod
        from unified_memory.infra import config as infra_config

        env = {
            "HOME": str(self.dir), "USERPROFILE": str(self.dir),
            "UNIFIED_MEMORY_VAULT": str(self.vault),
        }
        out = io.StringIO()
        with patch.dict(os.environ, env), patch.object(
            infra_config, "CONFIG_PATH", self.config
        ), redirect_stdout(out):
            code = selfcheck_mod.main()
        return code, out.getvalue()

    def test_empty_vault_reports_zero_pending(self):
        code, out = self._run()
        self.assertEqual(code, 0, out)
        self.assertIn("inbox pending files: 0", out)

    def test_hook_status_distinguishes_missing_legacy_and_valid(self):
        import contextlib
        import importlib.util

        spec = importlib.util.spec_from_file_location("uam_setup_mod", REPO / "setup" / "setup.py")
        module = importlib.util.module_from_spec(spec)
        import setup.deploy as deploy_mod

        sys.modules.setdefault("deploy", deploy_mod)
        with patch.dict(sys.modules, {"deploy": deploy_mod}), patch.object(
            module_path := Path, "home", return_value=self.dir
        ):
            spec.loader.exec_module(module)

        status = module.hook_status(REPO, claude_dir=self.dir / ".claude")
        self.assertEqual(status["state"], "not-installed")
        self.assertIn("setup.py hooks", status["fix"])

        settings = self.dir / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [{
            "type": "exec", "command": "python3",
            "args": [str(REPO / "integrations/hooks/memory_hook.py"), "session-start"],
        }]}]}}), encoding="utf-8")
        status = module.hook_status(REPO, claude_dir=self.dir / ".claude")
        self.assertEqual(status["state"], "legacy")
        self.assertIn("setup.py hooks", status["fix"])

        with contextlib.redirect_stdout(io.StringIO()):
            module.install_claude_hooks(REPO, claude_dir=self.dir / ".claude")
        status = module.hook_status(REPO, claude_dir=self.dir / ".claude")
        self.assertEqual(status["state"], "valid")
        self.assertEqual(status["recognized"], 3)

    def test_one_submission_reports_one_and_archived_readme_never_counts(self):
        inbox = self.vault / "50-Agent-Context" / "Agent提交区"
        (inbox / "dsh-20260101-120000-01.md").write_text(
            "- 环境路径是 C:/example/selfcheck\n", encoding="utf-8"
        )
        code, out = self._run()
        self.assertEqual(code, 0, out)
        self.assertIn("inbox pending files: 1", out)
        self.assertNotIn("inbox pending files: 2", out)


class SandboxInitDocsTest(unittest.TestCase):
    """P2-8: the documented sandbox init leaves defaults/hooks untouched."""

    def test_readmes_document_both_isolation_switches(self):
        setup_readme = (REPO / "setup" / "README.md").read_text(encoding="utf-8")
        core_readme = (REPO / "core" / "README.md").read_text(encoding="utf-8")
        self.assertIn("--no-config", setup_readme)
        self.assertIn("--no-hooks", setup_readme)
        self.assertIn("python setup/setup.py init --vault /tmp/my-sandbox-vault --no-config --no-hooks", setup_readme)
        self.assertIn("--no-config", core_readme)
        self.assertIn("UNIFIED_MEMORY_VAULT", core_readme)

    def test_documented_setup_init_sandbox_in_subprocess(self):
        import json
        import subprocess
        import tempfile

        root = Path(tempfile.mkdtemp(prefix="um-doc-sandbox-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        home = root / "home"
        home.mkdir()
        config = home / ".unified-memory.yaml"
        config.write_text("vault: C:\\default-vault\n", encoding="utf-8")
        before = config.read_bytes()
        vault = root / "sandbox vault"  # space on purpose
        env = os.environ.copy()
        for key in list(env):
            if key.startswith("UNIFIED_MEMORY_"):
                env.pop(key)
        env.update({
            "HOME": str(home), "USERPROFILE": str(home),
            "UNIFIED_MEMORY_INDEX_DB": str(root / "index" / "index.db"),
            "UNIFIED_MEMORY_JOURNAL_DIR": str(root / "journal"),
        })
        proc = subprocess.run(
            [sys.executable, str(REPO / "setup" / "setup.py"), "init",
             "--vault", str(vault), "--no-config", "--no-hooks"],
            cwd=str(REPO), env=env, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(config.read_bytes(), before)
        self.assertEqual(list(home.glob(".unified-memory.yaml.bak*")), [])
        self.assertFalse((home / ".claude" / "settings.json").exists())
        self.assertTrue((vault / "50-Agent-Context" / "上下文索引.md").is_file())

        env["UNIFIED_MEMORY_VAULT"] = str(vault)
        env["PYTHONPATH"] = str(REPO / "core")
        status = subprocess.run(
            [sys.executable, "-m", "unified_memory.memory", "status", "--json"],
            cwd=str(REPO), env=env, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        payload = json.loads(status.stdout)
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(Path(payload["data"]["vault"]).resolve(), vault.resolve())
        search = subprocess.run(
            [sys.executable, "-m", "unified_memory.memory", "search", "UNIFIED_MEMORY_VAULT", "--json"],
            cwd=str(REPO), env=env, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(search.returncode, 0, search.stdout + search.stderr)
        self.assertTrue(json.loads(search.stdout)["ok"])
