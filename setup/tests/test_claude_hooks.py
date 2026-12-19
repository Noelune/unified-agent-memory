# -*- coding: utf-8 -*-
"""Claude Code hook installer: identify OUR entries by handler, not by group.

The settings file is user-owned and shared with other plugins. Installation
must be idempotent across path moves, migrate legacy ``exec`` entries and
upgrade the interpreter path, and removal must leave every user handler in
the same group byte-identical.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "core"))
sys.path.insert(0, str(REPO / "setup"))

_setup_file = REPO / "setup" / "setup.py"
import importlib.util

_spec = importlib.util.spec_from_file_location("uam_setup_module", _setup_file)
setup_pkg = importlib.util.module_from_spec(_spec)
sys.path.insert(0, str(REPO / "setup"))
import deploy as deploy_mod

with patch.dict(sys.modules, {"deploy": deploy_mod}):
    _spec.loader.exec_module(setup_pkg)
# test_deploy imports `setup.deploy`, so make the directory a package alias.
import setup as setup_ns

setup_ns.__path__ = [str(REPO / "setup")]
sys.modules.setdefault("setup.deploy", deploy_mod)
install_claude_hooks = setup_pkg.install_claude_hooks

from unified_memory.infra.vault import atomic_write

EVENTS = ("SessionStart", "UserPromptSubmit", "SessionEnd")


def read_settings(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def ours(entry: dict, script_name: str = "memory_hook.py") -> bool:
    args = entry.get("args") or []
    return bool(args) and args[0].replace("\\", "/").endswith("/integrations/hooks/" + script_name)


class InstallClaudeHooksTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="um-claude-hooks-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.settings = self.dir / "settings.json"

    def write(self, data: dict) -> None:
        atomic_write(self.settings, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    def install(self, repo: Path = REPO, remove: bool = False) -> str:
        return install_claude_hooks(repo, claude_dir=self.dir, remove=remove)

    def events(self) -> dict:
        return read_settings(self.settings).get("hooks", {})

    def test_fresh_install_then_repeat_is_byte_identical(self):
        msg = self.install()
        self.assertIn("installed", msg)
        first = self.settings.read_bytes()
        self.assertEqual(self.install(), "already up to date")
        self.assertEqual(self.settings.read_bytes(), first)
        for event in EVENTS:
            self.assertEqual(len(self.events()[event]), 1)
            entry = self.events()[event][0]["hooks"][0]
            self.assertEqual(entry["type"], "command")
            self.assertIsInstance(entry["args"], list)

    def test_path_with_spaces_and_chinese_is_installed_as_array_args(self):
        spaced = self.dir / "repo with 空格"
        spaced.mkdir()
        (spaced / "integrations" / "hooks").mkdir(parents=True)
        from shutil import copy2

        copy2(REPO / "integrations" / "hooks" / "memory_hook.py",
              spaced / "integrations" / "hooks" / "memory_hook.py")
        (spaced / "integrations" / "claude" / "hooks").mkdir(parents=True)
        copy2(REPO / "integrations" / "claude" / "hooks" / "settings-snippet.json",
              spaced / "integrations" / "claude" / "hooks" / "settings-snippet.json")
        self.install(spaced)
        for event in EVENTS:
            entry = self.events()[event][0]["hooks"][0]
            self.assertEqual(len(entry["args"]), 2)
            self.assertIn("repo with 空格", entry["args"][0])
            self.assertEqual(entry["args"][1],
                             "prompt-submit" if event == "UserPromptSubmit" else
                             "session-end" if event == "SessionEnd" else "session-start")

    def test_legacy_exec_entry_is_upgraded_in_place(self):
        self.write({"hooks": {event: [{"hooks": [{
            "type": "exec", "command": "python3",
            "args": [str(REPO / "integrations" / "hooks" / "memory_hook.py"), "session-start"],
        }]}] for event in EVENTS}})
        self.assertIn("installed", self.install())
        for event in EVENTS:
            groups = self.events()[event]
            self.assertEqual(len(groups), 1)
            entry = groups[0]["hooks"][0]
            self.assertEqual(entry["type"], "command")
            self.assertIn(entry["args"][1], ("session-start", "prompt-submit", "session-end"))
        self.assertEqual(self.install(), "already up to date")

    def test_moved_repo_path_updates_only_our_handler(self):
        self.install()
        old = str(REPO)
        moved = self.dir / "moved repo"
        moved.mkdir()
        (moved / "integrations" / "hooks").mkdir(parents=True)
        shutil.copy2(REPO / "integrations" / "hooks" / "memory_hook.py",
                     moved / "integrations" / "hooks" / "memory_hook.py")
        (moved / "integrations" / "claude" / "hooks").mkdir(parents=True)
        shutil.copy2(REPO / "integrations" / "claude" / "hooks" / "settings-snippet.json",
                     moved / "integrations" / "claude" / "hooks" / "settings-snippet.json")
        data = read_settings(self.settings)
        for event in EVENTS:
            entry = data["hooks"][event][0]["hooks"][0]
            entry["args"][0] = entry["args"][0].replace(old, str(moved))
        self.write(data)
        moved_msg = self.install(moved)
        self.assertTrue("installed" in moved_msg or "up to date" in moved_msg, moved_msg)
        for event in EVENTS:
            entry = self.events()[event][0]["hooks"][0]
            self.assertIn("moved repo", entry["args"][0])
        # A second pass is byte-stable.
        after = self.settings.read_bytes()
        self.assertEqual(self.install(moved), "already up to date")
        self.assertEqual(self.settings.read_bytes(), after)

    def test_uninstall_removes_only_our_handlers(self):
        self.install()
        data = read_settings(self.settings)
        data["hooks"]["UserPromptSubmit"][0]["hooks"].append(
            {"type": "command", "command": "echo", "args": ["unrelated"]}
        )
        data["hooks"]["SessionStart"].append({"hooks": [
            {"type": "command", "command": "echo", "args": ["other-group"]}
        ]})
        data["hooks"]["OtherEvent"] = [{"hooks": [
            {"type": "command", "command": "echo", "args": ["other-event"]}
        ]}]
        self.write(data)
        self.assertIn("removed", self.install(remove=True))
        events = self.events()
        self.assertEqual(events["UserPromptSubmit"][0]["hooks"],
                         [{"type": "command", "command": "echo", "args": ["unrelated"]}])
        self.assertEqual(events["SessionStart"],
                         [{"hooks": [{"type": "command", "command": "echo", "args": ["other-group"]}]}])
        self.assertEqual(events["OtherEvent"],
                         [{"hooks": [{"type": "command", "command": "echo", "args": ["other-event"]}]}])
        before = self.settings.read_bytes()
        self.assertEqual(self.install(remove=True), "no entries to remove")
        self.assertEqual(self.settings.read_bytes(), before)

    def test_repeated_uninstall_and_bad_settings_are_byte_stable(self):
        self.assertIn("installed", self.install())
        self.assertIn("removed", self.install(remove=True))
        after = self.settings.read_bytes()
        self.assertEqual(self.install(remove=True), "no entries to remove")
        self.assertEqual(self.settings.read_bytes(), after)

        bad_dir = self.dir / "bad-home"
        bad_dir.mkdir()
        (bad_dir / "settings.json").write_text("{not json\n", encoding="utf-8")
        with patch.object(setup_pkg, "_claude_dir", return_value=bad_dir):
            msg = install_claude_hooks(REPO, remove=True)
        self.assertIn("not valid JSON", msg)
        self.assertEqual((bad_dir / "settings.json").read_text(encoding="utf-8"), "{not json\n")
        # Non-object hooks is also left untouched.
        nonobj_dir = self.dir / "nonobj-home"
        nonobj_dir.mkdir()
        (nonobj_dir / "settings.json").write_text(json.dumps({"hooks": []}), encoding="utf-8")
        before = (nonobj_dir / "settings.json").read_bytes()
        with patch.object(setup_pkg, "_claude_dir", return_value=nonobj_dir):
            msg = install_claude_hooks(REPO, remove=True)
        self.assertIn("object", msg)
        self.assertEqual((nonobj_dir / "settings.json").read_bytes(), before)

    def test_ambiguous_script_name_is_kept_and_reported(self):
        self.write({"hooks": {"SessionStart": [{"hooks": [
            {"type": "command", "command": "python3",
             "args": [str(self.dir / "somewhere" / "memory_hook.py"), "session-start"]}
        ]}]}})
        msg = self.install()
        self.assertIn("installed", msg)
        events = self.events()
        self.assertEqual(len(events["SessionStart"][0]["hooks"]), 1)
        self.assertIn("somewhere", events["SessionStart"][0]["hooks"][0]["args"][0])
        self.assertEqual(len(events["UserPromptSubmit"][0]["hooks"]), 1)


class HookOwnershipAndStatusTests(unittest.TestCase):
    """P1-4/P1-5/P1-6: ownership, per-event status, config dir and malformed JSON."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="um-claude-hooks-r2-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.settings = self.dir / "settings.json"

    def write(self, data) -> None:
        atomic_write(self.settings, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    def read(self) -> dict:
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def install(self, repo: Path = REPO, remove: bool = False, claude_dir: Path | None = None) -> str:
        return install_claude_hooks(repo, claude_dir=claude_dir or self.dir, remove=remove)

    def status(self, repo: Path = REPO, claude_dir: Path | None = None) -> dict:
        return setup_pkg.hook_status(repo, claude_dir or self.dir)

    def _foreign_handler(self, command="third-party-runner"):
        return {"type": "command", "command": command,
                "args": [str(self.dir / "third-party" / "integrations" / "hooks" / "memory_hook.py"),
                         "session-start"]}

    def test_third_party_same_suffix_handler_is_preserved(self):
        third = self._foreign_handler()
        self.write({"hooks": {"SessionStart": [{"hooks": [third]}]}})
        self.install()
        groups = self.read()["hooks"]["SessionStart"]
        handlers = [h for g in groups for h in g["hooks"]]
        self.assertIn(third, handlers, "third-party handler must be untouched")
        self.assertTrue(any(h.get("command") != "third-party-runner" and ours(h) for h in handlers))
        self.assertIn("manual review", self.install().lower())

        self.install(remove=True)
        remaining = [h for g in self.read()["hooks"].get("SessionStart", []) for h in g["hooks"]]
        self.assertEqual(remaining, [third])

    def test_missing_old_path_handler_is_removed_on_direct_uninstall(self):
        self.install()
        data = self.read()
        old_handler = data["hooks"]["SessionStart"][0]["hooks"][0]
        old_handler["args"][0] = str(self.dir / "old-checkout" / "integrations" / "hooks" / "memory_hook.py")
        self.write(data)
        status = self.status()
        self.assertNotEqual(status["state"], "valid")
        self.assertIn("script-missing", status["detail"])
        self.install(remove=True)
        self.assertEqual(self.read()["hooks"].get("SessionStart", []), [])
        self.assertEqual(self.read()["hooks"], {})

    def test_extra_args_matcher_and_old_path_migrate_in_place(self):
        old_script = str(self.dir / "old repo" / "integrations" / "hooks" / "memory_hook.py")
        data = {"hooks": {"SessionStart": [{"matcher": "startup", "hooks": [
            {"type": "exec", "command": "python3", "args": [old_script, "session-start", "--legacy"],
             "custom": "keep-me"}
        ]}]}}
        self.write(data)
        msg = self.install()
        self.assertIn("installed", msg)
        group = self.read()["hooks"]["SessionStart"][0]
        self.assertEqual(group["matcher"], "startup")
        self.assertEqual(len(group["hooks"]), 1)
        entry = group["hooks"][0]
        self.assertEqual(entry["type"], "command")
        self.assertEqual(entry["args"][0], str((REPO / "integrations/hooks/memory_hook.py").resolve()))
        self.assertEqual(entry["args"][1:], ["session-start", "--legacy"])
        self.assertEqual(entry["custom"], "keep-me")
        self.assertEqual(self.status()["state"], "valid")

    def test_posix_path_comparison_is_case_sensitive(self):
        from unittest.mock import patch

        with patch.object(setup_pkg.os, "name", "posix"):
            self.assertTrue(setup_pkg._script_identity("/repo/integrations/hooks/memory_hook.py"))
            self.assertFalse(setup_pkg._script_identity("/repo/Integrations/hooks/memory_hook.py"))
            self.assertFalse(setup_pkg._script_identity("/repo/integrations/hooks/Memory_Hook.py"))
        with patch.object(setup_pkg.os, "name", "nt"):
            self.assertTrue(setup_pkg._script_identity("C:\\Repo\\Integrations\\Hooks\\Memory_Hook.py"))

    def test_event_mismatch_duplicate_and_missing_events_are_not_valid(self):
        self.install()
        data = self.read()
        data["hooks"]["SessionStart"][0]["hooks"][0]["args"][1] = "session-end"
        self.write(data)
        status = self.status()
        self.assertNotEqual(status["state"], "valid")
        self.assertIn("SessionStart", status["detail"])

        self.install()
        self.assertEqual(self.status()["state"], "valid")
        data = self.read()
        data["hooks"]["SessionStart"][0]["hooks"].append(dict(data["hooks"]["SessionStart"][0]["hooks"][0]))
        del data["hooks"]["UserPromptSubmit"]
        self.write(data)
        status = self.status()
        self.assertNotEqual(status["state"], "valid")
        self.assertIn("duplicate", status["detail"])
        self.assertIn("UserPromptSubmit", status["detail"])
        self.install()
        self.assertEqual(self.status()["state"], "valid")
        for event in EVENTS:
            self.assertEqual(len(self.read()["hooks"][event][0]["hooks"]), 1)

    def test_missing_command_and_missing_script_are_not_valid(self):
        self.install()
        data = self.read()
        data["hooks"]["SessionStart"][0]["hooks"][0]["command"] = str(self.dir / "deleted-python.exe")
        self.write(data)
        status = self.status()
        self.assertNotEqual(status["state"], "valid")
        self.assertIn("command-missing", status["detail"])

        self.install()
        self.assertEqual(self.status()["state"], "valid")
        checkout = self.dir / "checkout"
        for rel in ("core/unified_memory", "integrations/hooks", "integrations/hermes", "integrations/claude/hooks"):
            shutil.copytree(REPO / rel, checkout / rel, ignore=shutil.ignore_patterns("__pycache__"))
        self.install(checkout)
        self.assertEqual(self.status(checkout)["state"], "valid")
        (checkout / "integrations/hooks/memory_hook.py").unlink()
        status = self.status(checkout)
        self.assertNotEqual(status["state"], "valid")
        self.assertIn("script-missing", status["detail"])
        # Reinstalling from the healthy checkout migrates the old path back.
        self.install(REPO)
        self.assertEqual(self.status()["state"], "valid")

    def test_valid_entries_all_start_python(self):
        import subprocess

        self.install()
        for event in EVENTS:
            entry = self.read()["hooks"][event][0]["hooks"][0]
            proc = subprocess.run([entry["command"], "-c", "import sys"], capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0, (event, entry["command"], proc.stderr))

    def test_claude_config_dir_priority_and_explicit_override(self):
        from unittest.mock import patch

        custom = self.dir / "custom-claude"
        home = self.dir / "home"
        env = {"CLAUDE_CONFIG_DIR": str(custom), "HOME": str(home), "USERPROFILE": str(home)}
        with patch.dict(os.environ, env), patch.object(Path, "home", return_value=home):
            msg = install_claude_hooks(REPO)
        self.assertIn("installed", msg)
        self.assertTrue((custom / "settings.json").is_file())
        self.assertFalse((home / ".claude" / "settings.json").exists())
        with patch.dict(os.environ, env), patch.object(Path, "home", return_value=home):
            self.assertEqual(setup_pkg.hook_status(REPO)["state"], "valid")
        explicit = self.dir / "explicit"
        msg = install_claude_hooks(REPO, claude_dir=explicit)
        self.assertIn("installed", msg)
        self.assertTrue((explicit / "settings.json").is_file())

    def test_malformed_json_shapes_never_write_back_or_crash(self):
        from unittest.mock import patch

        cases = [
            ("root-list", []),
            ("root-scalar", "not-an-object"),
            ("hooks-null", {"hooks": None}),
            ("hooks-list", {"hooks": []}),
            ("group-hooks-null", {"hooks": {"SessionStart": [{"hooks": None}]}}),
            ("group-hooks-missing", {"hooks": {"SessionStart": [{"matcher": "x"}]}}),
            ("handler-scalar", {"hooks": {"SessionStart": [{"hooks": ["bad"]}]}}),
        ]
        for name, payload in cases:
            with self.subTest(case=name):
                path = self.dir / f"{name}.json"
                raw = json.dumps(payload, ensure_ascii=False) + "\n"
                path.write_text(raw, encoding="utf-8")
                before = path.read_bytes()
                dir_ = self.dir / name
                dir_.mkdir()
                (dir_ / "settings.json").write_bytes(before)
                status = setup_pkg.hook_status(REPO, dir_)
                self.assertEqual(status["state"], "invalid", name)
                self.assertTrue(status["detail"], name)
                msg = install_claude_hooks(REPO, dir_)
                self.assertIn("skipped", msg, name)
                self.assertEqual((dir_ / "settings.json").read_bytes(), before, name)
                self.assertEqual(list(dir_.glob("settings.json.bak-*")), [], name)
                msg = install_claude_hooks(REPO, dir_, remove=True)
                self.assertIn("skipped", msg, name)
                self.assertEqual((dir_ / "settings.json").read_bytes(), before, name)
        # A missing hooks key is ordinary and still installable.
        self.write({"theme": "dark"})
        self.assertIn("installed", self.install())
        self.assertEqual(self.status()["state"], "valid")


if __name__ == "__main__":
    unittest.main()
