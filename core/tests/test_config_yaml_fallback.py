# -*- coding: utf-8 -*-
"""The stdlib YAML fallback must read this repo's own driftrc.yaml.

`drift:python` is the last gate of `npm run check`, and it used to fail outright
on a machine without PyYAML — telling the reader to `pip install pyyaml` for a
file the project ships itself, in a project whose selling point is a
stdlib-only core.

These tests pin the two properties that matter:

  1. The fallback reads the real `driftrc.yaml` to the SAME structure PyYAML
     does, field for field. Parsing "something dict-ish" is not enough: the
     drift engine reads `tools[].name`, `config[].env` and
     `canonical_docs.expected_map`, and a dropped sibling key silently makes
     those checks vacuous instead of failing loudly.
  2. Anything outside the documented subset is REFUSED. A config reader that
     guesses at structure produces wrong answers with no signal, which is worse
     than an error naming what it cannot parse.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from unified_memory.infra import config_yaml

REPO = Path(__file__).resolve().parents[2]
DRIFTRC = REPO / "driftrc.yaml"


class DriftrcEquivalenceTest(unittest.TestCase):
    """The fallback and PyYAML must agree on the file this repo ships."""

    def setUp(self) -> None:
        self.text = DRIFTRC.read_text(encoding="utf-8")

    def test_fallback_matches_pyyaml_when_available(self) -> None:
        if not config_yaml.AVAILABLE:  # pragma: no cover - env dependent
            self.skipTest("PyYAML not installed; nothing to compare against")
        from_pyyaml = config_yaml.safe_load(self.text)
        original = config_yaml._yaml
        config_yaml._yaml = None
        try:
            from_fallback = config_yaml.safe_load(self.text)
        finally:
            config_yaml._yaml = original
        self.assertEqual(from_fallback, from_pyyaml)

    def test_fallback_reads_every_field_the_drift_engine_uses(self) -> None:
        original = config_yaml._yaml
        config_yaml._yaml = None
        try:
            data = config_yaml.safe_load(self.text)
        finally:
            config_yaml._yaml = original

        self.assertEqual(data["version"], 1)
        self.assertEqual(
            [tool["name"] for tool in data["tools"]],
            ["memory_search", "memory_show", "memory_submit", "memory_status"],
        )
        # The whole entry, not just the first key: `env` used to be dropped, and
        # a dropped env makes check_config pass without comparing anything.
        self.assertEqual(
            data["config"][0],
            {
                "key": "vaultPath",
                "env": "UNIFIED_MEMORY_VAULT",
                "doc": "常用路径与环境.md",
            },
        )
        self.assertEqual(
            data["canonical_docs"]["expected_map"]["coord"],
            "Codex-Claude-Hermes协作规则.md",
        )
        self.assertEqual(data["vault_template"], "vault-template/50-Agent-Context")

    def test_sibling_keys_are_not_swallowed_after_a_sequence_item(self) -> None:
        original = config_yaml._yaml
        config_yaml._yaml = None
        try:
            got = config_yaml.safe_load(
                "items:\n  - a: 1\n    b: 2\n    c: 3\n  - a: 4\n    b: 5\n"
            )
        finally:
            config_yaml._yaml = original
        self.assertEqual(
            got,
            {"items": [{"a": 1, "b": 2, "c": 3}, {"a": 4, "b": 5}]},
        )

    def test_nested_block_inside_a_sequence_item(self) -> None:
        original = config_yaml._yaml
        config_yaml._yaml = None
        try:
            got = config_yaml.safe_load(
                "outer:\n  - id: one\n    tags:\n      - a\n      - b\n  - id: two\n    tags: []\n"
            )
        finally:
            config_yaml._yaml = original
        self.assertEqual(
            got,
            {"outer": [{"id": "one", "tags": ["a", "b"]}, {"id": "two", "tags": []}]},
        )


class SubsetRefusalTest(unittest.TestCase):
    """Constructs the fallback does not implement are refused, never guessed."""

    CASES = {
        "flow sequence value": "a: [1, 2]\n",
        "flow mapping value": "a: {b: 1}\n",
        "anchor": "a: &anchor 1\n",
        "alias": "a: *alias\n",
        "block scalar": "a: |\n  text\n",
        "tab indentation": "a:\n\t- x\n",
    }

    def test_refuses_outside_the_subset(self) -> None:
        original = config_yaml._yaml
        config_yaml._yaml = None
        try:
            for label, text in self.CASES.items():
                with self.subTest(label):
                    with self.assertRaises(config_yaml.YamlUnavailable):
                        config_yaml.safe_load(text)
        finally:
            config_yaml._yaml = original

    def test_scalars_are_typed_like_yaml(self) -> None:
        original = config_yaml._yaml
        config_yaml._yaml = None
        try:
            got = config_yaml.safe_load(
                'n: 3\nf: 1.5\nt: true\nno: off\nnil: ~\n'
                'q: "has # hash"\ns: \'single\'\nempty:\n'
            )
        finally:
            config_yaml._yaml = original
        self.assertEqual(
            got,
            {
                "n": 3,
                "f": 1.5,
                "t": True,
                "no": False,
                "nil": None,
                "q": "has # hash",
                "s": "single",
                "empty": None,
            },
        )


class DriftWithoutPyYAMLTest(unittest.TestCase):
    """`memory drift` itself must not require the optional dependency."""

    def test_detector_loads_driftrc_from_the_repo_root(self) -> None:
        from unified_memory.app.maintain.drift import DriftDetector

        original = config_yaml._yaml
        config_yaml._yaml = None
        try:
            detector = DriftDetector(REPO)
            loaded = detector.load_driftrc()
        finally:
            config_yaml._yaml = original
        self.assertIn("tools", loaded)
        self.assertIn("config", loaded)

    def test_non_mapping_driftrc_is_reported_not_ignored(self) -> None:
        from unified_memory.app.maintain.drift import DriftDetector

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "driftrc.yaml").write_text("- just\n- a list\n", encoding="utf-8")
            original = config_yaml._yaml
            config_yaml._yaml = None
            try:
                with self.assertRaises(config_yaml.YamlUnavailable):
                    DriftDetector(root).load_driftrc()
            finally:
                config_yaml._yaml = original


if __name__ == "__main__":
    unittest.main()
