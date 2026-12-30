# -*- coding: utf-8 -*-
"""P2: independent lifecycle launcher.  Registers nothing, runs no daemon.

One mode per invocation:

* ``--check``   read-only: what core says is due, missed-run and heartbeat view.
* ``--dry-run`` read-only: ``--check`` plus a promote/forget preview computed on
  a throw-away copy of ``50-Agent-Context`` (session archives excluded).  Core
  has no write-free preview: ``review()`` refreshes the index and appends the
  conflict queue, and ``promoter --review`` also writes the pending list.
* ``--run``     under a single-instance lock: re-check, then for each due job
  on its own (promote, then forget): its own attempt budget, its own child
  (``python -m unified_memory.promoter --auto`` /
  ``python -m unified_memory.forgetter --apply`` -- core's own vault lock,
  journal, backups and run stamp do the writing) with a hard timeout, and its
  own re-check that its stamp moved.  One job being capped, failing or timing
  out never stops the other.
* ``--run-maintenance`` explicit single-shot, zero-resident owner for
  ``archive-handoff`` / ``backfill`` / ``queue-digest`` / ``drift``.  It uses
  the same lock, logs, per-job attempt budget and backoff, but does not
  schedule itself or register anything; unavailable jobs (no LLM key) are
  reported as ``unavailable`` without consuming queue input.
* ``--print-task-xml`` validate the paths, then write a Task Scheduler
  definition draft to stdout as UTF-16 bytes with a BOM, matching its XML
  declaration.  Nothing is registered; registering is a separate,
  user-authorised step.

Not managed by ``--run`` (``NON_GOALS``): ``catchup.run`` also runs backfill, the
queue digest and drift verification; the daily ``--run`` path runs none of them.
They are owned only by the explicit single-shot ``--run-maintenance`` mode above
(no automatic trigger, no task registration).

Only ``--run`` writes, and only to ``--log-dir`` / ``--state-dir`` (both must be
outside the vault) plus whatever core itself writes.  The child gets a
whitelisted environment; no flag takes a secret.

The runner state file is validated field by field.  If it is not valid JSON or
any field has the wrong type or value, every mode exits 7 without starting a
child and ``--run`` leaves the file exactly as it is: there is no automatic
reset; repair or move the file aside by hand.

Exit codes:

* 0  ok / nothing due            * 4  a job's child timed out (tree killed)
* 1  a due job failed            * 5  blocked: Hermes promoter ran today
* 2  untrusted: bad paths/config, * 6  a due job's budget for its period is spent
     unusable check or preview   * 7  runner state untrusted, or the runner's
* 3  another instance holds the       own log/state not writable
     lock past ``--lock-timeout`` * 10 check/dry-run: something is due

With several due jobs the most severe outcome wins (4, then 1, then 6); the
per-job outcome is in the JSON ``jobs`` field and the state's ``attempts``.

    python setup/lifecycle_runner.py --run --python <python.exe> --core <core> \
        --vault <vault> --config <~/.unified-memory.yaml> --workdir <dir> \
        --log-dir <dir> [--state-dir <dir>] [--timeout 1800] [--lock-timeout 60] \
        [--hermes-state <dream_memory_promoter_state.json>] [--manual]
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lifecycle_check import hermes_last_run, is_iso_date as _is_iso_date, run_check  # noqa: E402

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_UNTRUSTED = 2
EXIT_LOCKED = 3
EXIT_TIMEOUT = 4
EXIT_BLOCKED = 5
EXIT_CAPPED = 6
EXIT_RUNNER_STATE = 7
EXIT_DUE = 10
EXIT_CODES = (EXIT_OK, EXIT_FAILED, EXIT_UNTRUSTED, EXIT_LOCKED, EXIT_TIMEOUT, EXIT_BLOCKED,
              EXIT_CAPPED, EXIT_RUNNER_STATE, EXIT_DUE)

JOBS = ("promote", "forget")
MAINTENANCE_JOBS = ("archive-handoff", "backfill", "queue-digest", "drift")
ALL_JOBS = JOBS + MAINTENANCE_JOBS
# The scheduled JobSpec commands: each job runs alone, stamps 调度状态.json
# itself on success, and is verified by re-reading that stamp.
JOB_ARGV = {
    "promote": ("-m", "unified_memory.promoter", "--auto"),
    "forget": ("-m", "unified_memory.forgetter", "--apply"),
}
# catchup.run extras the launcher neither runs nor vouches for.
NON_GOALS = ("backfill", "queue_digest", "drift_verify")

STATE_VERSION = 1
TIMESTAMP_KEYS = ("heartbeat_at", "last_healthy_at", "last_success_at", "last_finished_at")
STATE_KEYS = ("version", "attempts", "last_result", "last_exit_code", "consecutive_failures",
              *TIMESTAMP_KEYS)
ATTEMPT_KEYS = ("period", "count", "last_at", "last_ok", "last_status")
RESULTS = ("ok", "nothing_due", "partial", "failed", "timeout", "capped", "blocked", "untrusted", "unavailable")
JOB_STATUSES = ("running", "ok", "failed", "timeout")

MAX_ATTEMPTS = 2            # per job per period: the scheduled run plus one catch-up
RETRY_BACKOFF_S = 30 * 60   # minimum gap after a failed attempt
CHECK_TIMEOUT_S = 120.0
HEARTBEAT_STALE_H = 26
PROMOTE_HOUR = 3            # mirrors catchup.PROMOTE_HOUR

LOG_NAME = "lifecycle_runner.log"
STATE_NAME = "lifecycle_runner_state.json"
LOCK_NAME = "lifecycle_runner.lock"
LOG_MAX_BYTES = 1_000_000
LOG_KEEP = 5
LOG_RETENTION_DAYS = 30
STREAM_CAP = 16_000

AGENT_CONTEXT = "50-Agent-Context"
ARCHIVE_DIRS = ("会话归档", "Hermes会话自动归档")
CONFIG_NAME = ".unified-memory.yaml"
ENV_PASSTHROUGH = (
    "SystemRoot", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
    "USERPROFILE", "HOME", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "APPDATA",
    "USERNAME", "USERDOMAIN", "LANG", "LC_ALL", "TZ",
    "UNIFIED_MEMORY_JOURNAL_DIR", "UNIFIED_MEMORY_INDEX_DB",
)

_SECRET_RULES = (
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
     "<REDACTED_PRIVATE_KEY>"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=\-]{8,}"), r"\1 <REDACTED>"),
    (re.compile(r"(?i)((?:api[_-]?key|access[_-]?key|secret|token|password|passwd|pwd|"
                r"authorization|private[_-]?key|uuid)[\"']?\s*[:=]\s*[\"']?)[^\s\"'`,;]{4,}"),
     r"\1<REDACTED>"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"), "<REDACTED_API_KEY>"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "<REDACTED_TOKEN>"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), "<REDACTED_TOKEN>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<REDACTED_KEY_ID>"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), "<REDACTED_JWT>"),
    (re.compile(r"(://)[^/\s:@]+:[^@\s/]+@"), r"\1<REDACTED>@"),
)


def sanitize(text: str, cap: int | None = None) -> str:
    out = text or ""
    for pattern, repl in _SECRET_RULES:
        out = pattern.sub(repl, out)
    if cap is not None and len(out) > cap:
        out = f"…[{len(out) - cap} chars dropped]…" + out[-cap:]
    return out


def _scrub(value):
    if isinstance(value, str):
        return sanitize(value)
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def _iso(moment: dt.datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _parse_iso(value) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


# --------------------------------------------------------------------------
# Paths and child environment
# --------------------------------------------------------------------------


@dataclass
class Paths:
    python: Path
    core: Path
    vault: Path
    config: Path
    workdir: Path
    log_dir: Path
    state_dir: Path


def core_config_path(env=None) -> Path:
    """The one config file core reads (``Path.home()/.unified-memory.yaml``)."""
    env = os.environ if env is None else env
    home = env.get("USERPROFILE") if os.name == "nt" else env.get("HOME")
    return Path(home or Path.home()) / CONFIG_NAME


def resolve_paths(args) -> tuple[Paths, list[str]]:
    paths = Paths(
        python=Path(args.python).absolute(), core=Path(args.core).resolve(),
        vault=Path(args.vault).resolve(), config=Path(args.config).resolve(),
        workdir=Path(args.workdir).resolve(), log_dir=Path(args.log_dir).resolve(),
        state_dir=Path(args.state_dir or args.log_dir).resolve(),
    )
    problems = []
    if not paths.python.is_file():
        problems.append("--python is not a file")
    if (paths.core / "unified_memory" / "__init__.py").is_file():
        pass
    elif (paths.core / "runtime.json").is_file():
        try:
            state = json.loads((paths.core / "runtime.json").read_text(encoding="utf-8"))
            paths.core = paths.core / "releases" / state["current"] / "code"
        except (KeyError, ValueError, OSError):
            problems.append("--core runtime bundle has no current release")
    else:
        problems.append("--core has no unified_memory package")
    if not (paths.vault / AGENT_CONTEXT).is_dir():
        problems.append(f"--vault has no {AGENT_CONTEXT}/")
    if not paths.workdir.is_dir():
        problems.append("--workdir is not a directory")
    if not paths.config.is_file():
        problems.append("--config does not exist")
    for flag, folder in (("--log-dir", paths.log_dir), ("--state-dir", paths.state_dir)):
        if _inside(folder, paths.vault):
            problems.append(f"{flag} must be outside the vault")
    if args.hermes_state and not Path(args.hermes_state).is_file():
        problems.append("--hermes-state is not a file (the double-writer gate would be off)")
    return paths, problems


def child_env(paths: Paths, *, home: Path | None = None, extra: dict | None = None) -> dict:
    """Whitelisted environment: no inherited API keys, tokens or proxies."""
    env = {key: os.environ[key] for key in ENV_PASSTHROUGH if key in os.environ}
    if os.name == "nt":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        env["PATH"] = os.pathsep.join([str(paths.python.parent), str(Path(root) / "System32"), root])
    else:
        env["PATH"] = os.pathsep.join([str(paths.python.parent), "/usr/bin", "/bin"])
    env.update({
        "PYTHONPATH": str(paths.core),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "UNIFIED_MEMORY_VAULT": str(paths.vault),
        "UNIFIED_MEMORY_CONFIG": str(paths.config),
    })
    if home is not None:
        for key in ("HOMEDRIVE", "HOMEPATH"):
            env.pop(key, None)
        env["HOME"] = env["USERPROFILE"] = str(home)
    env.update(extra or {})
    return env


def run_child(argv: list[str], env: dict, cwd: Path, timeout: float) -> tuple[int | None, str, str]:
    """Run ``argv``; on timeout kill the whole process tree and return ``None``."""
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000  # CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, cwd=str(cwd), env=env, **kwargs)
    try:
        out, err = proc.communicate(timeout=timeout)
        code: int | None = proc.returncode
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        out, err = proc.communicate()
        code = None
    decode = lambda raw: (raw or b"").decode("utf-8", errors="replace")  # noqa: E731
    return code, decode(out), decode(err)


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run([str(taskkill), "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, timeout=30)
    else:
        import signal
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        proc.kill()


def _last_json(text: str) -> dict | None:
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            return value if isinstance(value, dict) else None
    return None


# --------------------------------------------------------------------------
# Single instance, log, heartbeat state
# --------------------------------------------------------------------------


class LockTimeout(Exception):
    pass


class InstanceLock:
    """OS byte-range lock: released by the kernel when the holder dies, so a
    crashed run never leaves a stale lock and PID reuse cannot fake an owner."""

    def __init__(self, path: Path, timeout: float):
        self.path = Path(path)
        self.timeout = timeout
        self._fh = None

    def acquire(self) -> "InstanceLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self._try_lock(fh)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    fh.close()
                    raise LockTimeout(f"lock busy after {self.timeout}s: {self._owner()}") from None
                time.sleep(0.2)
        self._fh = fh
        with contextlib.suppress(OSError):
            self._owner_path().write_text(json.dumps(
                {"pid": os.getpid(), "since": _iso(dt.datetime.now())}), encoding="utf-8")
        return self

    def release(self) -> None:
        if self._fh is None:
            return
        with contextlib.suppress(OSError):
            self._owner_path().unlink()
        with contextlib.suppress(OSError):
            self._unlock(self._fh)
        self._fh.close()
        self._fh = None

    def _owner_path(self) -> Path:
        return self.path.with_name(self.path.name + ".owner")

    def _owner(self) -> str:
        try:
            return self._owner_path().read_text(encoding="utf-8")
        except OSError:
            return "owner unknown"

    @staticmethod
    def _try_lock(fh) -> None:
        fh.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    @staticmethod
    def _unlock(fh) -> None:
        fh.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


class RunLog:
    """JSON-lines log, sanitized, rotated by size, rotated files pruned by age."""

    def __init__(self, directory: Path, max_bytes: int = LOG_MAX_BYTES, keep: int = LOG_KEEP,
                 retention_days: int = LOG_RETENTION_DAYS):
        self.dir = Path(directory)
        self.path = self.dir / LOG_NAME
        self.max_bytes, self.keep, self.retention_days = max_bytes, keep, retention_days

    def write(self, record: dict, rotate: bool = True) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"ts": _iso(dt.datetime.now()), **_scrub(record)}, ensure_ascii=False) + "\n"
        if rotate:
            self._rotate(len(line.encode("utf-8")))
        with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)

    def _rotate(self, incoming: int) -> None:
        if not self.path.exists() or self.path.stat().st_size + incoming <= self.max_bytes:
            return
        self.dir.joinpath(f"{LOG_NAME}.{self.keep}").unlink(missing_ok=True)
        for index in range(self.keep - 1, 0, -1):
            older = self.dir / f"{LOG_NAME}.{index}"
            if older.exists():
                older.replace(self.dir / f"{LOG_NAME}.{index + 1}")
        self.path.replace(self.dir / f"{LOG_NAME}.1")

    def prune(self, now: float | None = None) -> list[str]:
        cutoff = (time.time() if now is None else now) - self.retention_days * 86400
        removed = []
        for path in self.dir.glob(f"{LOG_NAME}.*"):
            if path.suffix[1:].isdigit() and path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
                removed.append(path.name)
        return sorted(removed)


def _timestamp_problem(value) -> str | None:
    """Local naive ISO timestamps only: that is what the runner writes, and an
    offset-aware value would make every comparison with ``now`` raise."""
    if not isinstance(value, str):
        return "must be an ISO timestamp string"
    try:
        moment = dt.datetime.fromisoformat(value)
    except ValueError:
        return "is not an ISO timestamp"
    return "must be local time without a UTC offset" if moment.tzinfo is not None else None


def _is_count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def validate_state(data) -> list[str]:
    """Problems with a parsed runner state; empty means every consumed field is sound."""
    if not isinstance(data, dict):
        return ["state is not a JSON object"]
    problems = []
    unknown = sorted(set(data) - set(STATE_KEYS))
    if unknown:
        problems.append(f"unknown keys {unknown}")
    if data.get("version") != STATE_VERSION or isinstance(data.get("version"), bool):
        problems.append(f"version must be {STATE_VERSION}")
    for key in TIMESTAMP_KEYS:
        if key in data and (problem := _timestamp_problem(data[key])):
            problems.append(f"{key} {problem}")
    if "last_result" in data and data["last_result"] not in RESULTS:
        problems.append(f"last_result must be one of {list(RESULTS)}")
    code = data.get("last_exit_code")
    if "last_exit_code" in data and (isinstance(code, bool) or code not in EXIT_CODES):
        problems.append(f"last_exit_code must be one of {list(EXIT_CODES)}")
    if "consecutive_failures" in data and not _is_count(data["consecutive_failures"]):
        problems.append("consecutive_failures must be a non-negative integer")
    attempts = data.get("attempts", {})
    if not isinstance(attempts, dict):
        return problems + ["attempts must be an object"]
    for job, rec in attempts.items():
        where = f"attempts.{job}"
        if job not in ALL_JOBS:
            problems.append(f"{where}: unknown job")
            continue
        if not isinstance(rec, dict):
            problems.append(f"{where} must be an object")
            continue
        if set(rec) != set(ATTEMPT_KEYS):
            problems.append(f"{where} must have exactly the keys {list(ATTEMPT_KEYS)}")
            continue
        if not _is_iso_date(rec["period"]):
            problems.append(f"{where}.period must be a YYYY-MM-DD date")
        if not _is_count(rec["count"]):
            problems.append(f"{where}.count must be a non-negative integer")
        if problem := _timestamp_problem(rec["last_at"]):
            problems.append(f"{where}.last_at {problem}")
        if rec["last_ok"] is not None and not isinstance(rec["last_ok"], bool):
            problems.append(f"{where}.last_ok must be true, false or null")
        if rec["last_status"] not in JOB_STATUSES:
            problems.append(f"{where}.last_status must be one of {list(JOB_STATUSES)}")
    return problems


def read_state(state_dir: Path) -> tuple[dict, list[str]]:
    """(state, problems).  Read-only; a missing file is a fresh, valid state."""
    path = Path(state_dir) / STATE_NAME
    if not path.exists():
        return {"version": STATE_VERSION}, []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return {}, [f"state file unreadable: {type(exc).__name__}"]
    except ValueError:
        return {}, ["state file is not valid JSON"]
    problems = validate_state(data)
    return (data, []) if not problems else ({}, problems)


def write_state(state_dir: Path, state: dict) -> None:
    path = Path(state_dir) / STATE_NAME
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Missed-run policy (per job: promote and forget never share a budget)
# --------------------------------------------------------------------------


def periods(report: dict, now: dt.datetime) -> dict:
    """The period a job's attempts are counted in: today / this week's anchor."""
    return {"promote": now.date().isoformat(), "forget": report["anchor"]}


def job_allowed(state: dict, job: str, period: str, now: dt.datetime,
                manual: bool = False) -> tuple[bool, str]:
    if manual:
        return True, "manual"
    rec = (state.get("attempts") or {}).get(job)
    if not rec or rec["period"] != period:
        return True, ""
    if rec["count"] >= MAX_ATTEMPTS:
        return False, f"{job}: {MAX_ATTEMPTS} attempts already used for {period}"
    waited = (now - dt.datetime.fromisoformat(rec["last_at"])).total_seconds()
    if rec["last_ok"] is False and waited < RETRY_BACKOFF_S:
        return False, f"{job}: last attempt failed {int(waited)}s ago (backoff)"
    return True, ""


def record_attempt(state: dict, job: str, period: str, now: dt.datetime) -> None:
    attempts = state.setdefault("attempts", {})
    rec = attempts.get(job)
    if not rec or rec["period"] != period:
        rec = {"period": period, "count": 0}
    attempts[job] = {"period": period, "count": rec["count"] + 1, "last_at": _iso(now),
                     "last_ok": None, "last_status": "running"}


def settle_attempt(state: dict, job: str, status: str) -> None:
    rec = state["attempts"][job]
    rec["last_ok"] = status == "ok"
    rec["last_status"] = status


def missed_view(report: dict, state: dict, now: dt.datetime) -> dict:
    view: dict = {}
    last = report.get("last_promote")
    try:
        days = (now.date() - dt.date.fromisoformat(last)).days if last else None
    except ValueError:
        days = None
    view["days_since_promote"] = days
    view["missed_promote"] = bool(report.get("promote")) and now.hour >= PROMOTE_HOUR
    view["missed_promote_days"] = (days - 1 if days and days > 1 else 0) if days is not None else None
    for key, stamp in (("heartbeat", "heartbeat_at"), ("healthy", "last_healthy_at")):
        seen = _parse_iso(state.get(stamp))
        view[f"{key}_at"] = state.get(stamp)
        view[f"{key}_stale"] = seen is None or (now - seen) > dt.timedelta(hours=HEARTBEAT_STALE_H)
    view["consecutive_failures"] = int(state.get("consecutive_failures") or 0)
    return view


def hermes_ran_today(state_path: str | None, now: dt.datetime) -> tuple[bool, str | None]:
    if not state_path:
        return False, None
    last = hermes_last_run(Path(state_path))
    return bool(last and last[:10] == now.date().isoformat()), last


# --------------------------------------------------------------------------
# Modes
# --------------------------------------------------------------------------


def do_check(paths: Paths, args, now: dt.datetime) -> tuple[int, dict]:
    """An untrusted runner state wins over every check verdict (exit 7); the
    check report and its own exit code are still returned as diagnostics."""
    state, problems = read_state(paths.state_dir)
    code, report = run_check(str(paths.python), paths.vault, paths.workdir, args.timeout,
                             core=paths.core, env=child_env(paths))
    out = {"mode": "check", "source": "lifecycle_once", "exit_code": code, "check_exit_code": code, "check": report,
           "runner_state_problems": problems}
    if code != EXIT_UNTRUSTED and not problems:
        out.update(missed_view(report, state, now))
    ran, last = hermes_ran_today(args.hermes_state, now)
    if args.hermes_state:
        out["hermes_last_state_update"] = last
        out["double_writer_risk"] = ran and report.get("promote") is True
    if problems:
        code = EXIT_RUNNER_STATE
    return code, out


DRY_RUN_CHILD = r'''
import contextlib, io, json, sys
from pathlib import Path
from unified_memory import catchup, forgetter
from unified_memory.app.govern.review import review
vault = Path(sys.argv[1])
report = {"due": catchup.due(vault)}
with contextlib.redirect_stdout(io.StringIO()):
    r = review(vault, verbose=False)
    demoted = forgetter.demote(vault, dry_run=True)
pending = r["pending"]
report["promote"] = {
    "pending": len(pending),
    "unclassified": sum(1 for e in pending
                        if str(e.get("target", "")).replace("\\", "/").endswith("未归类事实.md")),
    "supersessions": r["supersessions"], "duplicates": r["duplicates"],
    "conflicts": r["conflicts"], "cross_conflicts": r["cross_conflicts"],
    "adjudicated": r["adjudicated"], "sources": len(r["source_files"]),
    "conflicted_sources": len(r["conflicted_sources"]),
}
report["forget"] = {"candidates": len(demoted)}
print(json.dumps(report, ensure_ascii=False))
'''


def _tree_bytes(root: Path) -> dict:
    return {str(p.relative_to(root)).replace("\\", "/"): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


def do_dry_run(paths: Paths, args, now: dt.datetime) -> tuple[int, dict]:
    code, out = do_check(paths, args, now)
    out["mode"] = "dry-run"
    if code in (EXIT_UNTRUSTED, EXIT_RUNNER_STATE):
        return code, out
    scratch = Path(tempfile.mkdtemp(prefix="lifecycle-dryrun-"))
    try:
        vault = scratch / "vault"
        try:
            shutil.copytree(paths.vault / AGENT_CONTEXT, vault / AGENT_CONTEXT,
                            ignore=shutil.ignore_patterns(*ARCHIVE_DIRS, ".lock", "*.tmp"))
            home = scratch / "home"
            home.mkdir()
            shutil.copy2(paths.config, home / CONFIG_NAME)
        except OSError as exc:
            out["error"] = f"could not copy the vault for the preview: {type(exc).__name__}"
            return EXIT_UNTRUSTED, out
        before = _tree_bytes(vault)
        env = child_env(paths, home=home, extra={
            "UNIFIED_MEMORY_VAULT": str(vault),
            "UNIFIED_MEMORY_CONFIG": str(home / CONFIG_NAME),
            "UNIFIED_MEMORY_INDEX_DB": str(scratch / "index" / "index.db"),
            "UNIFIED_MEMORY_JOURNAL_DIR": str(scratch / "journal"),
        })
        rc, stdout, stderr = run_child([str(paths.python), "-c", DRY_RUN_CHILD, str(vault)],
                                       env, paths.workdir, args.timeout)
        after = _tree_bytes(vault)
        out["scratch_writes"] = sorted(k for k in after if before.get(k) != after[k])
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    out["scratch_removed"] = not scratch.exists()
    out["excluded_from_copy"] = list(ARCHIVE_DIRS)
    if rc is None:
        out["error"] = f"preview timed out after {args.timeout}s"
        return EXIT_TIMEOUT, out
    preview = _last_json(stdout)
    if rc != 0 or preview is None:
        out["error"] = f"preview exited {rc}"
        out["stderr_tail"] = sanitize(stderr, 2000)
        return EXIT_UNTRUSTED, out
    out["preview"] = preview
    due = preview.get("due") or {}
    return (EXIT_DUE if due.get("promote") or due.get("forget") else EXIT_OK), out


def _run_maintenance_job(paths: Paths, args, env: dict, job: str, note) -> dict:
    """Run one core maintenance job; unavailable (no key) is reported, not called success."""
    argv = [str(paths.python), "-m", "unified_memory.memory", "maintain", job,
            "--apply", "--vault", str(paths.vault), "--config", str(paths.config), "--json"]
    rc, stdout, stderr = run_child(argv, env, paths.workdir, args.timeout)
    note({"event": "child", "job": job, "returncode": rc,
          "stdout": sanitize(stdout, STREAM_CAP), "stderr": sanitize(stderr, STREAM_CAP)})
    if rc is None:
        return {"status": "timeout", "detail": f"{job} killed after {args.timeout}s"}
    payload = _last_json(stdout) or {}
    status = payload.get("status")
    if rc == EXIT_CAPPED and status == "unavailable":
        reason = sanitize((payload.get("data") or {}).get("reason") or "unavailable", 120)
        return {"status": "unavailable", "detail": reason}
    if rc != 0 or payload.get("ok") is not True:
        return {"status": "failed", "detail": f"{job} exited {rc}"}
    return {"status": "ok"}


def do_run_maintenance(paths: Paths, args, now_fn=dt.datetime.now) -> tuple[int, dict]:
    out: dict = {"mode": "run-maintenance", "source": "lifecycle_once", "owned_jobs": list(MAINTENANCE_JOBS),
                 "runner_io": {"log_writable": None, "state_writable": None}}
    log = RunLog(paths.log_dir)
    try:
        paths.state_dir.mkdir(parents=True, exist_ok=True)
        lock = InstanceLock(paths.state_dir / LOCK_NAME, args.lock_timeout)
        lock.acquire()
    except LockTimeout as exc:
        with contextlib.suppress(OSError):
            log.write({"event": "lock_timeout", "pid": os.getpid(), "detail": str(exc)}, rotate=False)
        out.update(result="locked", detail=str(exc))
        return EXIT_LOCKED, out
    except OSError as exc:
        out["runner_io"]["state_writable"] = False
        out.update(result="runner_io_error", detail="nothing was run",
                   error={"kind": "state_dir_unwritable", "detail": type(exc).__name__})
        return EXIT_RUNNER_STATE, out
    try:
        try:
            pruned = log.prune()
            log.write({"event": "start", "mode": "run-maintenance", "pid": os.getpid(),
                       "manual": bool(args.manual), "python": str(paths.python),
                       "core": str(paths.core), "vault": str(paths.vault),
                       "workdir": str(paths.workdir), "pruned_logs": pruned})
        except OSError as exc:
            out["runner_io"]["log_writable"] = False
            out.update(result="runner_io_error", detail="nothing was run",
                       error={"kind": "log_unwritable", "detail": type(exc).__name__})
            return EXIT_RUNNER_STATE, out
        out["runner_io"]["log_writable"] = True
        return _run_maintenance_locked(paths, args, log, now_fn, out)
    finally:
        lock.release()


def _run_maintenance_locked(paths: Paths, args, log: RunLog, now_fn, out: dict) -> tuple[int, dict]:
    io_state = out["runner_io"]

    def note(record: dict) -> None:
        try:
            log.write(record)
        except OSError:
            io_state["log_writable"] = False

    def save() -> bool:
        try:
            write_state(paths.state_dir, state)
        except OSError:
            io_state["state_writable"] = False
            return False
        io_state["state_writable"] = True
        return True

    state, problems = read_state(paths.state_dir)
    if problems:
        note({"event": "state_untrusted", "problems": problems})
        out.update(result="state_error",
                   detail="runner state is untrusted: nothing was run and the file was left as is; "
                          "repair or move it aside by hand",
                   error={"kind": "state_untrusted", "problems": problems,
                          "state_file": str(paths.state_dir / STATE_NAME)})
        return EXIT_RUNNER_STATE, out
    now = now_fn()
    state["heartbeat_at"] = _iso(now)

    def finish(result: str, code: int, **detail) -> tuple[int, dict]:
        statuses = {rec["status"] for rec in (detail.get("jobs") or {}).values()}
        state.update(last_result=result, last_exit_code=code, last_finished_at=_iso(now_fn()))
        if result in ("ok", "nothing_due"):
            state["last_healthy_at"] = _iso(now_fn())
            state["consecutive_failures"] = 0
            if result == "ok":
                state["last_success_at"] = _iso(now_fn())
        elif result == "untrusted" or statuses & {"failed", "timeout", "not_started"}:
            state["consecutive_failures"] = state.get("consecutive_failures", 0) + 1
        save()
        out.update(result=result, **detail)
        note({"event": "finish", "result": result, "exit_code": code, **detail})
        if io_state["state_writable"] is False or io_state["log_writable"] is False:
            out["error"] = {"kind": "runner_io", "detail": "runner log or state could not be written; "
                                                         "this run's outcome is not fully recorded"}
            code = EXIT_RUNNER_STATE
        return code, out

    ran, last = hermes_ran_today(args.hermes_state, now)
    if ran:
        return finish("blocked", EXIT_BLOCKED,
                      detail=f"Hermes promoter state updated today ({last}); refusing a second writer")
    env = child_env(paths)
    period = now.date().isoformat()
    jobs: dict = {}
    for job in MAINTENANCE_JOBS:
        allowed, why = job_allowed(state, job, period, now_fn(), args.manual)
        if not allowed:
            jobs[job] = {"status": "capped", "detail": why}
            continue
        record_attempt(state, job, period, now_fn())
        if not save():
            jobs[job] = {"status": "not_started", "detail": "runner state not writable"}
            return finish(*_aggregate(jobs), jobs=jobs)
        jobs[job] = _run_maintenance_job(paths, args, env, job, note)
        settle_attempt(state, job, jobs[job]["status"])
        if not save():
            return finish(*_aggregate(jobs), jobs=jobs)
    return finish(*_aggregate(jobs), jobs=jobs)


def do_run(paths: Paths, args, now_fn=dt.datetime.now) -> tuple[int, dict]:
    out: dict = {"mode": "run", "source": "lifecycle_once", "non_goals": list(NON_GOALS),
                 "runner_io": {"log_writable": None, "state_writable": None}}
    log = RunLog(paths.log_dir)
    try:
        paths.state_dir.mkdir(parents=True, exist_ok=True)
        lock = InstanceLock(paths.state_dir / LOCK_NAME, args.lock_timeout)
        lock.acquire()
    except LockTimeout as exc:
        with contextlib.suppress(OSError):
            log.write({"event": "lock_timeout", "pid": os.getpid(), "detail": str(exc)}, rotate=False)
        out.update(result="locked", detail=str(exc))
        return EXIT_LOCKED, out
    except OSError as exc:
        out["runner_io"]["state_writable"] = False
        out.update(result="runner_io_error", detail="nothing was run",
                   error={"kind": "state_dir_unwritable", "detail": type(exc).__name__})
        return EXIT_RUNNER_STATE, out
    try:
        try:
            pruned = log.prune()
            log.write({"event": "start", "pid": os.getpid(), "manual": bool(args.manual),
                       "python": str(paths.python), "core": str(paths.core),
                       "vault": str(paths.vault), "workdir": str(paths.workdir), "pruned_logs": pruned})
        except OSError as exc:
            out["runner_io"]["log_writable"] = False
            out.update(result="runner_io_error", detail="nothing was run",
                       error={"kind": "log_unwritable", "detail": type(exc).__name__})
            return EXIT_RUNNER_STATE, out
        out["runner_io"]["log_writable"] = True
        return _run_locked(paths, args, log, now_fn, out)
    finally:
        lock.release()


def _aggregate(jobs: dict) -> tuple[str, int]:
    statuses = {rec["status"] for rec in jobs.values() if rec["status"] != "not_due"}
    failed = statuses & {"failed", "not_started"}
    if "timeout" in statuses:
        code = EXIT_TIMEOUT
    elif failed:
        code = EXIT_FAILED
    elif "capped" in statuses:
        code = EXIT_CAPPED
    else:
        code = EXIT_OK
    if statuses == {"ok"}:
        return "ok", code
    if "unavailable" in statuses and not failed and "timeout" not in statuses:
        return ("unavailable" if statuses == {"unavailable"} else "partial"), EXIT_CAPPED
    if "ok" in statuses:
        return "partial", code
    return ("timeout" if "timeout" in statuses else "failed" if failed else "capped"), code


def _run_job(paths: Paths, args, env: dict, job: str, check_timeout: float, note,
             previous: dict, period: str) -> dict:
    """One job, one child, one verdict: exit 0 only counts once the stamp moved."""
    argv = [str(paths.python), *JOB_ARGV[job], "--vault", str(paths.vault)]
    rc, stdout, stderr = run_child(argv, env, paths.workdir, args.timeout)
    note({"event": "child", "job": job, "returncode": rc,
          "stdout": sanitize(stdout, STREAM_CAP), "stderr": sanitize(stderr, STREAM_CAP)})
    if rc is None:
        return {"status": "timeout", "detail": f"{job} killed after {args.timeout}s"}
    if rc != 0:
        return {"status": "failed", "detail": f"{job} exited {rc}"}
    code, report = run_check(str(paths.python), paths.vault, paths.workdir, check_timeout,
                             core=paths.core, env=env)
    if code == EXIT_UNTRUSTED:
        return {"status": "failed", "detail": f"post-run check untrusted: {report.get('error')}"}
    stamped_today = (
        job == "promote"
        and previous.get("last_promote") != period
        and report.get("last_promote") == period
        and not report.get("promote_error")
    )
    if report[job] and not stamped_today:
        return {"status": "failed", "detail": f"{job} exited 0 but its run stamp did not advance"}
    return {"status": "ok"}


def _run_locked(paths: Paths, args, log: RunLog, now_fn, out: dict) -> tuple[int, dict]:
    io_state = out["runner_io"]

    def note(record: dict) -> None:
        try:
            log.write(record)
        except OSError:
            io_state["log_writable"] = False

    def save() -> bool:
        try:
            write_state(paths.state_dir, state)
        except OSError:
            io_state["state_writable"] = False
            return False
        io_state["state_writable"] = True
        return True

    state, problems = read_state(paths.state_dir)
    if problems:
        note({"event": "state_untrusted", "problems": problems})
        out.update(result="state_error",
                   detail="runner state is untrusted: nothing was run and the file was left as is; "
                          "repair or move it aside by hand",
                   error={"kind": "state_untrusted", "problems": problems,
                          "state_file": str(paths.state_dir / STATE_NAME)})
        return EXIT_RUNNER_STATE, out
    now = now_fn()
    state["heartbeat_at"] = _iso(now)

    def finish(result: str, code: int, **detail) -> tuple[int, dict]:
        statuses = {rec["status"] for rec in (detail.get("jobs") or {}).values()}
        state.update(last_result=result, last_exit_code=code, last_finished_at=_iso(now_fn()))
        if result in ("ok", "nothing_due"):
            state["last_healthy_at"] = _iso(now_fn())
            state["consecutive_failures"] = 0
            if result == "ok":
                state["last_success_at"] = _iso(now_fn())
        elif result == "untrusted" or statuses & {"failed", "timeout", "not_started"}:
            state["consecutive_failures"] = state.get("consecutive_failures", 0) + 1
        save()
        out.update(result=result, **detail)
        note({"event": "finish", "result": result, "exit_code": code, **detail})
        if io_state["state_writable"] is False or io_state["log_writable"] is False:
            out["error"] = {"kind": "runner_io", "detail": "runner log or state could not be written; "
                                                         "this run's outcome is not fully recorded"}
            code = EXIT_RUNNER_STATE
        return code, out

    ran, last = hermes_ran_today(args.hermes_state, now)
    if ran:
        return finish("blocked", EXIT_BLOCKED,
                      detail=f"Hermes promoter state updated today ({last}); refusing a second writer")
    env = child_env(paths)
    check_timeout = min(args.timeout, CHECK_TIMEOUT_S)
    code, report = run_check(str(paths.python), paths.vault, paths.workdir, check_timeout,
                             core=paths.core, env=env)
    if code == EXIT_UNTRUSTED:
        return finish("untrusted", EXIT_UNTRUSTED, detail=report.get("error"))
    out["missed"] = missed_view(report, state, now)
    if code == EXIT_OK:
        return finish("nothing_due", EXIT_OK)
    job_periods = periods(report, now)
    jobs: dict = {}
    for job in JOBS:
        if not report[job]:
            jobs[job] = {"status": "not_due"}
            continue
        if io_state["log_writable"] is False:
            jobs[job] = {"status": "not_started", "detail": "run log not writable"}
            continue
        allowed, why = job_allowed(state, job, job_periods[job], now_fn(), args.manual)
        if not allowed:
            jobs[job] = {"status": "capped", "detail": why}
            continue
        record_attempt(state, job, job_periods[job], now_fn())
        if not save():   # an attempt that cannot be recorded is never started
            jobs[job] = {"status": "not_started", "detail": "runner state not writable"}
            return finish(*_aggregate(jobs), jobs=jobs)
        jobs[job] = _run_job(paths, args, env, job, check_timeout, note, report, job_periods[job])
        settle_attempt(state, job, jobs[job]["status"])
        if not save():
            return finish(*_aggregate(jobs), jobs=jobs)
    return finish(*_aggregate(jobs), jobs=jobs)


# --------------------------------------------------------------------------
# Task Scheduler definition draft (printed, never registered)
# --------------------------------------------------------------------------

TASK_URI = r"\UnifiedMemory\Lifecycle"


def _task_interpreter(python: Path) -> Path:
    windowless = python.with_name("pythonw.exe")
    return windowless if windowless.is_file() else python


def render_task_xml(paths: Paths, args, today: dt.date | None = None) -> str:
    today = today or dt.date.today()
    daily = today + dt.timedelta(days=1)
    monday = today + dt.timedelta(days=(7 - today.weekday()) % 7 or 7)
    user = "\\".join(filter(None, (os.environ.get("USERDOMAIN"), os.environ.get("USERNAME")))) or "USER"
    argv = [str(Path(__file__).resolve()), "--run", "--python", str(paths.python),
            "--core", str(paths.core), "--vault", str(paths.vault), "--config", str(paths.config),
            "--workdir", str(paths.workdir), "--log-dir", str(paths.log_dir),
            "--state-dir", str(paths.state_dir), "--timeout", str(int(args.timeout)),
            "--lock-timeout", str(int(args.lock_timeout))]
    if args.hermes_state:
        argv += ["--hermes-state", str(Path(args.hermes_state).resolve())]
    # Two jobs in sequence, each with a hard child timeout and a post-check, plus
    # the pre-check, the lock wait and slack.
    budget = (len(JOBS) * args.timeout + args.lock_timeout
              + (len(JOBS) + 1) * min(args.timeout, CHECK_TIMEOUT_S) + 300)
    limit = f"PT{math.ceil(budget / 60)}M"
    x = lambda value: escape(str(value))  # noqa: E731
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Author>{x(user)}</Author>
    <Description>Unified memory lifecycle: daily promote, weekly forget, each with its own budget of at most one catch-up per period. Runs setup/lifecycle_runner.py --run.</Description>
    <URI>{x(TASK_URI)}</URI>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{daily.isoformat()}T03:00:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
    <CalendarTrigger>
      <StartBoundary>{monday.isoformat()}T04:15:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByWeek><DaysOfWeek><Monday /></DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek>
    </CalendarTrigger>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{x(user)}</UserId>
      <Delay>PT10M</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{x(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>{limit}</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{x(_task_interpreter(paths.python))}</Command>
      <Arguments>{x(subprocess.list2cmdline(argv))}</Arguments>
      <WorkingDirectory>{x(paths.workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="independent lifecycle launcher (P2; registers nothing)")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="read-only: what is due")
    mode.add_argument("--dry-run", action="store_true", help="read-only: preview on a scratch copy")
    mode.add_argument("--run", action="store_true", help="run what is due (single instance)")
    mode.add_argument("--run-maintenance", action="store_true", help="run archive-handoff/backfill/queue-digest/drift once (no schedule)")
    mode.add_argument("--print-task-xml", action="store_true", help="print the task draft; registers nothing")
    for flag in ("--python", "--core", "--vault", "--config", "--workdir", "--log-dir"):
        ap.add_argument(flag, required=True)
    ap.add_argument("--state-dir", default=None, help="heartbeat/lock directory (default: --log-dir)")
    ap.add_argument("--timeout", type=float, default=1800.0, help="child timeout, seconds")
    ap.add_argument("--lock-timeout", type=float, default=60.0, help="seconds to wait for the instance lock")
    ap.add_argument("--hermes-state", default=None, help="Hermes promoter state (read-only double-writer gate)")
    ap.add_argument("--manual", action="store_true", help="--run only: ignore the attempt budget and backoff")
    return ap


def _emit(payload: dict) -> None:
    if sys.stdout is None:   # pythonw.exe under Task Scheduler
        return
    with contextlib.suppress(AttributeError):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(_scrub(payload), ensure_ascii=False, indent=2))


def task_xml_bytes(text: str) -> bytes:
    """UTF-16 with a BOM, as the declaration says; refuse anything a parser rejects."""
    data = text.encode("utf-16")
    ET.fromstring(data)
    return data


def _write_task_xml(text: str) -> int:
    try:
        data = task_xml_bytes(text)
    except ET.ParseError as exc:
        _emit({"mode": "print-task-xml", "exit_code": EXIT_UNTRUSTED,
               "problems": [f"task XML does not parse: {exc}"]})
        return EXIT_UNTRUSTED
    stream = getattr(sys.stdout, "buffer", None)
    if stream is None:   # no byte stream: never fall back to re-encoded text
        return EXIT_UNTRUSTED
    sys.stdout.flush()
    stream.write(data)
    stream.flush()
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    paths, problems = resolve_paths(args)
    if problems:
        if args.run and not any("--log-dir" in p or "--state-dir" in p for p in problems):
            with contextlib.suppress(OSError):
                RunLog(paths.log_dir).write({"event": "config_error", "problems": problems})
        mode = ("run" if args.run else "run-maintenance" if args.run_maintenance
                else "dry-run" if args.dry_run else "print-task-xml" if args.print_task_xml else "check")
        _emit({"mode": mode, "exit_code": EXIT_UNTRUSTED, "problems": problems})
        return EXIT_UNTRUSTED
    if args.print_task_xml:
        _, state_problems = read_state(paths.state_dir)
        if state_problems:
            _emit({"mode": "print-task-xml", "exit_code": EXIT_RUNNER_STATE,
                   "runner_state_problems": state_problems})
            return EXIT_RUNNER_STATE
        return _write_task_xml(render_task_xml(paths, args))
    now = dt.datetime.now()
    if args.check:
        code, out = do_check(paths, args, now)
    elif args.dry_run:
        code, out = do_dry_run(paths, args, now)
    elif args.run_maintenance:
        code, out = do_run_maintenance(paths, args)
    else:
        code, out = do_run(paths, args)
    out["exit_code"] = code
    _emit(out)
    return code


if __name__ == "__main__":
    sys.exit(main())
