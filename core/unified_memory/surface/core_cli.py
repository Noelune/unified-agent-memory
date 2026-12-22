# -*- coding: utf-8 -*-
"""surface.core_cli — grammar for the P3 core verbs (validate / promote /
forget / queue / retry / maintain / adapters), mounted on the one ``memory``
parser by ``surface.cli.build_parser``.

Every verb here sets ``exit_contract=True``: its body returns the exit code
from the table in ``app/lifecycle/contract.py`` and ``surface.cli.main``
exits with it. Writes need ``--apply`` (``retry``: a key or ``--all-due
--yes``); the default of every verb is read-only.
"""
from __future__ import annotations

import argparse

from ..app.lifecycle.commands import (
    cmd_adapters,
    cmd_forget,
    cmd_maintain,
    cmd_promote,
    cmd_queue,
    cmd_retry,
    cmd_validate,
)

EXIT_CODES_HELP = (
    "exit codes: 0 ok/nothing_due, 1 failed, 2 usage, 3 untrusted (config/vault/queue), "
    "4 partial, 5 locked, 6 unavailable"
)


def _common(p: argparse.ArgumentParser, vault: bool = True) -> None:
    p.add_argument("--json", action="store_true", help="emit one JSON envelope on stdout")
    p.add_argument("--config", dest="sub_config", default=None, metavar="PATH",
                   help="config file (same as the global --config)")
    if vault:
        p.add_argument("--vault", default=None, help="vault path (overrides the config's vault)")
    p.set_defaults(exit_contract=True)


def _write_mode(p: argparse.ArgumentParser, what: str) -> None:
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help=f"preview {what}; write nothing (default)")
    mode.add_argument("--apply", action="store_true", help=f"{what} for real (lock + journal + atomic writes)")
    p.add_argument("--sync", action="append", metavar="ADAPTER",
                   help="post-commit adapter to run after a successful --apply (repeatable)")


def add_core_parsers(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("validate", help="read-only check of config, vault and core state",
                       epilog=EXIT_CODES_HELP)
    _common(p, vault=False)
    p.add_argument("--strict", action="store_true", help="warnings make the result partial (exit 4)")
    p.add_argument("--show-paths", action="store_true", help="print full config/vault paths")
    p.set_defaults(fn=cmd_validate)

    p = sub.add_parser("promote", help="promote inbox submissions (dry-run unless --apply)",
                       epilog=EXIT_CODES_HELP)
    _common(p)
    _write_mode(p, "promotion")
    p.set_defaults(fn=cmd_promote)

    p = sub.add_parser("forget", help="demote decayed facts to 记忆遗忘区 (dry-run unless --apply)",
                       epilog=EXIT_CODES_HELP)
    _common(p)
    _write_mode(p, "demotion")
    p.set_defaults(fn=cmd_forget)

    p = sub.add_parser("queue", help="read-only view of the retry queue and the queues it does not own",
                       epilog=EXIT_CODES_HELP)
    _common(p)
    p.set_defaults(fn=cmd_queue)

    p = sub.add_parser("retry", help="re-run one queue item, or every due one with --all-due --yes",
                       epilog=EXIT_CODES_HELP)
    _common(p)
    p.add_argument("key", nargs="?", default=None, help="idempotency key from `memory queue`")
    p.add_argument("--all-due", action="store_true", help="every retryable item whose backoff has passed")
    p.add_argument("--yes", action="store_true", help="confirm --all-due")
    p.set_defaults(fn=cmd_retry)

    p = sub.add_parser("maintain", help="archive-handoff / backfill / queue-digest / drift as separate jobs (check unless --apply)",
                       epilog=EXIT_CODES_HELP)
    _common(p)
    p.add_argument("job", choices=("archive-handoff", "archive-digest", "backfill", "queue-digest", "drift"))
    p.add_argument("--apply", action="store_true", help="run the job for real (default: read-only check)")
    p.add_argument("--limit", type=int, default=0, help="queue-digest/drift: max units (0 = job default)")
    p.set_defaults(fn=cmd_maintain)

    p = sub.add_parser("adapters", help="list optional adapters, or run a read-only one",
                       epilog=EXIT_CODES_HELP)
    _common(p)
    p.add_argument("action", choices=("list", "run"))
    p.add_argument("name", nargs="?", default=None, help="adapter name (for run)")
    p.set_defaults(fn=cmd_adapters)


def check_core_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Cross-flag rules argparse cannot express; exits 2 on violation."""
    if getattr(args, "sync", None) and not getattr(args, "apply", False):
        parser.error("--sync only runs after a successful --apply")
    if getattr(args, "fn", None) is cmd_adapters and args.action == "run" and not args.name:
        parser.error("adapters run needs an adapter name")
    sub_config = getattr(args, "sub_config", None)
    if sub_config and args.config and sub_config != args.config:
        parser.error("--config given twice with different values")
    if sub_config:
        args.config = sub_config
