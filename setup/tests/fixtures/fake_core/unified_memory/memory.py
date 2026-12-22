# -*- coding: utf-8 -*-
"""Fake ``memory maintain`` entry for P5 scheduler tests (no real writes)."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from unified_memory import _fake


def _vault(argv):
    for i, arg in enumerate(argv):
        if arg == "--vault" and i + 1 < len(argv):
            return Path(argv[i + 1])
    return Path(".")


def _job(argv):
    if "maintain" in argv:
        i = argv.index("maintain")
        if i + 1 < len(argv):
            return argv[i + 1]
    return "unknown"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    vault = _vault(argv)
    job = _job(argv)
    root = vault.parent
    with open(root / "fake_calls.log", "a", encoding="utf-8") as fh:
        fh.write(f"maintain:{job} {os.getpid()}\n")
    mode = _fake.mode(root).get("maintain_" + job.replace("-", "_"), "ok")
    if mode == "sleep":
        (root / f"fake_maintain_{job}.pid").write_text(str(os.getpid()), encoding="utf-8")
        time.sleep(float(_fake.mode(root).get("sleep", 60)))
    if mode == "crash":
        raise RuntimeError(f"fake maintain {job} crashed")
    if mode == "fail":
        print(json.dumps({"ok": False, "command": f"maintain {job}", "status": "failed",
                          "exit_code": 1, "data": {}, "errors": [{"type": "RuntimeError",
                          "message": "fake failure"}]}, ensure_ascii=False))
        return 1
    if mode == "unavailable":
        print(json.dumps({"ok": False, "command": f"maintain {job}", "status": "unavailable",
                          "exit_code": 6, "data": {"reason": "fake unavailable"},
                          "errors": []}, ensure_ascii=False))
        return 6
    print(json.dumps({"ok": True, "command": f"maintain {job}", "status": "ok",
                      "exit_code": 0, "data": {}, "errors": []}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
