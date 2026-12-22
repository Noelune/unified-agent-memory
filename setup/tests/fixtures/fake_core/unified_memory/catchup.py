# -*- coding: utf-8 -*-
"""Fake ``python -m unified_memory.catchup`` (see ``_fake.py`` for the controls).

``--check --json`` prints the due report.  Without ``--check`` it runs every
due job in one process, like core's ``catchup.run``, and exits 1 if any failed.
"""
import argparse
import json
import sys

from unified_memory import _fake


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vault")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    root = _fake.root_of(args.vault)
    if args.check:
        return _fake.check(root)
    report = _fake.due(root)
    jobs = {}
    for job in _fake.JOBS:
        if report[job]:
            code = _fake.run_job(root, job)
            jobs[job] = {"status": "ran" if code == 0 else "failed"}
        else:
            jobs[job] = {"status": "skipped"}
    print(json.dumps({**report, "jobs": jobs, "drift": {"status": "skipped"}}))
    return 1 if any(rec["status"] == "failed" for rec in jobs.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
