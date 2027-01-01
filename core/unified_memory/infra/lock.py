# -*- coding: utf-8 -*-
"""Per-vault advisory file lock (moved verbatim from common.py, B1).

Four call paths rewrite canonical notes (promote / demote / repair / backfill),
all through the one executor ``infra.vault.apply``; every one of them takes the
same per-vault ``file_lock`` — see ``core/tests/test_write_lock.py``, which
runs them concurrently against one vault and fails if any of them forgets.
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager
from importlib import import_module
from pathlib import Path

_guard_api = import_module("msvcrt" if os.name == "nt" else "fcntl")

LOCK_FILE = ".lock"
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_INVALID_PARAMETER = 87
_STILL_ACTIVE = 259

_THREAD_LOCKS: dict[str, threading.Lock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock_for(vault: Path) -> threading.Lock:
    key = str(vault.expanduser().resolve())
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(key, threading.Lock())


def _remove_lock(lock_path: Path, owner_token: str, retries: int = 20, delay: float = 0.05) -> None:
    """Recheck ownership on every attempt, including after Windows sharing violations."""
    for attempt in range(retries + 1):
        try:
            if _read_lock_fields(lock_path).get("token") == owner_token:
                lock_path.unlink(missing_ok=True)
            return
        except PermissionError:
            if attempt == retries:
                raise
            time.sleep(delay)


def _read_lock_fields(lock_path: Path) -> dict:
    """Parse ``pid=… token=…`` from the lock file; may raise on read/decode."""
    return dict(
        item.split("=", 1)
        for item in lock_path.read_text(encoding="utf-8").split()
        if "=" in item
    )


def _windows_pid_alive(pid: int) -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    kernel32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        # No such process -> ERROR_INVALID_PARAMETER; anything else (access
        # denied) means it exists.
        return ctypes.get_last_error() != _ERROR_INVALID_PARAMETER
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _owner_alive(pid: int) -> bool:
    """True if a process with ``pid`` exists.

    POSIX: signal-0 probe. Windows has no signal 0 — ``os.kill(pid, 0)`` sends
    CTRL_C_EVENT there and raises the same OSError for a dead pid as for any
    other failure, so a crashed owner's lock was never recovered — query the
    process instead. An unparsable/zero pid counts as alive (the lock may be
    mid-creation).
    """
    if pid <= 0:
        return True
    if os.name == "nt":
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True


def _recover_stale_or_corrupt(lock_path: Path) -> bool:
    """True → retry acquisition now; False → keep waiting.

    A partially-created or corrupt lock is never removed while fresh; after
    ten minutes no owner can safely rely on it.
    """
    try:
        if time.time() - lock_path.stat().st_mtime > 600:
            lock_path.unlink(missing_ok=True)
            return True
    except FileNotFoundError:
        # The lock vanished mid-check — retry the open immediately.
        return True
    return False


def _wait_notice(lock_path: Path, timeout_s: float, waiting_reported: bool) -> bool:
    """Print the one-time wait notice; returns the (possibly flipped) flag."""
    if waiting_reported:
        return waiting_reported
    print(
        f"waiting for lock {lock_path} (held by another writer, "
        f"up to {timeout_s:g}s)...",
        file=sys.stderr,
    )
    return True


def _wait_for_retry(lock_path: Path, deadline: float, timeout_s: float, poll_s: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining > 0:
        time.sleep(min(poll_s, remaining))
    if time.monotonic() >= deadline:
        raise TimeoutError(
            f"could not acquire {lock_path} within {timeout_s}s — another "
            "promoter/writer holds the lock"
        )


@contextmanager
def _handoff_lock(lock_path: Path, deadline: float, timeout_s: float, poll_s: float):
    """Never unlink the guard: all contenders must lock the same file."""
    guard_path = lock_path.with_name(lock_path.name + ".guard")
    guard_fd = os.open(guard_path, os.O_CREAT | os.O_RDWR, 0o666)
    try:
        while True:
            try:
                if os.name == "nt":
                    _guard_api.locking(guard_fd, _guard_api.LK_NBLCK, 1)
                else:
                    _guard_api.flock(guard_fd, _guard_api.LOCK_EX | _guard_api.LOCK_NB)
                break
            except (BlockingIOError, PermissionError):
                _wait_for_retry(lock_path, deadline, timeout_s, poll_s)
        yield
    finally:
        os.close(guard_fd)


def _try_acquire(lock_path: Path, owner_token: str) -> bool:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(lock_path, flags)
    except FileExistsError:
        try:
            pid = int(_read_lock_fields(lock_path).get("pid", ""))
            if not 0 < pid <= (0xFFFFFFFF if os.name == "nt" else 0x7FFFFFFF):
                raise ValueError("invalid lock owner")
        except (FileNotFoundError, ValueError, UnicodeDecodeError):
            if not _recover_stale_or_corrupt(lock_path):
                return False
        else:
            if _owner_alive(pid):
                return False
            lock_path.unlink(missing_ok=True)
        fd = os.open(lock_path, flags)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(f"pid={os.getpid()} token={owner_token}\n")
        handle.flush()
    return True


def _release_lock(lock_path: Path, owner_token: str, timeout_s: float, poll_s: float) -> None:
    """Prefer a guarded release, but never strand a live writer on guard timeout.

    The local mutex is still held and reclaimers cannot replace a live owner's
    file. Only this owner can make the path available to the next writer.
    """
    deadline = time.monotonic() + timeout_s
    with ExitStack() as stack:
        try:
            stack.enter_context(_handoff_lock(lock_path, deadline, timeout_s, poll_s))
        except TimeoutError:
            pass
        _remove_lock(lock_path, owner_token)


@contextmanager
def file_lock(vault: Path, timeout_s: float = 30.0, poll_s: float = 0.5):
    """Exclusive lock file at <vault>/.lock; times out with a clear error.

    The lock is advisory: every writer in this package takes it before
    touching canonical files. A lock from a dead process is recovered; a live
    process keeps ownership even when a long operation outlasts the old
    stale-file threshold.
    """
    lock_path = vault / LOCK_FILE
    thread_lock = _thread_lock_for(vault)
    deadline = time.monotonic() + timeout_s
    if not thread_lock.acquire(timeout=max(0.0, timeout_s)):
        raise TimeoutError(
            f"could not acquire in-process lock for {vault} within {timeout_s}s"
        )
    waiting_reported = False
    owner_token = uuid.uuid4().hex
    try:
        while True:
            try:
                with _handoff_lock(lock_path, deadline, timeout_s, poll_s):
                    if _try_acquire(lock_path, owner_token):
                        break
                waiting_reported = _wait_notice(lock_path, timeout_s, waiting_reported)
            except (PermissionError, FileExistsError):
                pass
            _wait_for_retry(lock_path, deadline, timeout_s, poll_s)
        completed = False
        try:
            yield
            completed = True
        finally:
            try:
                _release_lock(lock_path, owner_token, timeout_s, poll_s)
            except (FileNotFoundError, UnicodeDecodeError, PermissionError):
                pass
            except Exception:
                if completed:
                    raise
    finally:
        thread_lock.release()
