# -*- coding: utf-8 -*-
"""Shared behaviour of the fake core entry points used by the launcher tests.

Driven by ``<vault>/../fake_mode.json`` (the launcher whitelists the child
environment, so files are the only control channel):

    {"promote": "ok" | "fail" | "crash" | "sleep" | "secret" | "nostamp",
     "forget":  same choices,
     "forget_due": bool,          # forget is due only when this is true
     "sleep": seconds,
     "check_raw": "<text>"}       # printed verbatim by ``catchup --check``

Stamps live in ``<vault>/../fake_stamps.json``; every job run is appended to
``fake_calls.log`` as ``"<job> <pid>"``; a sleeping job writes ``fake_<job>.pid``.
"""
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

JOBS = ("promote", "forget")


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def root_of(vault: str) -> Path:
    return Path(vault).parent


def mode(root: Path) -> dict:
    return _load(root / "fake_mode.json", {})


def due(root: Path) -> dict:
    stamps = _load(root / "fake_stamps.json", {})
    today = dt.date.today().isoformat()
    return {"promote": stamps.get("last_promote") != today,
            "forget": bool(mode(root).get("forget_due")) and stamps.get("last_forget") != today,
            "anchor": today, "last_promote": stamps.get("last_promote"),
            "last_forget": stamps.get("last_forget")}


def check(root: Path) -> int:
    raw = mode(root).get("check_raw")
    print(raw if raw is not None else json.dumps(due(root)))
    return 0


def run_job(root: Path, job: str) -> int:
    with open(root / "fake_calls.log", "a", encoding="utf-8") as fh:
        fh.write(f"{job} {os.getpid()}\n")
    settings = mode(root)
    behaviour = settings.get(job, "ok")
    if behaviour == "sleep":
        (root / f"fake_{job}.pid").write_text(str(os.getpid()), encoding="utf-8")
        time.sleep(float(settings.get("sleep", 60)))
    if behaviour == "crash":
        raise RuntimeError(f"fake {job} crashed")
    if behaviour == "secret":
        print("auth: Bearer abcdefghijklmnop123456 and api_key=sk-THISISAFAKEKEY1234567890")
        print("-----BEGIN OPENSSH PRIVATE KEY-----\nAAAAfake\n-----END OPENSSH PRIVATE KEY-----",
              file=sys.stderr)
    if behaviour == "fail":
        print(f"fake {job} failure", file=sys.stderr)
        return 1
    if behaviour != "nostamp":
        stamps_path = root / "fake_stamps.json"
        stamps = _load(stamps_path, {})
        stamps[f"last_{job}"] = dt.date.today().isoformat()
        stamps_path.write_text(json.dumps(stamps), encoding="utf-8")
    print(f"fake {job} done")
    return 0
