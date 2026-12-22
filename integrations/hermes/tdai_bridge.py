# -*- coding: utf-8 -*-
"""Send committed core promotions through the existing TDAI transport."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


def load_legacy(path: Path, name: str):
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def deliver(binding: dict, baseline: str) -> dict:
    core, vault = Path(binding["core"]), Path(binding["vault"])
    sys.path.insert(0, str(core))
    from unified_memory.domain.facts import active_fact_lines
    from unified_memory.infra.journal import journal_path
    from unified_memory.infra.vault import atomic_write

    legacy = load_legacy(Path(binding["legacy_promoter"]), "_p5_legacy_tdai")
    cron = load_legacy(Path(binding["legacy_cron"]), "_p5_legacy_keepalive")
    if not legacy.TDAI_GATEWAY_TOKEN or not cron.ensure_tdai_gateway():
        return {"ok": False, "error": "tdai-unavailable"}
    if not legacy.retry_pending_tdai().get("ok"):
        return {"ok": False, "error": "legacy-retry-failed"}
    cursor = Path(binding["config"]).parent.parent / "runtime/state/tdai-cursor.json"
    saved = json.loads(cursor.read_text(encoding="utf-8")) if cursor.exists() else {"seq": 0, "offset": 0}
    if set(saved) != {"seq", "offset"} or any(type(v) is not int or v < 0 for v in saved.values()):
        return {"ok": False, "error": "tdai-cursor-invalid"}
    journal = journal_path(vault)
    if not journal.exists():
        return {"ok": saved["seq"] == 0, "sent": 0}
    intents = {}
    sent = last_commit = 0
    for line in journal.read_bytes().splitlines(keepends=True):
        if not line.endswith(b"\n"):
            break
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if record.get("kind") == "intent":
            intents[record["seq"]] = record
            continue
        if record.get("kind") != "commit":
            continue
        seq = record["seq"]
        last_commit = max(last_commit, seq)
        if seq < saved["seq"] or record["at"] < baseline:
            continue
        intent = intents.get(record["intent_seq"])
        if intent is None:
            return {"ok": False, "error": "tdai-journal-intent-missing"}
        if intent.get("actor") != "promoter" or intent.get("reason") != "promote":
            continue
        facts = []
        for change in intent["changes"]:
            if change["op"] != "rewrite_doc":
                continue
            previous = set(active_fact_lines(change["before_text"]))
            facts.extend(dict.fromkeys(f for f in active_fact_lines(change["after_text"])
                                       if f not in previous and len(f) >= 12))
        offset = saved["offset"] if seq == saved["seq"] else 0
        for start in range(offset, len(facts), 50):
            batch = facts[start:start + 50]
            messages = [m for fact in batch for m in (
                {"role": "user", "content": f"[梦境晋升 {record['at'][:10]}] {fact[:500]}"},
                {"role": "assistant", "content": "已记录。"},
            )]
            _response, ok = legacy._tdai_post("/v2/conversation/add", {
                "session_id": "agent:hermes:dream-promoter", "messages": messages,
            })
            if not ok:
                return {"ok": False, "error": "tdai-delivery-failed", "sent": sent}
            atomic_write(cursor, json.dumps({"seq": seq, "offset": start + len(batch)}) + "\n")
            sent += len(batch)
    return {"ok": saved["seq"] <= last_commit, "sent": sent}


if __name__ == "__main__":
    try:
        result = deliver(json.loads(sys.argv[1]), sys.argv[2])
    except Exception as exc:
        result = {"ok": False, "error": type(exc).__name__}
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(0 if result["ok"] else 1)
