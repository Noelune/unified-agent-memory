# -*- coding: utf-8 -*-
"""P2 shadow comparison: core entry vs the new launcher vs the Hermes legacy
dry-run, all on temporary copies of one seeded vault.

Every entry gets its own copy, HOME, journal and index; the Hermes side is the
synthetic fixture promoter (``core/tests/fixtures/hermes_promoter``), unwired,
i.e. the legacy entry.  Each observed difference is classified as
预期差异 / 实际缺口 / 需要 P3 / 需要 P4 / 阻止切换 with its evidence.  Set
``LIFECYCLE_SHADOW_REPORT=<file>`` to keep the report (written outside the
temp root, never into a vault).
"""
import contextlib
import datetime as dt
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
CORE = REPO / "core"
RUNNER = REPO / "setup" / "lifecycle_runner.py"
sys.path.insert(0, str(CORE / "tests"))
sys.path.insert(0, str(RUNNER.parent))
import hermes_promoter_fixture as hermes_fixture  # noqa: E402
import lifecycle_runner as runner  # noqa: E402

CTX = "50-Agent-Context"
SEED_LINE = "- 用户偏好：回复保持简洁，先给结论再给细节（写入 2026-12-01｜来源：seed）\n"
SUBMISSION_FACTS = [
    "用户偏好：默认使用简体中文回答技术问题",
    "常用路径：项目目录固定在 D:\\proj\\demo 下",
    "用户偏好：回复保持简洁，先给结论再给细节",   # duplicate of the seed line
    "当前团队周会长期固定在每周三上午举行",        # no category rule matches
]
CONFLICT_FACT = "用户偏好：回复保持冗长，先给细节再给结论"
DAILY = (
    "# 2026-12-22\n\n## 10:00:00 turn `0123456789abcdef0123`\n\n"
    "### 候选长期事实 / 待整理重点\n- 默认配置目录固定在 C:\\cfg\\demo 下\n"
)


def _tree(root: Path) -> dict:
    return {str(p.relative_to(root)).replace("\\", "/"): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


def _changed(before: dict, after: dict) -> list:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def _canon(base: Path) -> dict:
    """Vault bytes with the random block ids (`` ^c-<hex>``) masked."""
    return {k: re.sub(r" \^c-[0-9a-f]+", " ^c-*", v.decode("utf-8"))
            for k, v in _tree(base / "vault").items()}


class ShadowDryRunTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="p2-shadow-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        seed = self.root / "seed"
        shutil.copytree(REPO / "vault-template", seed)
        ctx = seed / CTX
        with open(ctx / "我的偏好摘要.md", "a", encoding="utf-8") as fh:
            fh.write("\n" + SEED_LINE)
        (ctx / "Agent提交区" / "codex-20261222-010000-01.md").write_text(
            "".join(f"- {fact}\n" for fact in SUBMISSION_FACTS), encoding="utf-8")
        (ctx / "Agent提交区" / "claude-20261222-010000-02.md").write_text(
            f"- {CONFLICT_FACT}\n", encoding="utf-8")
        (ctx / "会话归档" / "2026-12-22.md").write_text(DAILY, encoding="utf-8")
        self.seed = seed

    def entry(self, name: str) -> tuple[Path, dict]:
        """A private copy of the seed: <root>/<name>/{vault,home,work}."""
        base = self.root / name
        shutil.copytree(self.seed, base / "vault")
        (base / "home").mkdir()
        (base / "work").mkdir()
        (base / "home" / ".unified-memory.yaml").write_text(f"vault: {base / 'vault'}\n", encoding="utf-8")
        env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("UNIFIED_MEMORY_")},
            "HOME": str(base / "home"), "USERPROFILE": str(base / "home"),
            "UNIFIED_MEMORY_JOURNAL_DIR": str(base / "home" / "journal"),
            "UNIFIED_MEMORY_INDEX_DB": str(base / "home" / "index.db"),
            "PYTHONIOENCODING": "utf-8",
        }
        return base, env

    def run_in(self, base: Path, env: dict, argv: list, core_path: bool = False):
        env = {**env, "PYTHONPATH": str(CORE)} if core_path else env
        before = _tree(base)
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                              env=env, cwd=str(base / "work"), timeout=240)
        return proc, _changed(before, _tree(base))

    def core_module(self, name, module, *args):
        base, env = self.entry(name)
        proc, writes = self.run_in(base, env, [sys.executable, "-m", module, *args,
                                               "--vault", str(base / "vault")], core_path=True)
        return base, proc, writes

    def launcher(self, name, mode):
        base, env = self.entry(name)
        argv = [sys.executable, str(RUNNER), mode, "--python", sys.executable, "--core", str(CORE),
                "--vault", str(base / "vault"), "--config", str(base / "home" / ".unified-memory.yaml"),
                "--workdir", str(base / "work"), "--log-dir", str(base / "logs"), "--timeout", "180"]
        proc, writes = self.run_in(base, env, argv)
        return base, proc, json.loads(proc.stdout), writes

    def test_shadow_report(self):
        entries: dict = {}

        _, check, check_writes = self.core_module("core_check", "unified_memory.catchup", "--check", "--json")
        entries["core_catchup_check"] = {"exit": check.returncode, "due": json.loads(check.stdout),
                                         "writes": check_writes}

        _, review, review_writes = self.core_module("core_review", "unified_memory.promoter", "--review")
        entries["core_promoter_review"] = {"exit": review.returncode, "writes": review_writes}

        core_base, core_run, core_writes = self.core_module("core_run", "unified_memory.catchup", "--json")
        promoted = re.search(r"auto-promoted (\d+) fact", core_run.stdout)
        entries["core_catchup_run"] = {
            "exit": core_run.returncode, "promoted": int(promoted.group(1)) if promoted else 0,
            "conflict_warning": bool(re.search(r"conflict\(s\) queued", core_run.stdout)),
            "writes": [w for w in core_writes if w.startswith("vault/")],
        }

        _, _, dry, dry_writes = self.launcher("launcher_dry", "--dry-run")
        entries["launcher_dry_run"] = {"exit": dry["exit_code"], "preview": dry.get("preview"),
                                       "writes": dry_writes}

        # The scheduled JobSpec commands, run by hand in sequence: what the
        # launcher runs, minus its budget, lock and post-checks.
        jobspec_base, jobspec_env = self.entry("core_jobspec")
        jobspec_runs, jobspec_writes = [], set()
        for module, flag in (("unified_memory.promoter", "--auto"), ("unified_memory.forgetter", "--apply")):
            proc, writes = self.run_in(jobspec_base, jobspec_env, [
                sys.executable, "-m", module, flag, "--vault", str(jobspec_base / "vault")], core_path=True)
            jobspec_runs.append(proc)
            jobspec_writes.update(w for w in writes if w.startswith("vault/"))
        promoted = re.search(r"auto-promoted (\d+) fact", jobspec_runs[0].stdout)
        entries["core_jobspec"] = {"exit": [p.returncode for p in jobspec_runs],
                                   "promoted": int(promoted.group(1)) if promoted else 0,
                                   "writes": sorted(jobspec_writes)}

        run_base, _, run_out, run_writes = self.launcher("launcher_run", "--run")
        entries["launcher_run"] = {"exit": run_out["exit_code"], "result": run_out.get("result"),
                                   "jobs": run_out.get("jobs"), "non_goals": run_out.get("non_goals"),
                                   "writes": [w for w in run_writes if w.startswith("vault/")]}
        launcher_vs_catchup = sorted(k for k in set(_canon(run_base)) | set(_canon(core_base))
                                     if _canon(run_base).get(k) != _canon(core_base).get(k))
        entries["launcher_vs_catchup_run"] = launcher_vs_catchup

        hermes_base, hermes_env = self.entry("hermes_legacy")
        (hermes_base / "hermes" / "scripts").mkdir(parents=True)
        script = hermes_fixture.install_promoter(hermes_base, wired=False)
        hermes_env = {**hermes_env, **hermes_fixture.isolated_env(hermes_base)}
        # Loaded in-process so load_promoter can assert every Hermes path is
        # inside this root before anything runs (matters for the real-copy layer).
        module = hermes_fixture.load_promoter(script, hermes_base, hermes_env, "shadow_legacy_promoter")
        self.addCleanup(sys.modules.pop, "shadow_legacy_promoter", None)
        before, out = _tree(hermes_base), io.StringIO()
        with mock.patch.dict(os.environ, hermes_env), contextlib.redirect_stdout(out):
            hermes_exit = module.main(["--dry-run", "--no-digest", "--days", "2"])
        hermes_writes = [w for w in _changed(before, _tree(hermes_base)) if not w.endswith(".pyc")]
        legacy = json.loads(out.getvalue())
        entries["hermes_legacy_dry_run"] = {
            "exit": hermes_exit, "candidates_found": legacy["candidates_found"],
            "candidates_new": legacy["candidates_new"], "would_add": legacy["added_items"],
            "duplicates": legacy["duplicates_skipped"], "unclassified": legacy["unclassified_skipped"],
            "conflicts": len(legacy["conflicts"]),
            "writes": hermes_writes,
        }

        preview = entries["launcher_dry_run"]["preview"]["promote"]
        hermes = entries["hermes_legacy_dry_run"]

        # -- invariants the switch relies on ----------------------------------
        self.assertEqual(entries["launcher_dry_run"]["writes"], [], "launcher dry-run writes nothing")
        self.assertEqual(entries["core_catchup_check"]["writes"], [])
        self.assertEqual((entries["core_catchup_check"]["exit"], entries["launcher_dry_run"]["exit"]),
                         (0, runner.EXIT_DUE))
        self.assertIn(f"vault/{CTX}/情境信息/待晋升.md", entries["core_promoter_review"]["writes"],
                      "core's --review is not a dry run")
        self.assertEqual(preview["pending"], entries["core_catchup_run"]["promoted"],
                         "launcher preview predicts what core's write entry promotes")
        self.assertEqual(preview["pending"], entries["core_jobspec"]["promoted"])
        self.assertEqual(entries["core_jobspec"]["exit"], [0, 0])
        self.assertEqual(entries["launcher_run"]["exit"], runner.EXIT_OK)
        self.assertEqual(entries["launcher_run"]["jobs"],
                         {"promote": {"status": "ok"}, "forget": {"status": "ok"}})
        self.assertEqual(_canon(run_base), _canon(jobspec_base),
                         "launcher --run leaves the same canonical results as the core JobSpec commands")
        self.assertEqual(preview["sources"], 2, "core reads only Agent提交区")
        if hermes_fixture.layer() == "synthetic fixture":
            self.assertEqual(hermes["candidates_found"], len(SUBMISSION_FACTS) + 2,
                             "Hermes legacy reads both submissions and the daily archive")
            self.assertTrue(hermes["writes"], "the legacy dry-run is known not to be write-free")

        differences = [
            {"item": "会话归档 候选长期事实", "class": "阻止切换",
             "evidence": f"Hermes candidates_found={hermes['candidates_found']} (含 1 条日归档候选)；"
                         f"core/launcher sources={preview['sources']}，只读 Agent提交区",
             "note": "方案 B 停用 Hermes cron 后日归档候选无人晋升；需 P3 adapter 或用户接受"},
            {"item": "未归类事实", "class": "需要 P4",
             "evidence": f"Hermes unclassified_skipped={hermes['unclassified']}；"
                         f"core pending 落入 未归类事实.md={preview['unclassified']}",
             "note": "两套分类规则与未归类策略不同（规则源统一属阶段 4）"},
            {"item": "重复", "class": "一致" if hermes["duplicates"] == preview["duplicates"] else "预期差异",
             "evidence": f"Hermes duplicates={hermes['duplicates']}；core duplicates={preview['duplicates']}"},
            {"item": "冲突", "class": "一致" if hermes["conflicts"] == preview["conflicts"] else "预期差异",
             "evidence": f"Hermes conflicts={hermes['conflicts']}；core conflicts={preview['conflicts']}"
                         f"（cross={preview['cross_conflicts']}，supersede={preview['supersessions']}）",
             "note": "检测器不同：Hermes 只在偏好笔记做 bigram；core 做跨文档冲突且整源挂起"},
            {"item": "候选/待晋升数", "class": "预期差异",
             "evidence": f"Hermes would_add={hermes['would_add']}（含日归档候选、不含未归类）；"
                         f"core pending={preview['pending']}（含未归类、不含日归档），"
                         f"core 实际晋升={entries['core_catchup_run']['promoted']}",
             "note": "数量可能相同但集合不同，不能用计数相等证明等价"},
            {"item": "core 无纯预览入口", "class": "需要 P3",
             "evidence": f"promoter --review 写入 {entries['core_promoter_review']['writes']}；"
                         "launcher 只能在临时副本上调用 review()",
             "note": "实际缺口：核心 CLI 需提供不写的 dry-run（阶段 3 CLI 要求）"},
            {"item": "Hermes 旧入口 dry-run 写入", "class": "预期差异",
             "evidence": f"Hermes --dry-run 写入 {hermes['writes']}",
             "note": "旧脚本已知行为（ensure_note/冲突队列表头）；P1 冻结，切换后旧入口不再运行"},
            {"item": "退出码", "class": "预期差异",
             "evidence": f"catchup --check={entries['core_catchup_check']['exit']}（恒 0）；"
                         f"launcher --dry-run={entries['launcher_dry_run']['exit']}（10=有到期）"},
            {"item": "launcher --run 与 core JobSpec 命令（promoter --auto + forgetter --apply）", "class": "一致",
             "evidence": f"两份 vault 除随机块 id 外逐字节一致；写入集 {entries['launcher_run']['writes']}"},
            {"item": "launcher --run 与 core catchup.run", "class": "阻止切换",
             "evidence": f"屏蔽回填随机块 id 后仍不同的文件 {launcher_vs_catchup}；"
                         f"launcher non_goals={entries['launcher_run']['non_goals']}",
             "note": "catchup.run 另跑回填/队列摘要/漂移校验，且不论 auto_promote 结果都重新盖章；"
                     "P2 launcher 不跑也不验证这些。DSH 降级为只读后它们无人调度，切换前需决定去向"},
            {"item": "Hermes cron 附带职责", "class": "需要 P3",
             "evidence": "cron wrapper 另含 TDAI 网关保活、OpenClaw pull/ack/publish、--repair-existing、"
                         "周一 memory_forgetter；launcher/core catchup 均不含",
             "note": "停用 Hermes cron 前需决定这些职责的去向（adapter 或保留为仅通知任务）"},
            {"item": "调度状态.json", "class": "阻止切换",
             "evidence": "core/launcher 写 last_promote；Hermes 只写自身 state，从不盖章",
             "note": "Hermes cron 未停用时 launcher 会被 --hermes-state 门挡下（exit 5），DSH catchup 仍会双写"},
        ]
        report = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"),
                  "hermes_layer": hermes_fixture.layer(), "entries": entries, "differences": differences}
        target = os.environ.get("LIFECYCLE_SHADOW_REPORT")
        if target:
            Path(target).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        self.assertTrue(all(d["class"] in {"一致", "预期差异", "实际缺口", "需要 P3", "需要 P4", "阻止切换"}
                            for d in differences))


if __name__ == "__main__":
    unittest.main()
