"""Shared task identities and the latest event or daily promotion pass."""
from __future__ import annotations

import json
from pathlib import Path

from ...domain.policy import NON_SUBMISSION_FILES
from ...infra import taskqueue
from ...infra.vault import atomic_write, submission_dir
from ..govern.snapshot import fingerprint_bytes, source_fingerprint


def stage_path(vault: Path, job: str) -> Path:
    return state_path(vault).with_name(job + '.json')


def stage(vault: Path, job: str, period: str) -> dict:
    try:
        saved = json.loads(stage_path(vault, job).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if not isinstance(saved, dict) or not isinstance(saved.get('period'), str):
        raise ValueError('invalid job progress')
    return saved if saved['period'] == period else {}


def checkpoint(vault: Path, job: str, period: str, **fields) -> None:
    atomic_write(stage_path(vault, job), json.dumps({'period': period, **fields}, sort_keys=True) + '\n')


def plan_version(plan: dict) -> str:
    return fingerprint_bytes(json.dumps([item['operation'] for item in plan['tasks']]).encode())


def state_path(vault: Path) -> Path:
    return taskqueue.state_dir() / ("progress-" + taskqueue.vault_tag(vault)) / "promote.json"


def task(vault: Path, stage: str, name: str, version: str, status: str) -> dict:
    target = fingerprint_bytes(name.encode())
    identity = [taskqueue.vault_tag(vault), stage, target, version]
    return {"operation": fingerprint_bytes(json.dumps(identity).encode()), "stage": stage,
            "object": target, "version": version, "status": status}


def _event_due(vault: Path, tasks: list[dict]) -> bool:
    try:
        previous = json.loads(state_path(vault).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return bool(tasks)
    if not isinstance(previous, dict) or previous.get("version") != 1 or not isinstance(previous.get("tasks"), list):
        raise ValueError("invalid promotion progress")
    if previous.get("status") in ("running", "failed"):
        return True
    held = {item.get("operation") for item in previous["tasks"]
            if isinstance(item, dict) and item.get("status") == "held" and isinstance(item.get("operation"), str)}
    return any(item["operation"] not in held for item in tasks)


def plan(vault: Path, day: str, *, daily: bool, routed: bool = False) -> dict | None:
    """Read only. A held version awaits evidence, not another same-day poll."""
    tasks = []
    for path in sorted(item for item in submission_dir(vault).iterdir() if item.match("*.md")):
        if path.name in NON_SUBMISSION_FILES or not path.is_file():
            continue
        version = source_fingerprint(vault, path.name)
        if not version:
            raise OSError("unreadable submission")
        tasks.append(task(vault, "promote", path.name, version, "pending"))
    if not daily and not routed and not _event_due(vault, tasks):
        return None
    return {"version": 1, "day": day, "trigger": "daily" if daily else "event",
            "status": "running", "tasks": tasks}


def save(vault: Path, progress: dict) -> None:
    """Called under the per-vault dispatch lock; never store names or source text."""
    atomic_write(state_path(vault), json.dumps(progress, sort_keys=True) + "\n")


def finish(vault: Path, progress: dict, outcome: dict, status: str) -> None:
    """Receipt versions come from review, not the earlier wake-up scan."""
    results = {name: "archived" for name in outcome["archived"] + outcome["new_version_held"]}
    results.update(dict.fromkeys(outcome["held_conflict"], "held"))
    results.update(dict.fromkeys(outcome.get('held_evidence', ()), 'held'))
    results.update(dict.fromkeys(outcome["archive_failed"], "failed"))
    receipts = [task(vault, "promote", name, outcome["source_fingerprints"][name], results.get(name, "changed"))
                for name in outcome["sources"]]
    save(vault, {**progress, "status": status if outcome["ran"] else "failed", "tasks": receipts})
