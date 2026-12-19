# -*- coding: utf-8 -*-
"""hotpath_bench — measure core search/index hot paths and panel concurrency.

M08 measurement only for the Python hot paths: no production core code is
changed by this script. It builds a golden fixture and a larger synthetic
vault, pins all derived state into a temp root, disables embeddings, and samples
(at least 30 raw samples per hot path by default):

  * first index build — one fresh SQLite database per sample
  * unchanged ("hot") index update — every sample records rebuilt doc count
  * hot search through the normal `memory.search_index` entry
  * edit followed DIRECTLY by normal search (no manual update_index first)

The panel concurrency half lives in `bench/panel_bench.mjs`: it drives the real
`src/index.ts` entry, instruments actual core spawns, and covers TTL expiry,
vault switching, write-after refresh and failure retry.

Raw samples, per-sample rebuilt document counts and core spawn counts are kept
in the JSON output; no threshold is applied here.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "core"))
sys.path.insert(0, str(REPO / "bench"))

import golden_fixture  # noqa: E402
import run as bench_run  # noqa: E402

from unified_memory import memory as memory_mod  # noqa: E402
from unified_memory.infra.store import update_index as store_update_index  # noqa: E402
import unified_memory.infra.store.search_index as search_index_mod  # noqa: E402


def _pct(values: list[float], pct: int) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    idx = min(len(ordered) - 1, max(0, math.ceil(pct / 100 * len(ordered)) - 1))
    return round(ordered[idx], 3)


def _summary(values: list[float]) -> dict:
    return {
        "n": len(values),
        "p50_ms": _pct(values, 50),
        "p95_ms": _pct(values, 95),
        "mean_ms": round(statistics.mean(values), 3) if values else 0.0,
        "min_ms": round(min(values), 3) if values else 0.0,
        "max_ms": round(max(values), 3) if values else 0.0,
    }


def _build_large_vault(root: Path, docs: int = 40, facts_per_doc: int = 30) -> Path:
    vault = root / "large"
    ctx = vault / "50-Agent-Context"
    ctx.mkdir(parents=True, exist_ok=True)
    for d in range(docs):
        lines = [f"# 主题笔记 {d}", ""]
        for f in range(facts_per_doc):
            lines.append(
                f"- 主题{d}事实{f}：服务器端口为 {9000 + d * 100 + f}（写入 2026-01-01｜来源：Agent提交区/bench.md）"
            )
        (ctx / f"主题-{d:02d}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return vault


def _first_index_samples(vault: Path, label: str, n: int, root: Path) -> dict:
    """Time n true first builds, each against a brand-new SQLite database."""
    fresh_root = root / "fresh-index" / label
    samples_ms: list[float] = []
    rebuilt: list[int] = []
    fts_flags: list[bool] = []
    for i in range(n):
        base = fresh_root / f"fresh-{i:02d}" / "index.db"
        base.parent.mkdir(parents=True, exist_ok=True)
        memory_mod.INDEX_DB = base
        t0 = time.perf_counter()
        result = store_update_index(vault)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        samples_ms.append(round(elapsed_ms, 3))
        rebuilt.append(int(result["changed_docs"]))
        fts_flags.append(bool(result["fts"]))
    return {
        "summary": _summary(samples_ms),
        "samples_ms": samples_ms,
        "rebuilt_docs": rebuilt,
        "fts": all(fts_flags),
        "fresh_db_per_sample": True,
    }


def _hot_index_samples(vault: Path, n: int) -> dict:
    samples_ms: list[float] = []
    rebuilt: list[int] = []
    for _ in range(n):
        t0 = time.perf_counter()
        result = store_update_index(vault)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        samples_ms.append(round(elapsed_ms, 3))
        rebuilt.append(int(result["changed_docs"]))
    return {
        "summary": _summary(samples_ms),
        "samples_ms": samples_ms,
        "rebuilt_docs": rebuilt,
    }


def _instrumented_search_calls() -> tuple[list[int], callable]:
    calls: list[int] = []
    original = search_index_mod.update_index

    def wrapper(vault: Path, verbose: bool = False) -> dict:
        result = original(vault, verbose=verbose)
        calls.append(int(result["changed_docs"]))
        return result

    search_index_mod.update_index = wrapper
    return calls, original


def _editor(note: Path):
    marker = "## 已取代"

    def edit(line: str) -> None:
        text = note.read_text(encoding="utf-8")
        if marker in text:
            head, tail = text.split(marker, 1)
            text = head + line + "\n\n" + marker + tail
        else:
            text = text.rstrip("\n") + "\n" + line + "\n"
        note.write_text(text, encoding="utf-8")

    return edit


def measure(vault: Path, label: str, n: int, root: Path) -> dict:
    bench_run._patch_embed_off()
    facts = sum(
        1 for p in (vault / "50-Agent-Context").glob("*.md")
        for line in p.read_text(encoding="utf-8").splitlines()
        if line.startswith("- ")
    )
    docs = len(list((vault / "50-Agent-Context").glob("*.md")))
    # First builds get their own fresh databases; every sample must rebuild all
    # docs (a prior warm-up would hide the real first-build cost).
    first = _first_index_samples(vault, label, n, root)

    # Hot paths use one shared database, built once before sampling.
    hot_base = root / "hot-index" / f"{label}.db"
    hot_base.parent.mkdir(parents=True, exist_ok=True)
    memory_mod.INDEX_DB = hot_base
    initial = store_update_index(vault)
    hot_index = _hot_index_samples(vault, n)

    calls, original_update = _instrumented_search_calls()
    try:
        query = "服务器端口为 9000" if label == "large" else "同步端口"
        hot_search_ms: list[float] = []
        hot_search_counts: list[int] = []
        hot_search_rebuilt: list[list[int]] = []
        for _ in range(n):
            calls.clear()
            t0 = time.perf_counter()
            result = memory_mod.search_index(query, 10, vault)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            hot_search_ms.append(round(elapsed_ms, 3))
            hot_search_counts.append(int(result.get("count", len(result.get("results", [])))))
            hot_search_rebuilt.append(list(calls))

        target = vault / "50-Agent-Context" / "主题-00.md"
        note = target if target.is_file() else (vault / "50-Agent-Context" / "常用路径与环境.md")
        edit = _editor(note)
        edit_ms: list[float] = []
        edit_rebuilt: list[list[int]] = []
        edit_visible: list[bool] = []
        edit_counts: list[int] = []
        for i in range(n):
            token = f"热路径编辑{label}{i:02d}号"
            edit(f"- {token}（写入 2026-01-01｜来源：Agent提交区/bench.md）")
            calls.clear()
            # Normal search entry: it self-heals the index, no manual rebuild.
            t0 = time.perf_counter()
            result = memory_mod.search_index(token, 10, vault)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            edit_ms.append(round(elapsed_ms, 3))
            edit_rebuilt.append(list(calls))
            edit_counts.append(int(result.get("count", len(result.get("results", [])))))
            visible = any(
                token in str(row.get("snippet", "")) or token in str(row.get("line", ""))
                for row in result.get("results", [])
            )
            edit_visible.append(bool(visible))
    finally:
        search_index_mod.update_index = original_update

    return {
        "vault": label,
        "facts": facts,
        "docs": docs,
        "initial_hot_setup_rebuilt": int(initial["changed_docs"]),
        "first_index_build": first,
        "hot_index": hot_index,
        "hot_search": {
            "query": query,
            "summary": _summary(hot_search_ms),
            "samples_ms": hot_search_ms,
            "result_counts": hot_search_counts,
            "index_rebuilt_docs_per_search": hot_search_rebuilt,
        },
        "edit_then_search": {
            "note": note.name,
            "summary": _summary(edit_ms),
            "samples_ms": edit_ms,
            "rebuilt_docs_per_search": edit_rebuilt,
            "result_counts": edit_counts,
            "visible": edit_visible,
            "all_visible": all(edit_visible),
            "all_single_rebuild": all(reb == [1] for reb in edit_rebuilt),
        },
    }


def _run_panel_bench(samples: int, tmp_root: Path) -> dict:
    out_path = tmp_root / "panel-bench.json"
    node = shutil.which("node") or "node"
    env = os.environ.copy()
    # Isolate the Node/panel harness and every Python core it spawns.
    home = tmp_root / "panel-home"
    home.mkdir(parents=True, exist_ok=True)
    tmp = tmp_root / "panel-tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    state = tmp_root / "panel-core-state"
    state.mkdir(parents=True, exist_ok=True)
    for key in ("HOME", "USERPROFILE", "CLAUDE_CONFIG_DIR"):
        env[key] = str(home)
    for key in ("TEMP", "TMP", "TMPDIR"):
        env[key] = str(tmp)
    for key in list(env):
        if key.startswith("UNIFIED_MEMORY_") and key != "UNIFIED_MEMORY_PYTHON":
            env.pop(key, None)
    env["UNIFIED_MEMORY_PYTHON"] = sys.executable
    env["UNIFIED_MEMORY_INDEX_DB"] = str(state / "index.db")
    env["UNIFIED_MEMORY_JOURNAL_DIR"] = str(state / "journal")
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["NODE_ENV"] = "test"
    env["npm_config_offline"] = "true"
    env["NO_UPDATE_NOTIFIER"] = "1"
    cmd = [node, str(REPO / "bench" / "panel_bench.mjs"), "--samples", str(samples), "--out", str(out_path)]
    proc = subprocess.run(
        cmd, cwd=str(REPO), env=env, capture_output=True, text=True, timeout=1800,
    )
    if proc.returncode != 0:
        raise SystemExit(
            f"panel_bench failed (rc={proc.returncode}):\nstdout: {proc.stdout[-1000:]}\nstderr: {proc.stderr[-2000:]}"
        )
    return json.loads(out_path.read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser(prog="hotpath_bench")
    ap.add_argument("--samples", type=int, default=30)
    ap.add_argument("--out", required=True)
    ap.add_argument("--skip-panel", action="store_true")
    args = ap.parse_args()
    if args.samples < 30:
        raise SystemExit("--samples must be >= 30")

    root = Path(tempfile.mkdtemp(prefix="um-hotpath-bench-"))
    try:
        fixture = golden_fixture.build_fixture_vault(root / "fixture")
        large = _build_large_vault(root / "large")
        node_version = ""
        try:
            p = subprocess.run(
                [shutil.which("node") or "node", "--version"],
                capture_output=True, text=True, timeout=30,
            )
            node_version = p.stdout.strip()
        except Exception:  # noqa: BLE001
            pass
        panel = _run_panel_bench(args.samples, root) if not args.skip_panel else {"skipped": True}
        report = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "environment": {
                "python": sys.version.split()[0],
                "python_executable": sys.executable,
                "node": node_version,
                "platform": sys.platform,
                "network_embedding": "disabled",
                "samples_requested": args.samples,
            },
            "fixture": measure(fixture, "fixture", args.samples, root),
            "large": measure(large, "large", args.samples, root),
            "panel": panel,
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    brief = {}
    for label in ("fixture", "large"):
        d = report[label]
        brief[label] = {
            "facts": d["facts"],
            "docs": d["docs"],
            "first_index_p50_p95": [d["first_index_build"]["summary"]["p50_ms"], d["first_index_build"]["summary"]["p95_ms"]],
            "first_index_rebuilt": sorted(set(d["first_index_build"]["rebuilt_docs"])),
            "hot_index_p50_p95": [d["hot_index"]["summary"]["p50_ms"], d["hot_index"]["summary"]["p95_ms"]],
            "hot_index_rebuilt": sorted(set(d["hot_index"]["rebuilt_docs"])),
            "hot_search_p50_p95": [d["hot_search"]["summary"]["p50_ms"], d["hot_search"]["summary"]["p95_ms"]],
            "edit_then_search_p50_p95": [d["edit_then_search"]["summary"]["p50_ms"], d["edit_then_search"]["summary"]["p95_ms"]],
            "edit_all_visible": d["edit_then_search"]["all_visible"],
            "edit_all_single_rebuild": d["edit_then_search"]["all_single_rebuild"],
        }
    panel = report["panel"]
    panel_brief = {} if panel.get("skipped") else {
        "expired_concurrent_spawns_min_max": [
            min(panel["cache_expired_concurrent_status"]["spawns_per_batch"]),
            max(panel["cache_expired_concurrent_status"]["spawns_per_batch"]),
        ],
        "cache_hit_max_spawns": max(panel["cache_hit_sequential"]["spawns_per_request"]),
        "vault_switch_wrong_stats": sum(panel["vault_switch"]["expired_switch"]["wrong_stats"]),
        "write_refresh_ok": sum(panel["write_after_refresh"]["refreshed"]),
        "failure_fail_spawns_min_max": [
            min(panel["failure_retry"]["fail_spawns"]),
            max(panel["failure_retry"]["fail_spawns"]),
        ],
        "failure_retry_ok": sum(panel["failure_retry"]["retry_ok"]),
    }
    print(json.dumps({"fixture": brief["fixture"], "large": brief["large"], "panel": panel_brief}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
