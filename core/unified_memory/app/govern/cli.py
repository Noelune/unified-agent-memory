# -*- coding: utf-8 -*-
"""cli — the `python -m unified_memory.promoter` entry point (B5.4 split).

Argparse and dispatch only: every branch calls one function from review /
promote / decide / queue, or hands a JobSpec to infra.schedule. Keeping the
parser here means importing the promotion logic no longer costs an argparse
grammar, and `unified_memory.promoter` can stay a pure re-export shim.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ...domain.policy import PENDING_FILE
from ...infra import schedule as schedule_mod
from ...infra.config import ConfigError, resolve_vault, use_config
from ...infra.console import ensure_utf8_console
from ...infra.vault import situation_dir
from ..maintain.repair import repair_existing
from .decide import adjudicate
from .promote import apply_pending, auto_promote
from .review import review, write_pending_list


def register_cron(vault: Path) -> None:
    """Install the daily promotion job (Windows Task Scheduler or crontab).

    The platform dialogue lives in infra.schedule: this function only says what
    the job is. See ``infra/schedule.JobSpec`` for the fields.
    """
    schedule_mod.register_job(
        schedule_mod.JobSpec(
            job="promote",
            module="unified_memory.promoter",
            flags=("--auto",),
            script_dir=situation_dir(vault).parent,
            script_name="promote_daily.bat",
            log_name="promote.log",
            windows_task="UnifiedMemoryPromote",
            windows_when=("DAILY", "/ST", "03:00"),
            cron_expr="0 3 * * *",
            banner="# unified-agent-memory daily promotion (added by promoter --cron)",
            windows_desc="daily promotion at 03:00",
            posix_desc="daily promotion at 03:00",
        ),
        vault,
    )


def main(argv: list[str] | None = None) -> None:
    ensure_utf8_console()
    parser = argparse.ArgumentParser(prog="promoter", description="unified memory promoter (sole promotion entry point)")
    parser.add_argument("--vault", default=None, help="vault path (default: config/env)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--review", action="store_true", help="build the pending list only (default)")
    group.add_argument("--apply", action="store_true", help="execute the pending list")
    group.add_argument("--auto", action="store_true", help="review + apply in one step (explicit opt-in)")
    group.add_argument("--cron", action="store_true", help="register a daily schedule")
    group.add_argument("--adjudicate", action="store_true", help="interactive conflict resolution")
    group.add_argument('--repair-existing', action='store_true', help='remove exact compatible duplicates with backup')
    parser.add_argument('--templates', action='store_true', help='also trim placeholders during explicit repair')
    parser.add_argument("--dry-run", action="store_true", help="with --review (default) or --repair-existing: preview only, write nothing")
    parser.add_argument("--config", default=None, help="config file (overrides UNIFIED_MEMORY_CONFIG and ~/.unified-memory.yaml)")
    args = parser.parse_args(argv)

    try:
        if args.config:
            use_config(args.config)
        vault = Path(args.vault) if args.vault else resolve_vault()
    except ConfigError as exc:
        print(f"promoter: {exc.code}: {exc}", file=sys.stderr)
        raise SystemExit(3) from None
    if args.templates and not args.repair_existing:
        parser.error('--templates requires --repair-existing')
    if args.dry_run and (args.apply or args.auto):
        parser.error("--dry-run cannot be combined with --apply/--auto")
    if args.adjudicate:
        adjudicate(vault)
        return
    if args.cron:
        register_cron(vault)
        return
    if args.repair_existing:
        report = repair_existing(vault, dry_run=args.dry_run, templates=args.templates)
        if report.get('status') == 'pending-recovery':
            raise SystemExit(1)
        return
    if args.apply:
        apply_pending(vault)
        return
    if args.auto:
        auto_promote(vault)
        return
    # default: --review
    if args.dry_run:
        review(vault, dry_run=True)
        print("dry-run: nothing written (no pending list, conflict queue or index)")
        return
    result = review(vault)
    write_pending_list(vault, result)
    pending_file = situation_dir(vault) / PENDING_FILE
    print(f"pending list written to {pending_file}")
