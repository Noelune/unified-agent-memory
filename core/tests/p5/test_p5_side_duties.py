# -*- coding: utf-8 -*-
"""P5: isolated side-duty runner for Hermes cron responsibilities."""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "p3"))
import p3_support as s  # noqa: E402

sys.path.insert(0, str(s.REPO / "integrations" / "hermes"))
import side_duties  # noqa: E402

from unified_memory.infra.store import update_index  # noqa: E402

SCRIPT = s.REPO / "integrations" / "hermes" / "side_duties.py"
MONDAY = dt.date(2026, 12, 21)


class SideDutiesTest(unittest.TestCase):
    def setUp(self):
        self.root = s.Root("p5-duties-")
        self.addCleanup(self.root.cleanup)
        self.root.pin_in_process(self)
        self.root.seed(submissions=False, daily=False)
        self.cfg = str(self.root.write_config())
        ui = self.root.vault / s.CTX / "UI审美准则.md"
        duplicate = "- 重复事实：所有代理统一使用同一份模板（写入 2026-12-01｜来源：test）\n"
        ui.write_text(ui.read_text(encoding="utf-8") + duplicate + duplicate, encoding="utf-8", newline="\n")
        self.root.add_stale()
        update_index(self.root.vault)

    def test_cli_runs_real_repair_and_forgetter_and_reports_external_blockers(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--vault", str(self.root.vault),
             "--core", str(s.CORE), "--python", sys.executable, "--config", self.cfg,
             "--date", MONDAY.isoformat(), "--json"],
            env=self.root.child_env(), capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        self.assertEqual(proc.returncode, 6, proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["duties"]["repair-existing"]["status"], "ok")
        self.assertEqual(report["duties"]["forget"]["status"], "ok")
        for duty in ("tdai-sync", "openclaw-pull", "openclaw-ack", "openclaw-publish"):
            self.assertEqual(report["duties"][duty]["status"], "unavailable", duty)
            self.assertIn("external service", report["duties"][duty]["reason"])
        self.assertEqual(report["unavailable"],
                         ["openclaw-ack", "openclaw-publish", "openclaw-pull", "tdai-sync"])
        self.assertNotIn(str(self.root.path), proc.stdout)
        self.assertNotIn("重复事实", proc.stdout)

        ui = (self.root.vault / s.CTX / "UI审美准则.md").read_text(encoding="utf-8")
        self.assertEqual(ui.count("重复事实：所有代理统一使用同一份模板"), 1)
        backups = list((self.root.vault / s.CTX / "情境信息").glob("_repair_backup_*/*.md"))
        self.assertTrue(backups, "repair must leave a whole-note backup")
        self.assertIn("临时会议纪要备忘", (self.root.vault / s.CTX / "记忆遗忘区" / "UI审美准则.md").read_text(encoding="utf-8"))
        self.assertNotIn("临时会议纪要备忘", ui)

    def test_injected_transports_and_failure_isolation(self):
        report = side_duties.run_side_duties(
            self.root.vault, python=sys.executable, core=s.CORE, config=Path(self.cfg),
            today=dt.date(2026, 12, 22), env=self.root.child_env(),
            tdai_transport=lambda event: {"synced": 1},
            openclaw_pull=lambda: {"items": ["a", "b"]},
            openclaw_ack=lambda items: {"archived": len(items)},
            openclaw_publish=lambda: {"files": 2},
        )
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["duties"]["forget"]["status"], "skipped")
        for duty in ("tdai-sync", "openclaw-pull", "openclaw-ack", "openclaw-publish"):
            self.assertEqual(report["duties"][duty]["status"], "ok", duty)
        self.assertEqual(report["unavailable"], [])

        failed = side_duties.run_side_duties(
            self.root.vault, python=sys.executable, core=s.CORE, config=Path(self.cfg),
            today=dt.date(2026, 12, 22), env=self.root.child_env(),
            tdai_transport=lambda event: (_ for _ in ()).throw(RuntimeError("down")),
            openclaw_pull=lambda: {"items": []},
            openclaw_ack=lambda items: {"archived": 0},
            openclaw_publish=lambda: {"files": 0},
        )
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["duties"]["tdai-sync"]["status"], "failed")
        self.assertEqual(failed["duties"]["repair-existing"]["status"], "ok",
                         "one failed external duty must not hide the core duty")


if __name__ == "__main__":
    unittest.main()
