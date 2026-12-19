# -*- coding: utf-8 -*-
"""unified-agent-memory setup — one-command initialization.

    python setup/setup.py init --vault <path>   create vault + config + agent files
    python setup/setup.py init --vault <path> --no-config --no-hooks   sandbox init (leave defaults/hooks untouched)
    python setup/setup.py deploy preview --home <agent-home>   preview safe prompt deployment
    python setup/setup.py deploy apply --home <agent-home>     apply with backup and rollback
    python setup/setup.py cron [--vault <path>] register BOTH lifecycle jobs:
                                       daily promotion (03:00) and weekly
                                       forgetting (Mon 04:00)
    python setup/setup.py selfcheck             verify the deployment

The core is dependency-free; install it once with:
    pip install -e ./core        (from this repository)
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))

from deploy import main as deploy_main
from unified_memory import forgetter, memory as mem_mod  # noqa: E402
from unified_memory import promoter  # noqa: E402
from unified_memory.domain.policy import NON_SUBMISSION_FILES  # noqa: E402
from unified_memory.infra.config import resolve_vault
from unified_memory.infra.vault import canonical_dir  # noqa: E402

HOOK_SCRIPT_REL = "integrations/hooks/memory_hook.py"


EVENT_ACTIONS = {
    "SessionStart": "session-start",
    "UserPromptSubmit": "prompt-submit",
    "SessionEnd": "session-end",
}
_PYTHON_BASENAMES = {
    "python", "python3", "py", "python.exe", "python3.exe", "py.exe", "pythonw", "pythonw.exe",
}


def _claude_dir() -> Path:
    """Claude config directory: explicit arg > CLAUDE_CONFIG_DIR > ~/.claude."""
    raw = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".claude"


def _norm_path(value: object, *, casefold: bool | None = None) -> str:
    """Normalise a hook path; case folding is only for Windows semantics."""
    text = str(value or "").replace("\\", "/").rstrip("/")
    if casefold is None:
        casefold = os.name == "nt"
    return text.lower() if casefold else text


def _script_identity(value: object) -> bool:
    """Whether an argv value ends with our hook script's relative path."""
    return _norm_path(value).endswith("/" + _norm_path(HOOK_SCRIPT_REL))


def _resolve_hook_python() -> str:
    """The verified interpreter running this installer, else a PATH fallback."""
    exe = sys.executable or ""
    if exe and Path(exe).is_file():
        return exe
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found and ".windowsapps" not in found.lower():
            return found
    return "python"


def _hook_action(entry: dict) -> str:
    """The single event subcommand in args[1:], or "" when absent/ambiguous."""
    args = entry.get("args") if isinstance(entry, dict) else None
    if not isinstance(args, list):
        return ""
    tokens = [str(v) for v in args[1:] if str(v) in EVENT_ACTIONS.values()]
    return tokens[0] if len(tokens) == 1 else ""


def _command_is_python(command: object) -> bool:
    """Whether ``command`` names an existing, launchable Python interpreter."""
    cmd = str(command or "").strip()
    if not cmd:
        return False
    candidate = Path(cmd)
    if candidate.is_file():
        base = candidate.name.lower()
        if base in _PYTHON_BASENAMES or base.startswith("python"):
            return True
        try:
            return candidate.resolve() == Path(sys.executable).resolve()
        except OSError:
            return False
    found = shutil.which(cmd)
    if not found or ".windowsapps" in found.lower():
        return False
    base = Path(found).name.lower()
    return base in _PYTHON_BASENAMES or base.startswith("python")


def _script_looks_ours(path: str) -> bool:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return "unified_memory" in text or "unified-agent-memory" in text


def _classify_handler(entry: object, repo_root: Path) -> tuple[str, str]:
    """Return (kind, detail): ours / foreign / ambiguous.

    A handler is ours only when it has our script suffix and either:
      * the script exists and contains our marker, or
      * the script is missing (moved/deleted checkout) AND the runner is Python.
    A same-suffix script that exists with foreign content, or runs under a
    non-Python runner, is preserved untouched.
    """
    if not isinstance(entry, dict) or entry.get("type") not in ("command", "exec"):
        return "foreign", "not a command/exec handler"
    args = entry.get("args")
    if not isinstance(args, list) or not args or not isinstance(args[0], str):
        return "foreign", "missing args"
    if not _script_identity(args[0]):
        return "foreign", "different script"
    script = args[0]
    if Path(script).is_file():
        if not _script_looks_ours(script):
            return "foreign", "script content is foreign"
        return "ours", ""
    if _command_is_python(entry.get("command")):
        if not _hook_action(entry):
            return "ambiguous", "missing event subcommand"
        return "ours", ""
    return "foreign", "non-Python runner"


def _migrate_entry(entry: dict, repo_root: Path, event: str) -> dict:
    """Update one managed handler in place, preserving user-added fields/args."""
    updated = dict(entry)
    updated["type"] = "command"
    updated["command"] = _resolve_hook_python()
    script = str((repo_root / HOOK_SCRIPT_REL).resolve())
    args = list(entry.get("args") or [])
    rest = [str(v) for v in args[1:]]
    action = EVENT_ACTIONS[event]
    action_idx = next((i for i, v in enumerate(rest) if v in EVENT_ACTIONS.values()), None)
    if action_idx is None:
        rest.insert(0, action)
    else:
        rest[action_idx] = action
    updated["args"] = [script] + rest
    return updated


def _type_name(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, str):
        return "string"
    return type(value).__name__


def _settings_shape_problem(settings: object) -> str:
    if not isinstance(settings, dict):
        return f"root must be a JSON object (got {_type_name(settings)})"
    if "hooks" not in settings:
        return ""
    hooks = settings["hooks"]
    if hooks is None:
        return "'hooks' is null (expected object)"
    if not isinstance(hooks, dict):
        return f"'hooks' must be an object (got {_type_name(hooks)})"
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            return f"hooks.{event} must be a list (got {_type_name(groups)})"
        for gi, group in enumerate(groups):
            if not isinstance(group, dict):
                return f"hooks.{event}[{gi}] must be an object (got {_type_name(group)})"
            if "hooks" not in group:
                return f"hooks.{event}[{gi}].hooks is missing (expected list)"
            handlers = group["hooks"]
            if handlers is None:
                return f"hooks.{event}[{gi}].hooks is null (expected list)"
            if not isinstance(handlers, list):
                return f"hooks.{event}[{gi}].hooks must be a list (got {_type_name(handlers)})"
            for hi, handler in enumerate(handlers):
                if not isinstance(handler, dict):
                    return f"hooks.{event}[{gi}].hooks[{hi}] must be an object (got {_type_name(handler)})"
    return ""


def _load_settings(settings_path: Path) -> tuple[dict | None, str]:
    if not settings_path.is_file():
        return {}, ""
    import json

    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError):
        return None, f"{settings_path} is not valid JSON"
    except OSError as exc:
        return None, f"cannot read {settings_path}: {exc}"
    problem = _settings_shape_problem(settings)
    if problem:
        return None, f"{settings_path} is malformed at {problem}"
    return settings, ""


def _install_report(notes: list[str], changed: bool, *, remove: bool, path: Path) -> str:
    unique = list(dict.fromkeys(n for n in notes if n))
    suffix = " (" + "; ".join(unique) + ")" if unique else ""
    if not changed:
        return ("already up to date" if not remove else "no entries to remove") + suffix
    return f"{'removed' if remove else 'installed'}: {path}" + suffix


def install_claude_hooks(repo_root: Path, claude_dir: Path | None = None, remove: bool = False) -> str:
    """Merge (or remove) the three hook entries into Claude Code's settings.

    Handlers are classified individually (script marker, suffix, event action,
    interpreter) so third-party ``memory_hook.py`` files are never overwritten.
    A path move, legacy ``exec`` entry, wrong event action or duplicate is
    updated IN PLACE; malformed settings are left byte-identical.
    """
    import json

    from unified_memory.infra.vault import atomic_write

    repo_root = Path(repo_root).resolve()
    claude_dir = claude_dir or _claude_dir()
    settings_path = claude_dir / "settings.json"
    settings, problem = _load_settings(settings_path)
    if settings is None:
        return f"skipped: {problem} — fix by hand or merge integrations/claude/hooks/settings-snippet.json manually"
    hooks = settings.get("hooks")
    if hooks is None:
        hooks = {}
    notes: list[str] = []
    changed = False

    if remove:
        for event in list(hooks.keys()):
            groups = hooks[event]
            kept_groups = []
            for group in groups:
                handlers = group["hooks"]
                kept_handlers = []
                for entry in handlers:
                    kind, why = _classify_handler(entry, repo_root)
                    if kind == "ours":
                        changed = True
                    else:
                        kept_handlers.append(entry)
                        if kind == "ambiguous":
                            notes.append(f"manual review: {event}: {why}")
                if len(kept_handlers) == len(handlers):
                    kept_groups.append(group)
                elif kept_handlers:
                    kept = dict(group)
                    kept["hooks"] = kept_handlers
                    kept_groups.append(kept)
            if kept_groups:
                hooks[event] = kept_groups
            else:
                del hooks[event]
        if changed:
            settings["hooks"] = hooks
    else:
        snippet = json.loads(
            (repo_root / "integrations" / "claude" / "hooks" / "settings-snippet.json").read_text(encoding="utf-8")
        )
        for event, groups in snippet["hooks"].items():
            expected_action = EVENT_ACTIONS[event]
            dest = hooks.get(event)
            if not isinstance(dest, list):
                dest = []
            ours_positions = []
            for gi, group in enumerate(dest):
                for hi, entry in enumerate(group["hooks"]):
                    kind, why = _classify_handler(entry, repo_root)
                    if kind == "ours":
                        ours_positions.append((gi, hi, entry))
                    elif kind == "ambiguous":
                        notes.append(f"manual review: {event}: {why}")
                    elif _script_identity((entry.get("args") or [""])[0] if entry.get("args") else ""):
                        notes.append(f"manual review: {event}: unrecognised memory_hook.py handler kept")
            if ours_positions:
                gi, hi, entry = ours_positions[0]
                migrated = _migrate_entry(entry, repo_root, event)
                if migrated != entry:
                    dest[gi]["hooks"][hi] = migrated
                    changed = True
                    old_script = (entry.get("args") or [""])[0]
                    if _norm_path(old_script) != _norm_path(repo_root / HOOK_SCRIPT_REL):
                        notes.append("path migrated: " + event)
                for gi2, hi2, _entry in reversed(ours_positions[1:]):
                    del dest[gi2]["hooks"][hi2]
                    changed = True
                    notes.append("duplicate removed: " + event)
                before_len = len(dest)
                dest[:] = [g for g in dest if g["hooks"]]
                if len(dest) != before_len:
                    changed = True
                hooks[event] = dest
            else:
                copied = json.loads(json.dumps(groups))
                script = str((repo_root / HOOK_SCRIPT_REL).resolve())
                python = _resolve_hook_python()
                for group in copied:
                    for entry in group["hooks"]:
                        entry["type"] = "command"
                        entry["command"] = python
                        args = [str(v) for v in entry.get("args", [])]
                        entry["args"] = [script] + args[1:] if args else [script, expected_action]
                dest.extend(copied)
                hooks[event] = dest
                changed = True
        settings["hooks"] = hooks

    if not changed:
        return _install_report(notes, False, remove=remove, path=settings_path)
    if settings_path.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = settings_path.with_name(f"settings.json.bak-{stamp}")
        counter = 2
        while backup.exists():
            backup = settings_path.with_name(f"settings.json.bak-{stamp}-{counter}")
            counter += 1
        shutil.copy2(settings_path, backup)
    atomic_write(settings_path, json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
    return _install_report(notes, True, remove=remove, path=settings_path)


def hook_status(repo_root: Path, claude_dir: Path | None = None) -> dict:
    """Read-only diagnosis of our three Claude hook handlers.

    ``valid`` requires exactly one correct handler per event, type command,
    matching action subcommand, a launchable Python command and an existing
    script containing our marker. Never raises on malformed settings and
    never runs a hook.
    """
    repo_root = Path(repo_root).resolve()
    claude_dir = claude_dir or _claude_dir()
    settings_path = claude_dir / "settings.json"
    fix = "python setup/setup.py hooks"
    if not settings_path.is_file():
        return {"state": "not-installed", "recognized": 0, "fix": fix, "detail": ""}
    settings, problem = _load_settings(settings_path)
    if settings is None:
        return {"state": "invalid", "recognized": 0, "fix": fix, "detail": problem}
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
    issues: list[str] = []
    recognized = 0
    legacy_only = True
    for event, expected in EVENT_ACTIONS.items():
        groups = hooks.get(event) or []
        ours_handlers = []
        for group in groups:
            for entry in group["hooks"]:
                kind, why = _classify_handler(entry, repo_root)
                if kind == "ours":
                    ours_handlers.append(entry)
                elif kind == "ambiguous":
                    issues.append(f"{event}: ambiguous ({why})")
        if not ours_handlers:
            issues.append(f"{event}: missing")
            legacy_only = False
            continue
        if len(ours_handlers) > 1:
            issues.append(f"{event}: duplicate ({len(ours_handlers)} handlers)")
            legacy_only = False
        for entry in ours_handlers:
            ok = True
            action = _hook_action(entry)
            if action != expected:
                issues.append(f"{event}: wrong-action ({action or 'none'})")
                ok = False
                legacy_only = False
            if entry.get("type") != "command":
                issues.append(f"{event}: type-{entry.get('type')}")
                continue
            legacy_only = False
            if not _command_is_python(entry.get("command")):
                issues.append(f"{event}: command-missing ({entry.get('command')})")
                ok = False
                legacy_only = False
            args = entry.get("args") or []
            script = str(args[0]) if args else ""
            if not Path(script).is_file():
                issues.append(f"{event}: script-missing ({script})")
                ok = False
                legacy_only = False
            elif not _script_looks_ours(script):
                issues.append(f"{event}: script-foreign ({script})")
                ok = False
                legacy_only = False
            if ok and len(ours_handlers) == 1:
                recognized += 1
    if not issues and recognized == len(EVENT_ACTIONS):
        return {"state": "valid", "recognized": recognized, "fix": "", "detail": ""}
    state = "legacy" if any(": type-" in i for i in issues) else "invalid"
    detail = "; ".join(dict.fromkeys(issues)) or "hooks incomplete"
    return {"state": state, "recognized": recognized, "fix": fix, "detail": detail}


def cmd_agents(args: argparse.Namespace) -> None:
    """Deprecated: global-instruction wiring is now AGENT-DRIVEN.

    Scripted writing of per-agent global instruction files was removed on
    purpose — each agent's prompt must be tailored to its own file format and
    conventions, which is a job for the model (DSH), not a template copier.
    """
    print("setup agents is deprecated — deployment is agent-driven.")
    print("On first install, let DSH (DeepSeek Harness) complete the wiring:")
    print("  have DSH read  docs/AGENT-DEPLOY.md  and follow it end-to-end.")
    print("It will update each detected agent's global instruction file")
    print("(dsh / Codex / Claude Code / Hermes or similar) itself.")
    print("For the vault itself use:  setup init / setup selfcheck")

def copy_integration_files(vault: Path) -> None:
    """Copy AGENTS.md / CLAUDE.md templates next to the vault for easy pickup."""
    repo = Path(__file__).resolve().parents[1]
    for name in ("AGENTS.md", "CLAUDE.md"):
        src = repo / "integrations" / ("codex" if name == "AGENTS.md" else "claude") / name
        if src.is_file():
            target = vault / name
            shutil.copy2(src, target)
            print(f"wrote {target} (copy it into your agent home if needed)")

def cmd_init(args: argparse.Namespace) -> None:
    vault = Path(args.vault)
    mem_mod.init_vault(vault, force=args.force,
                       persist_config=not args.no_config)
    copy_integration_files(vault)
    print()
    if not args.no_hooks:
        repo_root = Path(__file__).resolve().parents[1]
        print(f"claude hooks: {install_claude_hooks(repo_root)}")
        print()
    print("next steps:")
    print("  1. dsh users:  dsh plugin --profile web add dsh-unified-agent-memory")
    print("     and set vaultPath (env UNIFIED_MEMORY_VAULT) to this vault.")
    print("  2. Wire agents: let DSH follow docs/AGENT-DEPLOY.md end-to-end")
    print("     (agent-driven; `setup agents` is deprecated and does nothing).")
    print("  3. Lifecycle schedules (recommended):")
    print("       python setup/setup.py cron --vault <path>")
    print("     registers daily promotion (03:00) + weekly forgetting (Mon 04:00);")
    print("     missed runs are caught up when dsh next comes online.")

def cmd_hooks(args: argparse.Namespace) -> None:
    """Install (default) or remove the Claude Code hook wiring."""
    repo_root = Path(__file__).resolve().parents[1]
    print(install_claude_hooks(repo_root, remove=args.remove))

def cmd_cron(args: argparse.Namespace) -> None:
    vault = Path(args.vault) if args.vault else resolve_vault()
    promoter.register_cron(vault)
    forgetter.register_cron(vault)
    print()
    print("missed-run recovery: the dsh plugin runs overdue jobs at startup;")
    print("anywhere else, run:  python -m unified_memory.catchup")

def cmd_selfcheck(args: argparse.Namespace) -> None:
    vault = Path(args.vault) if args.vault else resolve_vault()
    failures: list[str] = []
    info: list[str] = []

    try:
        mem_mod.ensure_vault(vault)
        info.append(f"vault structure ok at {vault}")
    except RuntimeError as exc:
        failures.append(str(exc))

    try:
        changed, fts = mem_mod.update_index(vault)
        info.append(f"local index ok ({changed} file(s) re-indexed, fts5={'yes' if fts else 'no'})")
    except Exception as exc:  # noqa: BLE001
        failures.append(f"index failed: {exc}")

    try:
        import unified_memory  # noqa: F401
        info.append("core importable")
    except ImportError as exc:
        failures.append(f"core not importable: {exc} (run: pip install -e ./core)")

    inbox = canonical_dir(vault) / "Agent提交区"
    pending = (
        len([p for p in inbox.glob("*.md") if p.name not in NON_SUBMISSION_FILES])
        if inbox.is_dir() else 0
    )
    info.append(f"inbox pending files: {pending}")

    hooks = hook_status(Path(__file__).resolve().parents[1])
    if hooks["state"] == "valid":
        info.append(f"claude hooks ok ({hooks['recognized']}/3 recognized)")
    elif hooks["state"] == "not-installed":
        info.append("claude hooks: not installed (optional)")
    else:
        info.append(f"claude hooks: {hooks['state']} — run: {hooks['fix']}")

    print("selfcheck:")
    for line in info:
        print(f"  ok: {line}")
    for line in failures:
        print(f"  FAIL: {line}")
    print(failures and f"{len(failures)} problem(s) found" or "all checks passed")
    sys.exit(1 if failures else 0)

def cmd_deploy(args: argparse.Namespace) -> None:
    argv = [args.deploy_command, "--home", args.home, "--vault", args.vault, "--agent", args.agent]
    for target in args.target:
        argv.extend(("--target", target))
    raise SystemExit(deploy_main(argv))

def main() -> None:
    parser = argparse.ArgumentParser(prog="setup", description="unified-agent-memory setup")
    sub = parser.add_subparsers(dest="command", required=True)
    p_init = sub.add_parser("init", help="create vault + config + agent files (+ Claude hooks)")
    p_init.add_argument("--vault", required=True)
    p_init.add_argument("--force", action="store_true")
    p_init.add_argument("--no-config", action="store_true",
                        help="create the vault without repointing the default config (explicit path only)")
    p_init.add_argument("--no-hooks", action="store_true", help="skip the Claude Code hook install")
    p_init.set_defaults(fn=cmd_init)

    p_hooks = sub.add_parser("hooks", help="install (default) or remove the Claude Code hook wiring")
    p_hooks.add_argument("--remove", action="store_true", help="remove our three hook entries again")
    p_hooks.set_defaults(fn=cmd_hooks)
    p_agents = sub.add_parser("agents", help="DEPRECATED: let DSH deploy via docs/AGENT-DEPLOY.md instead")
    p_agents.add_argument("--vault", default=None)
    p_agents.add_argument("--dry-run", action="store_true")
    p_agents.set_defaults(fn=cmd_agents)
    p_cron = sub.add_parser("cron", help="register daily promotion + weekly forgetting")
    p_cron.add_argument("--vault", default=None)
    p_cron.set_defaults(fn=cmd_cron)
    p_deploy = sub.add_parser("deploy", help="preview/apply/rollback allowlisted agent instruction updates")
    p_deploy.add_argument("deploy_command", choices=("detect", "preview", "apply", "rollback", "selfcheck"))
    p_deploy.add_argument("--home", default=str(Path.home()))
    p_deploy.add_argument("--vault", default="<your-vault>")
    p_deploy.add_argument("--agent", default="dsh")
    p_deploy.add_argument("--target", action="append", default=[])
    p_deploy.set_defaults(fn=cmd_deploy)

    p_self = sub.add_parser("selfcheck", help="verify deployment")
    p_self.add_argument("--vault", default=None)
    p_self.set_defaults(fn=cmd_selfcheck)
    args = parser.parse_args()
    args.fn(args)

if __name__ == "__main__":
    main()
