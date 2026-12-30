# -*- coding: utf-8 -*-
"""app.maintain.commands — doctor / gc / drift bodies.

Moved verbatim from memory.py (batch B5). The legacy ``health`` and ``drift``
imports are recorded in test_architecture's layers whitelist (their own
migration into app/maintain is the follow-up move).
"""
from __future__ import annotations

import sys
from argparse import Namespace
from pathlib import Path

from . import backfill as backfill_mod
from . import conflict_scan as conflict_scan_mod
from . import dispatch, recovery
from . import drift as drift_mod
from . import drift_verify as drift_verify_mod
from . import health as health_mod
from ...infra.config import resolve_vault
from ...infra.console import emit_json
from ...infra.vault import ensure_vault


def _doctor_report(vault: Path) -> dict:
    """Run doctor, mapping any failure to an error report (never raises)."""
    try:
        return health_mod.doctor(vault)
    except Exception as exc:  # noqa: BLE001 — doctor must report, not crash
        code = "vault-missing" if isinstance(exc, RuntimeError) else "doctor-failed"
        hint = (
            "Run `memory init --vault <path>` or fix ~/.unified-memory.yaml."
            if code == "vault-missing"
            else "Check the index database before considering repairs."
        )
        return {
            "ok": False,
            "vault": str(vault),
            "issues": [
                {
                    "severity": "error",
                    "code": code,
                    "message": str(exc),
                    "hint": hint,
                }
            ],
        }


def _print_doctor(report: dict) -> None:
    """The human doctor panel (JSON mode bypasses this)."""
    if "index" in report:
        idx = report["index"]
        print(
            f"index: {idx['memories']} memories ({idx['active']} active, "
            f"{idx['superseded']} superseded), {idx['vectors']} vectors, "
            f"{idx['bytes'] / 1e6:.1f} MB, "
            f"journal={idx['journalMode']}"
        )
        print(
            f"inbox: {report['inbox']['count']} file(s)"
            + (
                f" (oldest {report['inbox']['oldestDays']}d)"
                if report["inbox"].get("oldestDays") is not None
                else ""
            )
        )
        duplicates = report['canonical']['duplicateLines']
        print(
            f"canonical: {report['canonical']['files']} note(s), "
            f"{len(duplicates) if duplicates is not None else 'unknown'} duplicate line(s), "
            f"{len(report['canonical']['conflictCopies'])} conflict copy/copies"
        )
        print(f"conflicts: {report['conflicts']['count']}")
        ratio = report['embeddings']['coverage']
        coverage = 'unknown' if ratio is None else f'{ratio:.2%}'
        print(
            f"embeddings: {coverage} coverage "
            f"(configured={report['embeddings']['configured']})"
            + (f" — {report['embeddings']['reason']}; fallback={report['embeddings']['fallback']}"
               if report['embeddings'].get('reason') else "")
        )
    issues = report.get("issues", [])
    if issues:
        print("issues:")
        for issue in issues:
            print(f"  [{issue['severity']}] {issue['code']}: {issue['message']}")
            if issue.get("hint"):
                print(f"           -> {issue['hint']}")
    else:
        print("no issues found")


def cmd_backfill_ids(args: Namespace) -> None:
    """Assign permanent block ids to fact lines missing one (Claim Ledger, batch D)."""
    vault = Path(args.vault) if getattr(args, "vault", None) else resolve_vault()
    report = backfill_mod.run_backfill(vault, dry_run=getattr(args, "dry_run", False))
    if getattr(args, "json", False):
        emit_json("backfill-ids", report)
        return
    scope = "dry-run" if report["dry_run"] else "applied"
    print(f"backfill-ids: {report['lines']} line(s) in {report['docs']} note(s) [{scope}]")


def cmd_recover(args: Namespace) -> None:
    try:
        report = recovery.recover(resolve_vault(), args.operation, confirm=args.confirm)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        report = {'status': 'unavailable'}
    if args.json:
        emit_json('recover', report)
    else:
        print('recover: ' + report['status'])
        for target in report.get('targets', []):
            print(f'  {target}')
    if report['status'] in ('unavailable', 'conflict') or (args.confirm and report['status'] == 'pending-recovery'):
        raise SystemExit(1)


def cmd_doctor(args: Namespace) -> None:
    """Health report over vault, index and lifecycle queues.

    Does not write canonical notes; refreshes the derived index and ledger.
    """
    vault = resolve_vault()
    cached = getattr(args, "snapshot", False)
    report = dispatch.snapshot(vault) if cached else _doctor_report(vault)
    if report is None:
        if getattr(args, "json", False):
            emit_json("doctor", {"ok": False, "available": False})
        else:
            print("no background report available")
        sys.exit(1)
    if getattr(args, "json", False):
        emit_json("doctor", report)
    elif cached:
        print(f"background check: {report['checkedAt']}")
        _print_doctor({"issues": report["issues"]})
    else:
        _print_doctor(report)
    has_error = any(issue.get("severity") == "error" for issue in report.get("issues", []))
    has_warning = any(issue.get("severity") == "warn" for issue in report.get("issues", []))
    if has_error or (getattr(args, "strict", False) and has_warning):
        sys.exit(1)


def cmd_gc(args: Namespace) -> None:
    report = health_mod.gc(resolve_vault(), apply=args.apply, older_than_days=args.older_than,
                           vacuum=not args.no_vacuum, prune_orphans=not args.keep_orphans,
                           plan=getattr(args, 'plan', None), vacuum_only=getattr(args, 'vacuum_only', False))
    if args.json:
        emit_json('gc', report)
    else:
        print(f"gc: {report['status']}")
        print(f"orphan indexes retained: {len(report['orphanIndexes'])}")
        for key in ('planned', 'changed', 'retained', 'failed', 'vacuumed', 'plan', 'operation'):
            if key in report:
                print(f'{key}: {report[key]}')
    if report['failed']:
        raise SystemExit(1)


def cmd_drift(args: Namespace) -> None:
    """Detect code-memory drift."""
    # drift now lives at app/maintain/drift.py (three levels below
    # unified_memory), so the repo-root walk grew by two: parents[4] is the
    # checkout root that holds driftrc.yaml and vault-template/.
    repo_root = Path(drift_mod.__file__).resolve().parents[4]
    vault_path = Path(args.vault).resolve() if args.vault else None
    if args.template:
        vault_path = repo_root / "vault-template" / "50-Agent-Context"
    detector = drift_mod.DriftDetector(repo_root=repo_root, vault_path=vault_path)
    # `python -m unified_memory.drift` has always translated these two failures
    # into one actionable line; this subcommand let them escape as tracebacks.
    # An installed package is exactly where they happen: npm's `files` list can
    # omit driftrc.yaml, and PyYAML is not a runtime dependency of the plugin.
    try:
        report = detector.run()
    except FileNotFoundError as exc:
        raise SystemExit(
            f"drift: {exc}\n"
            "There is no drift contract to compare against. driftrc.yaml ships "
            "with the package, so this means the install is incomplete (or you "
            "are running from a partial checkout) — reinstall the plugin, or run "
            "drift from the source repository."
        )
    except ModuleNotFoundError as exc:
        if exc.name != "yaml":
            raise
        raise SystemExit(
            "drift: driftrc.yaml is parsed with PyYAML, which is not installed in "
            f"this interpreter ({sys.executable}). Run `pip install pyyaml`, or set "
            "UNIFIED_MEMORY_PYTHON to one that has it."
        )
    report.print()
    if report.has_errors:
        sys.exit(1)
    if args.strict and report.has_warnings:
        sys.exit(1)


def cmd_scan_conflicts(args: Namespace) -> None:
    """Re-scan stored facts for contradictions; read-only unless --apply."""
    vault = Path(args.vault) if getattr(args, "vault", None) else resolve_vault()
    report = conflict_scan_mod.scan_conflicts(
        vault, dry_run=not getattr(args, "apply", False)
    )
    if getattr(args, "json", False):
        emit_json("scan-conflicts", report)
        return
    mode = "dry-run" if report["dryRun"] else "applied"
    print(
        f"scan-conflicts: {mode}, {len(report['hits'])} hit(s), "
        f"{report['candidatePairs']} pair(s) over {report['groups']} subject "
        f"group(s) in {report['elapsedMs']} ms"
    )
    for hit in report["hits"]:
        other = hit["crossDoc"] or hit["doc"]
        print(f"  - {hit['doc']}: {hit['new']}  <->  {other}: {hit['old']}")
    for warning in report["warnings"]:
        print(f"  ! {warning}")
    if not report["dryRun"]:
        print(f"  {report['newConflicts']} new conflict(s) queued")


def cmd_verify_drift(args: Namespace) -> None:
    """Re-check provenance-carrying facts against their source archives (3B)."""
    vault = resolve_vault()
    ensure_vault(vault)
    report = drift_verify_mod.verify_drift(
        vault, apply=getattr(args, "apply", False), limit=getattr(args, "limit", 0)
    )
    if getattr(args, "json", False):
        emit_json("verify-drift", report)
        return
    mode = "applied" if report["dryRun"] is False else "dry-run (re-run with --apply to enqueue)"
    print(f"verify-drift: {mode}")
    print(
        f"checked {report['checked']} provenance fact(s): prefiltered {report['prefiltered']}, "
        f"llm {report['llmChecked']}, supported {report['supported']}, "
        f"unsupported {report['unsupported']}, undecidable {report['undecidable']}"
    )
    for reason in report["skipped"]:
        print(f"  skipped: {reason}")
    for entry in report["candidates"]:
        print(f"  candidate: {entry['doc']}: {entry['fact'][:60]}  (sim {entry['similarity']}, {entry['verdict']})")
    if report["enqueued"]:
        print(f"  {report['enqueued']} candidate(s) queued (source: {drift_verify_mod.DRIFT_SOURCE})")
