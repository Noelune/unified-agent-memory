# -*- coding: utf-8 -*-
"""Shared fixtures for the P3 tests (temp roots only; nothing real is touched).

Every test builds its own root under the system temp dir:

    <root>/home       fake HOME / USERPROFILE / APPDATA (no ~/.hermes, no ~/.dsh,
                      no secrets.yaml, no ~/.unified-memory.yaml)
    <root>/vault      a vault created from vault-template/
    <root>/index  /journal  /state  /hook   core's derived state, outside the vault
    <root>/net        sitecustomize that refuses every socket and logs the attempt

``child_env`` is a minimal environment (no inherited PATH entries, keys or
UNIFIED_MEMORY_* variables); ``run_cli`` spawns ``python -S`` running
``unified_memory.memory`` (or another module) with it. ``snapshot`` records every file's bytes and
mtime plus every directory, so a "read-only" command that rewrote identical
bytes, created a file or created an empty directory is caught.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
TESTS = HERE.parent
CORE = TESTS.parent
REPO = CORE.parent
for _p in (str(CORE), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_common  # noqa: E402,F401  (arms the temp-home guard)
from unified_memory.app.system import init_vault  # noqa: E402
from unified_memory.infra import config as infra_config  # noqa: E402
from unified_memory.infra import journal as infra_journal  # noqa: E402
from unified_memory.infra import taskqueue as infra_taskqueue  # noqa: E402
from unified_memory.infra.providers import embed as infra_embed  # noqa: E402
from unified_memory import memory as mem_mod  # noqa: E402
from unified_memory.surface import cli as surface_cli  # noqa: E402

CTX = "50-Agent-Context"
SEED_PREF = "- 用户偏好：回复保持简洁，先给结论再给细节（写入 2026-12-01｜来源：seed）\n"
SEED_ENV = "- 同步端口为 8443（写入 2026-12-01｜来源：seed）\n"
NEW_FACTS = [
    "用户偏好：默认使用简体中文回答技术问题",
    "常用路径：项目目录固定在 D:\\proj\\demo 下",
]
DUPLICATE_FACT = "用户偏好：回复保持简洁，先给结论再给细节"
UNCLASSIFIED_FACT = "当前团队周会长期固定在每周三上午举行"
CONFLICT_FACT = "用户偏好：回复保持冗长，先给细节再给结论"
STALE_FACT = "临时会议纪要备忘"
STALE_LINE = f"- {STALE_FACT}（写入 2020-01-01｜来源：Agent提交区/x-1.md）\n"
DAILY = (
    "# 2026-12-22\n\n## 10:00:00 turn `0123456789abcdef0123`\n\n"
    "### 候选长期事实 / 待整理重点\n- 默认配置目录固定在 C:\\cfg\\demo 下\n"
)

SITECUSTOMIZE = '''
import atexit, os, socket, sys
_log = os.environ.get("P3_NET_LOG")
def _deny(*a, **k):
    if _log:
        with open(_log, "a", encoding="utf-8") as fh:
            fh.write("network attempt\\n")
    raise OSError("network disabled by the P3 test harness")
socket.socket.connect = _deny
socket.socket.connect_ex = _deny
socket.create_connection = _deny
socket.getaddrinfo = _deny
_mods = os.environ.get("P3_MODULE_LOG")
if _mods:
    def _dump():
        files = sorted({getattr(m, "__file__", None) or "" for m in list(sys.modules.values())} - {""})
        with open(_mods, "a", encoding="utf-8") as fh:
            fh.write("\\n".join(files) + "\\n")
    atexit.register(_dump)
'''

# Children run with ``python -S``: no site module, so no site-packages (PyYAML,
# .pth hooks) — what loads is the stdlib, core/ and the socket blocker only.
BOOT_MODULE = ("import runpy, sys, sitecustomize; m = sys.argv[1]; sys.argv = [m] + sys.argv[2:]; "
               "runpy.run_module(m, run_name='__main__', alter_sys=True)")
BOOT_SCRIPT = ("import runpy, sys, sitecustomize; p = sys.argv[1]; sys.argv = sys.argv[1:]; "
               "runpy.run_path(p, run_name='__main__')")


class Root:
    """One isolated temp world for a test."""

    def __init__(self, prefix: str = "p3-"):
        self.path = Path(tempfile.mkdtemp(prefix=prefix))
        for name in ("home", "index", "journal", "state", "hook", "net", "tmp"):
            (self.path / name).mkdir()
        (self.path / "net" / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8", newline="\n")
        self.vault = self.path / "vault"
        self.config = self.path / "memory.yaml"
        self.net_log = self.path / "net-attempts.log"
        self.module_log = self.path / "modules.log"

    def cleanup(self) -> None:
        shutil.rmtree(self.path, ignore_errors=True)

    # ---- environment -------------------------------------------------------

    def pin_in_process(self, testcase) -> None:
        """Point this process's core state at the root (restored on cleanup)."""
        saved = (mem_mod.INDEX_DB, infra_journal.JOURNAL_BASE, infra_taskqueue.STATE_BASE,
                 infra_embed.SECRETS_PATH, dict(os.environ))
        mem_mod.INDEX_DB = self.path / "index" / "index.db"
        infra_journal.JOURNAL_BASE = self.path / "journal"
        infra_taskqueue.STATE_BASE = self.path / "state"
        infra_embed.SECRETS_PATH = self.path / "home" / "no-secrets.yaml"
        os.environ.update({
            "UNIFIED_MEMORY_INDEX_DB": str(mem_mod.INDEX_DB),
            "UNIFIED_MEMORY_JOURNAL_DIR": str(self.path / "journal"),
            "UNIFIED_MEMORY_STATE_DIR": str(self.path / "state"),
            "UNIFIED_MEMORY_HOOK_STATE": str(self.path / "hook"),
            "UNIFIED_MEMORY_VAULT": str(self.vault),
        })
        for key in ("UNIFIED_MEMORY_CONFIG", "SILICONFLOW_API_KEY"):
            os.environ.pop(key, None)
        infra_config.clear_config_override()

        def restore():
            (mem_mod.INDEX_DB, infra_journal.JOURNAL_BASE, infra_taskqueue.STATE_BASE,
             infra_embed.SECRETS_PATH) = saved[:4]
            os.environ.clear()
            os.environ.update(saved[4])
            infra_config.clear_config_override()

        testcase.addCleanup(restore)

    def child_env(self, *, pythonpath: Path | None = None, extra: dict | None = None) -> dict:
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        home = str(self.path / "home")
        env = {
            "SystemRoot": system_root, "WINDIR": system_root,
            "PATH": os.pathsep.join([str(Path(sys.executable).parent), str(Path(system_root) / "System32")]),
            "TEMP": str(self.path / "tmp"), "TMP": str(self.path / "tmp"),
            "USERPROFILE": home, "HOME": home, "APPDATA": home, "LOCALAPPDATA": home,
            "HOMEDRIVE": Path(home).drive, "HOMEPATH": home[len(Path(home).drive):],
            "PYTHONPATH": os.pathsep.join([str(self.path / "net"), str(pythonpath or CORE)]),
            "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
            "UNIFIED_MEMORY_INDEX_DB": str(self.path / "index" / "index.db"),
            "UNIFIED_MEMORY_JOURNAL_DIR": str(self.path / "journal"),
            "UNIFIED_MEMORY_STATE_DIR": str(self.path / "state"),
            "UNIFIED_MEMORY_HOOK_STATE": str(self.path / "hook"),
            "P3_NET_LOG": str(self.net_log),
            "P3_MODULE_LOG": str(self.module_log),
        }
        env.update(extra or {})
        return env

    def run_cli(self, *args: str, env: dict | None = None, pythonpath: Path | None = None,
                module: str = "unified_memory.memory", timeout: float = 120) -> tuple[int, str, str]:
        proc = subprocess.run(
            [sys.executable, "-S", "-c", BOOT_MODULE, module, *args],
            cwd=str(self.path / "tmp"), env=env or self.child_env(pythonpath=pythonpath),
            capture_output=True, timeout=timeout,
        )
        return proc.returncode, proc.stdout.decode("utf-8", "replace"), proc.stderr.decode("utf-8", "replace")

    def run_script(self, code: str, *args: str, timeout: float = 120) -> tuple[int, str, str]:
        """Run ``code`` as a script in a child with ``child_env`` (for crash injection)."""
        script = self.path / "tmp" / "child_script.py"
        script.write_text(code, encoding="utf-8", newline="\n")
        proc = subprocess.run([sys.executable, "-S", "-c", BOOT_SCRIPT, str(script), *args], cwd=str(self.path / "tmp"),
                              env=self.child_env(), capture_output=True, timeout=timeout)
        script.unlink()
        return proc.returncode, proc.stdout.decode("utf-8", "replace"), proc.stderr.decode("utf-8", "replace")

    # ---- vault content -----------------------------------------------------

    def write_config(self, vault: Path | None = None, path: Path | None = None, extra: str = "") -> Path:
        path = path or self.config
        path.write_text(f"vault: {vault or self.vault}\n{extra}", encoding="utf-8", newline="\n")
        return path

    def seed(self, *, submissions: bool = True, daily: bool = True) -> Path:
        with redirect_stdout(io.StringIO()):
            init_vault(self.vault, persist_config=False)
        # The template is CRLF only because git autocrlf checked it out that
        # way; vault notes are LF (Obsidian), which byte-exact checks rely on.
        for note in self.vault.rglob("*.md"):
            raw = note.read_bytes()
            if b"\r\n" in raw:
                note.write_bytes(raw.replace(b"\r\n", b"\n"))
        ctx = self.vault / CTX
        prefs = ctx / "我的偏好摘要.md"
        prefs.write_text(prefs.read_text(encoding="utf-8") + SEED_PREF, encoding="utf-8", newline="\n")
        env_note = ctx / "常用路径与环境.md"
        env_note.write_text(env_note.read_text(encoding="utf-8") + SEED_ENV, encoding="utf-8", newline="\n")
        if submissions:
            self.submit("codex-20261222-100000-01.md", NEW_FACTS + [DUPLICATE_FACT])
            self.submit("claude-20261222-100100-01.md", [UNCLASSIFIED_FACT, CONFLICT_FACT])
        if daily:
            archive = ctx / "会话归档"
            archive.mkdir(exist_ok=True)
            (archive / "2026-12-22.md").write_text(DAILY, encoding="utf-8", newline="\n")
        return self.vault

    def add_stale(self) -> Path:
        """An old, unprotected, never-cited fact: the one forget demotes."""
        note = self.vault / CTX / "UI审美准则.md"
        note.write_text(note.read_text(encoding="utf-8") + STALE_LINE, encoding="utf-8", newline="\n")
        return note

    def submit(self, name: str, facts: list[str]) -> Path:
        path = self.vault / CTX / "Agent提交区" / name
        path.write_text("".join(f"- {fact}\n" for fact in facts), encoding="utf-8", newline="\n")
        return path


def snapshot(*roots: Path) -> dict:
    """{relpath: (bytes, mtime_ns)} for files and {relpath/: None} for dirs."""
    out: dict = {}
    for root in roots:
        if not root.exists():
            out[f"{root.name}!absent"] = None
            continue
        for path in sorted(root.rglob("*")):
            rel = f"{root.name}/{path.relative_to(root).as_posix()}"
            if path.is_dir():
                out[rel + "/"] = None
            else:
                out[rel] = (path.read_bytes(), path.stat().st_mtime_ns)
    return out


def diff(before: dict, after: dict) -> list[str]:
    return sorted(k for k in set(before) | set(after) if before.get(k, "∅") != after.get(k, "∅"))


def run_main(*argv: str) -> tuple[int, str, str]:
    """``memory`` in-process: (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with redirect_stdout(out), redirect_stderr(err):
        try:
            surface_cli.main(list(argv))
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
            if not isinstance(exc.code, int) and exc.code is not None:
                err.write(str(exc.code))
    return code, out.getvalue(), err.getvalue()


def envelope(stdout: str) -> dict:
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    assert len(lines) == 1, f"expected one JSON line, got {len(lines)}: {stdout[:300]!r}"
    return json.loads(lines[0])
