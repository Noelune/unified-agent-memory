# -*- coding: utf-8 -*-
"""P3: the optional-adapter boundary — contract, isolation, post-commit failure."""
from __future__ import annotations

import ast
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p3_support as s  # noqa: E402

from unified_memory.app.lifecycle import adapters, tasks  # noqa: E402
from unified_memory.app.lifecycle.adapters import AdapterError, AdapterSpec  # noqa: E402
from unified_memory.infra import taskqueue  # noqa: E402

FOREIGN = ("hermes", "dsh", "tdai", "openclaw", "hermes_agent", "tencentdb")
SKELETONS = ("tdai-sync", "openclaw-pull", "openclaw-ack", "openclaw-publish", "hermes-side-duties")


def _spec(name, mode="post_commit", timeout=5.0, inputs=("event",), outputs=("synced",)):
    return AdapterSpec(name, "1", mode, timeout, inputs, outputs, True, "test double")


class StaticBoundaryTest(unittest.TestCase):
    def test_core_never_imports_external_systems(self):
        offenders = []
        for path in (s.CORE / "unified_memory").rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    names = [node.module]
                for name in names:
                    if name.split(".")[0].lower() in FOREIGN:
                        offenders.append(f"{path.name}: {name}")
        self.assertEqual(offenders, [])

    def test_every_adapter_declares_the_contract(self):
        listed = {a["name"]: a for a in adapters.describe()}
        for name in ("session-archive-candidates", "repair-existing", *SKELETONS):
            spec = listed[name]
            for field in ("version", "mode", "timeout_s", "inputs", "outputs", "implemented", "schema_version"):
                self.assertIn(field, spec, (name, field))
            self.assertIn(spec["mode"], ("read_only", "post_commit"))
            self.assertGreater(spec["timeout_s"], 0)
        for name in SKELETONS:
            self.assertFalse(listed[name]["implemented"], name)
        with self.assertRaises(ValueError):
            AdapterError("weird", "x")
        with self.assertRaises(ValueError):
            adapters.register(_spec("bad-mode", mode="sometimes"), lambda v, r: {})


class AdapterRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.root = s.Root()
        self.addCleanup(self.root.cleanup)
        self.root.pin_in_process(self)
        self.root.seed()
        self.cfg = str(self.root.write_config())

    def fake(self, name, fn, **kw):
        adapters.register(_spec(name, **kw), fn, replace=True)
        self.addCleanup(adapters.unregister, name)

    def test_skeletons_are_unavailable_and_never_queued(self):
        for name in SKELETONS:
            out = adapters.invoke(self.root.vault, name, {"event": "x"})
            self.assertEqual(out["status"], "unavailable", name)
        self.assertEqual(taskqueue.load(self.root.vault)["items"], {})

    def test_timeout_contract_violation_and_missing_input(self):
        self.fake("slow", lambda v, r: time.sleep(2) or {"synced": 1}, timeout=0.2)
        self.fake("liar", lambda v, r: {"wrong": 1})
        out = adapters.invoke(self.root.vault, "slow", {"event": "e1"})
        self.assertEqual((out["status"], out["error_class"], out["queued"]), ("failed", "transient", "retryable"))
        out = adapters.invoke(self.root.vault, "liar", {"event": "e1"})
        self.assertEqual((out["error_class"], out["queued"]), ("permanent", "failed_permanent"))
        out = adapters.invoke(self.root.vault, "liar", {})
        self.assertIn("missing", out["message"])

    def test_remote_failure_keeps_the_local_promotion_and_is_retryable(self):
        state = {"up": False, "calls": 0}

        def remote(_vault, request):
            state["calls"] += 1
            if not state["up"]:
                raise ConnectionError(f"remote down while syncing from {self.root.vault}")
            return {"synced": request["promoted"]}
        self.fake("fake-sync", remote, inputs=("event", "promoted"))
        code, out, err = s.run_main("--config", self.cfg, "promote", "--apply", "--sync", "fake-sync", "--json")
        env = s.envelope(out)
        self.assertEqual((code, env["status"]), (4, "partial"))
        self.assertEqual(env["data"]["promoted"], 3)
        sync = env["data"]["adapters"][0]
        self.assertEqual((sync["status"], sync["queued"]), ("failed", "retryable"))
        self.assertNotIn(str(self.root.vault), sync["message"])
        prefs = (self.root.vault / s.CTX / "我的偏好摘要.md").read_text(encoding="utf-8")
        self.assertIn(s.NEW_FACTS[0], prefs, "the local write stays committed")

        state["up"] = True
        code, out, _ = s.run_main("--config", self.cfg, "retry", sync["key"], "--json")
        self.assertEqual(code, 0, out)  # backoff has not passed yet: nothing_due
        self.assertEqual(s.envelope(out)["data"]["results"][0]["result"], "backoff")
        status, data = tasks.retry(self.root.vault, key=sync["key"], all_due=False,
                                   handlers=adapters.retry_handlers(self.root.vault), now=time.time() + 3600)
        self.assertEqual(status, "ok")
        calls = state["calls"]
        self.assertEqual(adapters.invoke(self.root.vault, "fake-sync", {
            "event": "promote", "promoted": 3, "sources": ["codex-20261222-100000-01.md"]})["skipped"], "already_done")
        self.assertEqual(state["calls"], calls, "a succeeded request is not re-sent")
        self.assertIn(s.NEW_FACTS[0], (self.root.vault / s.CTX / "我的偏好摘要.md").read_text(encoding="utf-8"))

    def test_read_only_adapter_cannot_be_a_sync_target_and_vice_versa(self):
        self.fake("fake-sync", lambda v, r: {"synced": 0})
        results = adapters.run_post_commit(self.root.vault, ["session-archive-candidates"], {"event": "x"})
        self.assertEqual(results[0]["error_class"], "permanent")
        code, out, _ = s.run_main("--config", self.cfg, "adapters", "run", "fake-sync", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(s.envelope(out)["errors"][0]["code"], "not-read-only")

    def test_session_archive_candidates_reads_both_archive_names_without_writing(self):
        legacy = self.root.vault / s.CTX / "Hermes会话自动归档"
        legacy.mkdir(exist_ok=True)
        (legacy / "2026-12-20.md").write_text(s.DAILY.replace("C:\\cfg\\demo", "C:\\old\\demo"),
                                              encoding="utf-8", newline="\n")
        before = s.snapshot(self.root.vault)
        out = adapters.invoke(self.root.vault, "session-archive-candidates", {}, queue_failures=False)
        self.assertEqual(s.diff(before, s.snapshot(self.root.vault)), [])
        archives = sorted(c["archive"] for c in out["output"]["candidates"])
        self.assertEqual(archives, ["Hermes会话自动归档/2026-12-20.md", "会话归档/2026-12-22.md"])
        code, text, _ = s.run_main("--config", self.cfg, "adapters", "run", "session-archive-candidates", "--json")
        self.assertEqual(code, 0)
        self.assertNotIn("C:\\\\cfg\\\\demo", text, "CLI output carries keys, not fact text")
        self.assertNotIn("固定在", text)


if __name__ == "__main__":
    unittest.main()
