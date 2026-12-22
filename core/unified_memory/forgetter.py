# -*- coding: utf-8 -*-
"""forgetter — memory decay entry point (optional, conservative, reversible).

The scoring and demotion engine lives in ``app/govern/forget.py`` (moved in
P3 so the core CLI can reach it from the app layer); every name it defines is
re-exported here, so ``forgetter.demote`` / ``forgetter.memory_score`` /
``forgetter.FORGET_THRESHOLD`` keep working. This module keeps the cron
registration and the historical argparse entry.

Usage:
    python -m unified_memory.forgetter [--dry-run]
    python -m unified_memory.forgetter --apply [--config PATH]
    python -m unified_memory.forgetter --cron     (register a weekly schedule)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .infra.console import ensure_utf8_console

from .app.govern.forget import (  # noqa: F401  (re-exported surface)
    DECAY_LAMBDA,
    DURABLE_FLOOR,
    FORGET_THRESHOLD,
    MAX_REINFORCEMENT,
    MIN_AGE_DAYS,
    PROTECTED_RE,
    USAGE_RE,
    _days_since,
    _forget_candidates,
    _index_stats,
    demote,
    forget_outcome,
    memory_score,
    parse_line,
    plan_forget,
)
from .infra import schedule as schedule_mod
from .infra.config import ConfigError, resolve_vault, use_config
from .infra.vault import forget_dir


def register_cron(vault: Path) -> None:
    """Install the weekly forget job (Windows Task Scheduler or crontab).

    The platform dialogue lives in infra.schedule: this function only says what
    the job is. See ``infra/schedule.JobSpec`` for the fields.
    """
    schedule_mod.register_job(
        schedule_mod.JobSpec(
            job="forget",
            module="unified_memory.forgetter",
            flags=("--apply",),
            script_dir=forget_dir(vault).parent,
            script_name="forget_weekly.bat",
            log_name="forget_weekly.log",
            windows_task="UnifiedMemoryForget",
            windows_when=("WEEKLY", "/D", "MON", "/ST", "04:00"),
            cron_expr="0 4 * * 1",
            banner="# unified-agent-memory weekly forgetting (added by forgetter --cron)",
            windows_desc="weekly reversible forget run (Mon 04:00)",
            posix_desc="weekly forgetting (Mon 04:00)",
        ),
        vault,
    )


def main(argv: list[str] | None = None) -> None:
    ensure_utf8_console()
    parser = argparse.ArgumentParser(prog="forgetter", description="memory decay (optional)")
    parser.add_argument("--vault", default=None)
    parser.add_argument("--config", default=None, help="config file (overrides UNIFIED_MEMORY_CONFIG and ~/.unified-memory.yaml)")
    parser.add_argument("--dry-run", action="store_true", help="list candidates without moving (default)")
    parser.add_argument("--apply", action="store_true", help="actually demote candidates")
    parser.add_argument("--cron", action="store_true", help="register a weekly schedule")
    args = parser.parse_args(argv)
    try:
        if args.config:
            use_config(args.config)
        vault = Path(args.vault) if args.vault else resolve_vault()
    except ConfigError as exc:
        print(f"forgetter: {exc.code}: {exc}", file=sys.stderr)
        raise SystemExit(3) from None
    if args.cron:
        register_cron(vault)
        return
    demote(vault, dry_run=not args.apply)


if __name__ == "__main__":
    main()
