# -*- coding: utf-8 -*-
"""P3: explicit config path (--config > UNIFIED_MEMORY_CONFIG > ~/.unified-memory.yaml)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p3_support as s  # noqa: E402

from unified_memory.infra import config as infra_config  # noqa: E402


class ConfigPrecedenceTest(unittest.TestCase):
    """In-process resolution; each case pins its own temp world."""

    def setUp(self):
        self.root = s.Root()
        self.addCleanup(self.root.cleanup)
        self.root.pin_in_process(self)
        s.os.environ.pop("UNIFIED_MEMORY_VAULT", None)
        self.saved_default = infra_config.CONFIG_PATH
        self.addCleanup(setattr, infra_config, "CONFIG_PATH", self.saved_default)
        self.a = self.root.path / "a.yaml"
        self.b = self.root.path / "b.yaml"
        self.a.write_text("vault: C:/vault-a\n", encoding="utf-8")
        self.b.write_text("vault: C:/vault-b\n", encoding="utf-8")

    def test_shared_vault_selection(self):
        fixture = Path(__file__).resolve().parents[3] / "test" / "vault-selection.cases.json"
        for index, case in enumerate(json.loads(fixture.read_text(encoding="utf-8"))):
            with self.subTest(case=case["name"]):
                infra_config.CONFIG_PATH = self.root.path / f"default-{index}.yaml"
                if "base" in case:
                    infra_config.CONFIG_PATH.write_text(case["base"], encoding="utf-8")
                s.os.environ.pop(infra_config.CONFIG_ENV, None)
                s.os.environ.pop("UNIFIED_MEMORY_VAULT", None)
                if "custom" in case:
                    custom = self.root.path / f"custom-{index}.yaml"
                    s.os.environ[infra_config.CONFIG_ENV] = str(custom)
                    if case["custom"] is not None:
                        custom.write_text(case["custom"], encoding="utf-8")
                if "explicit" in case:
                    s.os.environ["UNIFIED_MEMORY_VAULT"] = case["explicit"]
                expected = case["expected"]
                if expected is None:
                    with self.assertRaises(infra_config.ConfigError) as raised:
                        infra_config.resolve_vault()
                    self.assertNotIn("PRIVATE_CONFIG_TEXT", str(raised.exception))
                else:
                    target = Path(expected) if expected else infra_config.DEFAULT_VAULT
                    self.assertEqual(infra_config.resolve_vault(), target)

    def test_default_path_still_works_without_flags(self):
        infra_config.CONFIG_PATH = self.a
        self.assertEqual(infra_config.config_source(), (self.a, "default"))
        self.assertEqual(infra_config.resolve_vault(), Path("C:/vault-a"))

    def test_default_config_absent_keeps_old_fallback(self):
        infra_config.CONFIG_PATH = self.root.path / "absent.yaml"
        self.assertEqual(infra_config.resolve_vault(), infra_config.DEFAULT_VAULT)

    def test_default_config_bad_encoding_keeps_old_fallback(self):
        bad = self.root.path / "bad-default.yaml"
        bad.write_bytes(b"vault: \xff\n")
        infra_config.CONFIG_PATH = bad
        self.assertEqual(infra_config.resolve_vault(), infra_config.DEFAULT_VAULT)

    def test_env_config_is_honoured(self):
        infra_config.CONFIG_PATH = self.a
        s.os.environ[infra_config.CONFIG_ENV] = str(self.b)
        self.assertEqual(infra_config.config_source()[1], "env")
        self.assertEqual(infra_config.resolve_vault(), Path("C:/vault-b"))

    def test_cli_config_overrides_env(self):
        s.os.environ[infra_config.CONFIG_ENV] = str(self.b)
        infra_config.use_config(self.a)
        self.addCleanup(infra_config.clear_config_override)
        self.assertEqual(infra_config.config_source(), (self.a.absolute(), "cli"))
        self.assertEqual(infra_config.resolve_vault(), Path("C:/vault-a"))

    def test_cli_config_vault_beats_vault_env_but_env_config_does_not(self):
        s.os.environ["UNIFIED_MEMORY_VAULT"] = "C:/vault-env"
        s.os.environ[infra_config.CONFIG_ENV] = str(self.b)
        self.assertEqual(infra_config.resolve_vault(), Path("C:/vault-env"))
        infra_config.use_config(self.a)
        self.addCleanup(infra_config.clear_config_override)
        self.assertEqual(infra_config.resolve_vault(), Path("C:/vault-a"))

    def test_default_path_follows_the_selection_at_call_time(self):
        # The old bug: resolve_vault read the CONFIG_PATH global directly, so
        # nothing but a rebind of that global could redirect it.
        s.os.environ[infra_config.CONFIG_ENV] = str(self.b)
        self.assertEqual(infra_config.default_path(), self.b)

    def test_missing_explicit_config_is_an_error_not_a_fallback(self):
        with self.assertRaises(infra_config.ConfigError) as ctx:
            infra_config.use_config(self.root.path / "nope.yaml")
        self.assertEqual(ctx.exception.code, "config-missing")
        s.os.environ[infra_config.CONFIG_ENV] = str(self.root.path / "nope.yaml")
        with self.assertRaises(infra_config.ConfigError):
            infra_config.resolve_vault()

    def test_unparseable_config_names_the_line_not_its_content(self):
        bad = self.root.path / "bad.yaml"
        bad.write_text("vault: C:/x\nsk-THIS-IS-NOT-A-KEY-LINE-1234567890\n", encoding="utf-8")
        with self.assertRaises(infra_config.ConfigError) as ctx:
            infra_config.use_config(bad)
        self.assertEqual(ctx.exception.code, "config-invalid")
        self.assertIn("line 2", str(ctx.exception))
        self.assertNotIn("sk-THIS", str(ctx.exception))
        bad.write_bytes(b"vault: \xff\xfe\n")
        with self.assertRaises(infra_config.ConfigError) as ctx:
            infra_config.use_config(bad)
        self.assertEqual(ctx.exception.code, "config-invalid")


class ConfigCliTest(unittest.TestCase):
    """Through the real CLI in a child process with a minimal environment."""

    def setUp(self):
        self.root = s.Root()
        self.addCleanup(self.root.cleanup)

    def _vault(self, name: str) -> Path:
        world = s.Root()
        self.addCleanup(world.cleanup)
        world.pin_in_process(self)
        world.vault = self.root.path / name
        world.seed(submissions=False, daily=False)
        return world.vault

    def test_cli_flag_env_and_precedence_end_to_end(self):
        va, vb = self._vault("va"), self._vault("vb")
        ca = self.root.write_config(va, self.root.path / "a.yaml")
        cb = self.root.write_config(vb, self.root.path / "b.yaml")
        env = self.root.child_env(extra={"UNIFIED_MEMORY_CONFIG": str(cb)})
        for argv, expected in ((["validate", "--json", "--show-paths"], vb),
                               (["--config", str(ca), "validate", "--json", "--show-paths"], va),
                               (["validate", "--config", str(ca), "--json", "--show-paths"], va)):
            code, out, err = self.root.run_cli(*argv, env=env)
            self.assertEqual(code, 0, err)
            data = s.envelope(out)["data"]
            self.assertEqual(Path(data["vault"]["path"]), expected, argv)
        # The legacy verb `status` honours the same selection.
        code, out, _ = self.root.run_cli("--config", str(ca), "status", "--json", env=env)
        self.assertEqual(code, 0)
        self.assertEqual(Path(s.envelope(out)["data"]["vault"]), va)

    def test_two_temp_vaults_never_read_each_others_config(self):
        va, vb = self._vault("va"), self._vault("vb")
        ca = self.root.write_config(va, self.root.path / "a.yaml")
        cb = self.root.write_config(vb, self.root.path / "b.yaml")
        (va / s.CTX / "Agent提交区" / "codex-20261222-090000-01.md").write_text(
            "- 用户偏好：只在 A 库出现的事实\n", encoding="utf-8")
        code_a, out_a, _ = self.root.run_cli("--config", str(ca), "promote", "--json")
        code_b, out_b, _ = self.root.run_cli("--config", str(cb), "promote", "--json")
        self.assertEqual((code_a, code_b), (0, 0))
        self.assertEqual(s.envelope(out_a)["data"]["candidates"], 1)
        self.assertEqual(s.envelope(out_b)["status"], "nothing_due")

    def test_missing_unparseable_and_bad_vault_exit_3_with_structured_error(self):
        bad = self.root.path / "bad.yaml"
        bad.write_text("no colon on this line\n", encoding="utf-8")
        gone = self.root.write_config(self.root.path / "no-such-vault", self.root.path / "gone.yaml")
        cases = (("missing", ["--config", str(self.root.path / "nope.yaml"), "validate", "--json"], "config-missing"),
                 ("invalid", ["--config", str(bad), "promote", "--json"], "config-invalid"),
                 ("vault", ["--config", str(gone), "validate", "--json"], None))
        for label, argv, code_name in cases:
            code, out, err = self.root.run_cli(*argv)
            self.assertEqual(code, 3, (label, out, err))
            env = s.envelope(out)
            self.assertEqual(env["status"], "untrusted", label)
            if code_name:
                self.assertEqual(env["errors"][0]["code"], code_name)
            else:
                self.assertIn("vault-missing", [p["code"] for p in env["data"]["problems"]])
            self.assertNotIn(str(self.root.path), out + err, label)
        code, _out, err = self.root.run_cli("--config", str(bad), "status")
        self.assertEqual(code, 3, "legacy verbs exit 3 on a bad explicit config too")
        self.assertIn("config-invalid", err)

    def test_promoter_forgetter_catchup_accept_config(self):
        va = self._vault("va")
        ca = self.root.write_config(va, self.root.path / "a.yaml")
        for module, args in (("unified_memory.promoter", ["--dry-run"]),
                             ("unified_memory.forgetter", ["--dry-run"]),
                             ("unified_memory.catchup", ["--check", "--json"])):
            code, out, err = self.root.run_cli("--config", str(ca), *args, module=module)
            self.assertEqual(code, 0, (module, err))
            code, _out, err = self.root.run_cli("--config", str(self.root.path / "nope.yaml"), *args, module=module)
            self.assertEqual(code, 3, (module, err))
            self.assertIn("config-missing", err)


if __name__ == "__main__":
    unittest.main()
