# -*- coding: utf-8 -*-
"""Report contract for a P1-wired Hermes dream-promoter cron (undeployed).

Mirrors the step order of Hermes ``dream_memory_promoter_cron.py`` -- gateway
probe, OpenClaw pull, promoter with the real default arguments, ack, publish,
``--repair-existing``, Monday forgetting -- with every external step
injectable.  Differences from the original wrapper, by design:

* ``[SILENT]`` only when the run was truly idle: nothing promoted, nothing
  new, no conflict, no hygiene change, nothing pulled, and no diagnostic
  (parse failure, missing/ambiguous pending source, archive failure, handoff
  failure, sync/pull/publish/repair failure).
* a promoter exit that is non-zero, or a zero exit whose stdout is not a JSON
  object with ``ok: true``, is a failure with a non-zero wrapper exit code.
* system failures (retried automatically) and items waiting for the user
  (fact conflicts) are reported separately; retries are never presented as
  user decisions.
* the report never prints fact text, absolute paths or credentials: sources
  are shown by file name, stderr only by exception type.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import unclassified_handoff as handoff

PROMOTER_ARGS = ["--days", "2"]
REPAIR_ARGS = ["--repair-existing"]
PromoterCall = Callable[[list[str], int], "tuple[int, str, str]"]


def _ok(**extra) -> Callable[[], dict]:
    return lambda: {"ok": True, **extra}


@dataclass
class CronSteps:
    run_promoter: PromoterCall
    ensure_gateway: Callable[[], bool] = lambda: True
    pull: Callable[[], dict] = field(default_factory=lambda: _ok(pulled=[]))
    ack: Callable[[], dict] = field(default_factory=lambda: _ok(archived=0))
    publish: Callable[[], dict] = field(default_factory=lambda: _ok(files=0))
    forget: Callable[[], dict] = field(default_factory=lambda: _ok(moved_rows=0, tagged_rows=0))
    today: Callable[[], _dt.date] = _dt.date.today


def subprocess_promoter(python: str, script: Path, env: dict, cwd: Path) -> PromoterCall:
    """Run the promoter as a child process, exactly as the cron does."""
    def call(args: list[str], timeout: int) -> tuple[int, str, str]:
        proc = subprocess.run(
            [python, str(script), *args], capture_output=True, text=True,
            encoding="utf-8", timeout=timeout, env=env, cwd=str(cwd),
        )
        return proc.returncode, proc.stdout, proc.stderr
    return call


_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\|/)(?:[^\s\"'<>|]*[\\/])+([^\s\"'<>|\\/]+)")
_SECRET_RE = re.compile(
    r"(?i)(?:api[_-]?key|token|password|secret)\s*[:=]\s*\S+|sk-[A-Za-z0-9_\-]{12,}|[A-Fa-f0-9]{32,}"
)


def sanitize(text: str, limit: int = 160) -> str:
    """Strip absolute paths to their last component and mask credentials."""
    out = _PATH_RE.sub(lambda m: m.group(1), str(text or ""))
    out = _SECRET_RE.sub("<redacted>", out)
    return out[:limit]


def _exception_type(stderr: str) -> str:
    for line in reversed((stderr or "").strip().splitlines()):
        match = re.match(r"^([A-Za-z_][\w.]*(?:Error|Exception|Interrupt|Exit))\b", line.strip())
        if match:
            return match.group(1)
    return "unknown" if (stderr or "").strip() else "none"


def _parse(stdout: str) -> tuple[dict | None, str]:
    try:
        data = json.loads(stdout or "")
    except ValueError:
        return None, "promoter stdout is not JSON"
    if not isinstance(data, dict):
        return None, "promoter stdout is not a JSON object"
    return data, ""


def _names(values) -> list[str]:
    return sorted(Path(str(v)).name for v in values or [])


def _safe_call(step: Callable[[], dict]) -> dict:
    try:
        result = step()
    except Exception as exc:  # noqa: BLE001 — an auxiliary step never aborts the report
        return {"ok": False, "error": type(exc).__name__}
    return result if isinstance(result, dict) else {"ok": False, "error": "non-dict result"}


def system_issues(data: dict) -> list[str]:
    """Automatically retried problems worth a log line (never user decisions)."""
    issues: list[str] = []
    for key, detail in sorted((data.get("pending_daily_parse_failed") or {}).items()):
        issues.append(f"daily 解析失败，保留待重试：{key}（{sanitize(detail, 60)}）")
    for key in data.get("pending_daily_unreadable") or []:
        issues.append(f"daily 读取失败，保留待重试：{key}")
    for key in data.get("pending_daily_missing") or []:
        issues.append(f"pending daily 文件不存在，保留条目，下轮自动复查：{key}")
    for key in data.get("pending_daily_ambiguous") or []:
        issues.append(f"pending daily 与同名文件指纹不符，未替代读取：{key}")
    for name in _names(data.get("archive_failed_sources")):
        issues.append(f"提交归档失败，源文件保留待重试：{name}")
    for name in data.get("submission_parse_failed") or []:
        issues.append(f"提交解析失败，源文件保留：{Path(name).name}")
    failures = (data.get("handoff") or {}).get("failures") or []
    if failures:
        issues.append(f"未归类交接失败 {len(failures)} 条，源保留待重试")
    sync = data.get("tdai_sync") or {}
    if sync and sync.get("ok") is False:
        issues.append(f"TDAI 同步失败：{sanitize(sync.get('error') or '', 80)}")
    return issues


def run_cron(steps: CronSteps) -> tuple[int, list[str]]:
    """Run one cron cycle; returns ``(exit_code, report_lines)``."""
    lines: list[str] = []
    steps.ensure_gateway()
    pull = _safe_call(steps.pull)
    rc, stdout, stderr = steps.run_promoter(PROMOTER_ARGS, 280)
    data, parse_error = _parse(stdout)
    if rc != 0 or parse_error or not data.get("ok"):
        lines.append("🌙 梦境记忆晋升失败")
        lines.append(f"exit={rc}")
        if data and data.get("state_error"):
            lines.append(
                f"state 预检失败：{sanitize(data['state_error'], 80)}；"
                "state 文件未改动，未执行 digest/晋升，下轮自动复检"
            )
        if parse_error:
            lines.append(parse_error)
        lines.append(f"stderr: {_exception_type(stderr)}")
        if pull.get("ok") is False:
            lines.append(f"⚠️ OpenClaw 拉取失败：{sanitize(pull.get('error') or '', 80)}")
        return (rc if rc != 0 else 1), lines

    pulled = pull.get("pulled") or []
    ack = _safe_call(steps.ack) if pulled else {"ok": True, "archived": 0, "skipped": True}
    publish = _safe_call(steps.publish)
    hy, repair_issue = None, ""
    try:
        hrc, hout, herr = steps.run_promoter(REPAIR_ARGS, 180)
        hy, hparse = _parse(hout)
        if hrc != 0 or hparse:
            hy, repair_issue = None, f"记忆整理步骤失败 exit={hrc}（{_exception_type(herr)}）"
    except Exception as exc:  # noqa: BLE001
        repair_issue = f"记忆整理步骤失败（{type(exc).__name__}）"

    issues = system_issues(data)
    for name, result in (("OpenClaw 拉取", pull), ("OpenClaw 归档确认", ack), ("OpenClaw 快照下发", publish)):
        if result.get("ok") is False:
            issues.append(f"{name}失败：{sanitize(result.get('error') or '', 80)}")
    if repair_issue:
        issues.append(repair_issue)
    forget = None
    if steps.today().weekday() == 0:
        forget = _safe_call(steps.forget)
        if forget.get("ok") is False:
            issues.append(f"记忆遗忘步骤失败：{sanitize(forget.get('error') or '', 80)}")

    conflicts = data.get("conflicts") or []
    added = int(data.get("added_items") or 0)
    new_cand = int(data.get("candidates_new") or 0)
    hy_changed = int((hy or {}).get("changed_count") or 0)
    handed_off = int((data.get("handoff") or {}).get("handed_off") or 0)
    held = len(data.get("held_event_ids") or [])
    forgot = forget and (forget.get("moved_rows") or forget.get("tagged_rows"))
    if not handoff.report_required(
        added=added, new_candidates=new_cand, hygiene_changed=hy_changed,
        conflicts=len(conflicts), pulled=bool(pulled), unclassified=handed_off,
        handoff_held=held, failures=len(issues),
    ) and not forgot:
        return 0, ["[SILENT]"]

    lines.append(f"🌙 梦境记忆晋升报告 {_dt.datetime.now().strftime('%Y-%m-%d %H:%M')}")
    if conflicts:
        notes = sorted({Path(str(cf.get("target_rel", "")).replace("\\", "/")).name for cf in conflicts})
        lines.append(f"⚠️ 保留原值待复核的事实冲突：{len(conflicts)} 条（所在：{'、'.join(notes)}；详见 事实冲突待裁决.md）")
    if added or new_cand:
        lines.append(f"✅ 本次处理候选 {new_cand} 条，新增 {added} 条 → {data.get('changed_count', 0)} 篇笔记；"
                     f"归档提交 {data.get('submissions_archived', 0)} 个")
    if handed_off:
        lines.append(f"ℹ️ 未归类事实交接 {handed_off} 条 → 情境信息/未归类事实.md")
    pending = data.get("pending_daily_sources") or []
    if pending:
        lines.append(f"⏳ 待重试/延后的 daily 来源 {len(pending)} 个（自动重试，非待裁决）")
    if issues:
        lines.append("🛠 系统问题（自动重试或保留现场，不是待裁决项）：")
        lines.extend(f"   - {issue}" for issue in issues)
    if pulled:
        lines.append(f"📥 OpenClaw outbox：拉取 {len(pulled)} 个文件，远端归档 {ack.get('archived', 0)} 个")
    if hy_changed:
        backup = Path(str((hy or {}).get("backup_root") or "")).name
        lines.append(f"🗂 记忆整理：清理 {(hy or {}).get('removed_items', 0)} 条（{hy_changed} 篇；备份目录 {backup}）")
    if forgot:
        lines.append(f"🧹 记忆遗忘：降级 {forget.get('moved_rows', 0)} 条，标记 {forget.get('tagged_rows', 0)} 行")
    return 0, lines
