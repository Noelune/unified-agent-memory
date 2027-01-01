# -*- coding: utf-8 -*-
"""report — the human text for promotion outcomes (moved out of promote.py, P3).

``promote.py`` sat at its file budget; these printers only render the outcome
dicts that ``_apply_snapshot`` and ``auto_promote_outcome`` return, so they
moved here unchanged and promote.py stays the logic.
"""
from __future__ import annotations

from ...domain.policy import CONFLICT_FILE


def _print_recovered(recovered: list[dict], indent: str) -> None:
    for rec in recovered:
        action = rec.get("action")
        if action == "archived":
            note = " (new version kept for re-review)" if rec.get("new_version") else ""
            print(f"{indent}recovered archive: {rec.get('name')}{note}")
        elif action == "restored":
            print(f"{indent}recovered claim returned to inbox: {rec.get('name')}")
        elif action in ("partial", "failed"):
            print(f"{indent}recovery {action}: {rec.get('name')} {rec.get('detail', '')}".rstrip())


def print_apply_outcome(outcome: dict) -> None:
    _print_recovered(outcome.get("recovered", []), "")
    if outcome["rejected"]:
        if outcome["invalid"]:
            print("pending list has no verifiable source fingerprint — re-review the inbox before applying")
        else:
            print("pending list is stale — sources changed or are missing; re-review the inbox before applying")
        for name in outcome["stale"]:
            print(f"  re-review needed: {name}")
        for name in outcome["changed_held"]:
            print(f"  kept in inbox (changed during apply — re-review): {name}")
        return
    if outcome["empty"]:
        print("pending list is empty — nothing to apply")
        return
    print(f"applied {outcome['promoted']} fact(s) to canonical notes")
    for line in outcome["lines"]:
        print(f"  + {line[:100]}")
    if outcome["archived"]:
        print("archived to 已处理/: " + ", ".join(outcome["archived"]))
    else:
        print("archived 0 source(s) to 已处理/")
    if outcome["zero_changes"]:
        print("no new changes — snapshot is valid and up to date")
    for name in outcome["held_conflict"]:
        print(f"  kept in inbox (pending conflict): {name}")
    for name in outcome["stale"]:
        print(f"  kept in inbox (changed since review — re-review): {name}")
    for name in outcome["changed_held"]:
        print(f"  kept in inbox (changed during apply — re-review): {name}")
    for name in outcome.get("new_version_held", []):
        print(f"  kept in inbox (new version — re-review): {name}")
    for name in outcome.get("archive_failed", []):
        print(f"  archive failed — returned to inbox for retry: {name}")


def print_conflict_warning(outcome: dict) -> None:
    if outcome["conflicts"]:
        print(f"warning: {outcome['conflicts']} conflict(s) queued to {CONFLICT_FILE} (automatic review; original retained)")


def print_auto_outcome(outcome: dict) -> None:
    print(
        f"auto-promoted {len(outcome['promoted'])} fact(s) "
        f"({outcome['duplicates']} duplicate(s) skipped)"
    )
    for line in outcome["promoted"]:
        print(f"  + {line[:100]}")
    _print_recovered(outcome["recovered"], "  ")
    if outcome["archived"]:
        print("  archived to 已处理/: " + ", ".join(outcome["archived"]))
    for name in outcome["held_conflict"]:
        print(f"  kept in inbox (pending conflict): {name}")
    for name in outcome["changed"]:
        print(f"  kept in inbox (changed since review — re-review): {name}")
    for name in outcome["new_version_held"]:
        print(f"  kept in inbox (new version — re-review): {name}")
    for name in outcome["archive_failed"]:
        print(f"  archive failed — returned to inbox for retry: {name}")
