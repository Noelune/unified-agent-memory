# -*- coding: utf-8 -*-
"""runtime_layout — fixed, verifiable release layout for the core runtime (P3).

Standard library only; no daemon, no scheduled task, no default location:
every command needs an explicit ``--root``. P3 only ever drills this against
temp directories — nothing here installs to %LOCALAPPDATA% or anywhere else
on its own.

    <root>/runtime.json                 {"layout", "current", "previous"}
    <root>/releases/<release>/MANIFEST.json
    <root>/releases/<release>/code/unified_memory/...    (copied from core/)
    <root>/releases/<release>/vault-template/...         (init's template)
    <root>/config/   operator-written memory.yaml (never created here; no secrets)
    <root>/state/  <root>/journal/  <root>/index/  <root>/logs/

The vault is NOT under the root: it is named by ``vault:`` in the config.
``<release>`` is ``<version>-<content sha256[:12]>``, so the same code always
gets the same id and a re-install is a no-op switch.

    install   copy into a staging dir, write + verify the manifest, rename into
              releases/, then switch runtime.json (current -> previous)
    verify    recompute every sha256; missing / modified / extra files fail
    rollback  verify the previous release, then swap current and previous
    status    runtime.json + per-release verification, read-only
    env       the environment a caller sets to run the current release
    run       ``run --root R -- ARGS``: ``python -S -m unified_memory.memory ARGS``
              with that env

Exit codes: 0 ok, 1 failed (verification / nothing to roll back to),
2 usage, 3 untrusted root (not a runtime root, corrupt runtime.json/manifest).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

LAYOUT = 1
REPO = Path(__file__).resolve().parents[1]
PACKAGE = "unified_memory"
SKIP_DIRS = {"__pycache__", ".git", ".obsidian"}
SKIP_SUFFIXES = {".pyc", ".pyo"}
STATE_DIRS = ("config", "state", "journal", "index", "logs")


class RuntimeLayoutError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_version(repo: Path) -> tuple[str, str]:
    """(pyproject version, unified_memory.__version__) — read, never imported."""
    pyproject = (repo / "core" / "pyproject.toml").read_text(encoding="utf-8")
    init = (repo / "core" / PACKAGE / "__init__.py").read_text(encoding="utf-8")
    version = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
    package = re.search(r'(?m)^__version__\s*=\s*"([^"]+)"', init)
    if not version:
        raise RuntimeLayoutError(1, "core/pyproject.toml has no version")
    return version.group(1), package.group(1) if package else ""


def _walk(base: Path, prefix: str) -> list[tuple[str, Path]]:
    out = []
    for path in sorted(base.rglob("*")):
        rel = path.relative_to(base)
        if any(part in SKIP_DIRS for part in rel.parts) or not path.is_file():
            continue
        if path.suffix in SKIP_SUFFIXES:
            continue
        out.append((f"{prefix}/{rel.as_posix()}", path))
    return out


def source_files(repo: Path) -> list[tuple[str, Path]]:
    files = _walk(repo / "core" / PACKAGE, f"code/{PACKAGE}")
    template = repo / "vault-template"
    if template.is_dir():
        files += _walk(template, "vault-template")
    return files


def build_manifest(repo: Path) -> dict:
    version, package_version = source_version(repo)
    files = [{"relpath": rel, "sha256": sha256_file(path), "size": path.stat().st_size}
             for rel, path in source_files(repo)]
    content = "\n".join(f"{f['relpath']}\t{f['sha256']}" for f in files)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return {"layout": LAYOUT, "name": "unified-agent-memory-core", "version": version,
            "package_version": package_version, "release": f"{version}-{digest[:12]}",
            "content_sha256": digest, "files": files}


def _atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _load_json(path: Path, what: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RuntimeLayoutError(3, f"{what} missing") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeLayoutError(3, f"{what} unreadable or not JSON") from None
    if not isinstance(data, dict):
        raise RuntimeLayoutError(3, f"{what} is not a JSON object")
    return data


def read_runtime(root: Path) -> dict:
    data = _load_json(root / "runtime.json", "runtime.json")
    if data.get("layout") != LAYOUT:
        raise RuntimeLayoutError(3, f"runtime.json layout {data.get('layout')!r} is not {LAYOUT}")
    return data


def verify_release(root: Path, release: str) -> dict:
    """Recompute every file hash of one release against its manifest."""
    rel_dir = root / "releases" / release
    manifest = _load_json(rel_dir / "MANIFEST.json", f"manifest of {release}")
    if manifest.get("release") != release:
        raise RuntimeLayoutError(3, f"manifest of {release} names release {manifest.get('release')!r}")
    expected = {f["relpath"]: f["sha256"] for f in manifest.get("files", [])}
    missing, modified = [], []
    for rel, digest in expected.items():
        path = rel_dir / rel
        if not path.is_file():
            missing.append(rel)
        elif sha256_file(path) != digest:
            modified.append(rel)
    present = {rel for rel, _p in _walk(rel_dir / "code", "code")}
    present |= {rel for rel, _p in _walk(rel_dir / "vault-template", "vault-template")} \
        if (rel_dir / "vault-template").is_dir() else set()
    extra = sorted(present - set(expected))
    ok = not (missing or modified or extra)
    return {"release": release, "version": manifest.get("version"), "ok": ok, "files": len(expected),
            "missing": missing, "modified": modified, "extra": extra}


def _check_root(root: Path) -> None:
    if not root.exists():
        return
    if (root / "runtime.json").exists():
        read_runtime(root)
        return
    if any(root.iterdir()):
        raise RuntimeLayoutError(3, "root exists, is not empty and has no runtime.json — refusing to install into it")


def install(root: Path, repo: Path = REPO) -> dict:
    _check_root(root)
    manifest = build_manifest(repo)
    release = manifest["release"]
    final = root / "releases" / release
    if not final.exists():
        staging = root / "releases" / f".staging-{uuid.uuid4().hex[:8]}"
        try:
            for rel, src in source_files(repo):
                dest = staging / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
            _atomic_json(staging / "MANIFEST.json", manifest)
            os.replace(staging, final)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    check = verify_release(root, release)
    if not check["ok"]:
        raise RuntimeLayoutError(1, f"release {release} failed verification; runtime.json unchanged")
    for name in STATE_DIRS:
        (root / name).mkdir(parents=True, exist_ok=True)
    state = read_runtime(root) if (root / "runtime.json").exists() else {"layout": LAYOUT, "current": None}
    switched = state.get("current") != release
    if switched:
        state = {"layout": LAYOUT, "current": release, "previous": state.get("current")}
        _atomic_json(root / "runtime.json", state)
    return {"release": release, "version": manifest["version"], "package_version": manifest["package_version"],
            "switched": switched, "current": state["current"], "previous": state.get("previous"),
            "files": check["files"]}


def rollback(root: Path) -> dict:
    state = read_runtime(root)
    previous = state.get("previous")
    if not previous:
        raise RuntimeLayoutError(1, "no previous release to roll back to")
    check = verify_release(root, previous)
    if not check["ok"]:
        raise RuntimeLayoutError(1, f"previous release {previous} failed verification; not switching")
    state = {"layout": LAYOUT, "current": previous, "previous": state.get("current")}
    _atomic_json(root / "runtime.json", state)
    return {"current": previous, "previous": state["previous"]}


def status(root: Path) -> dict:
    state = read_runtime(root)
    releases = sorted(p.name for p in (root / "releases").iterdir()
                      if p.is_dir() and not p.name.startswith(".")) if (root / "releases").is_dir() else []
    return {"current": state.get("current"), "previous": state.get("previous"),
            "releases": [verify_release(root, r) for r in releases]}


def runtime_env(root: Path) -> dict:
    """The variables that point core at this root. Values are paths only."""
    current = read_runtime(root).get("current")
    if not current:
        raise RuntimeLayoutError(1, "no current release")
    return {
        "PYTHONPATH": str(root / "releases" / current / "code"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "UNIFIED_MEMORY_CONFIG": str(root / "config" / "memory.yaml"),
        "UNIFIED_MEMORY_STATE_DIR": str(root / "state"),
        "UNIFIED_MEMORY_JOURNAL_DIR": str(root / "journal"),
        "UNIFIED_MEMORY_INDEX_DB": str(root / "index" / "index.db"),
        "UNIFIED_MEMORY_HOOK_STATE": str(root / "state" / "hook"),
    }


def run(root: Path, args: list[str], base_env: dict | None = None) -> int:
    env = dict(os.environ if base_env is None else base_env)
    env.update(runtime_env(root))
    return subprocess.run([sys.executable, "-S", "-m", "unified_memory.memory", *args], env=env).returncode


def _emit(result: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return
    for key, value in result.items():
        print(f"{key}: {value}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     epilog="exit codes: 0 ok, 1 failed, 2 usage, 3 untrusted root")
    parser.add_argument("command", choices=("install", "verify", "rollback", "status", "env", "run"))
    parser.add_argument("--root", required=True, help="runtime root (no default, by design)")
    parser.add_argument("--release", help="verify: a release other than the current one")
    parser.add_argument("--source-repo", default=str(REPO), help="install: repository to copy core from")
    parser.add_argument("--json", action="store_true")
    argv = list(sys.argv[1:] if argv is None else argv)
    rest = argv[argv.index("--") + 1:] if "--" in argv else []
    args = parser.parse_args(argv[:argv.index("--")] if "--" in argv else argv)
    root = Path(args.root).absolute()
    try:
        if args.command == "run":
            return run(root, rest)
        if args.command == "install":
            result = install(root, Path(args.source_repo))
        elif args.command == "verify":
            result = verify_release(root, args.release or read_runtime(root).get("current") or "")
        elif args.command == "rollback":
            result = rollback(root)
        elif args.command == "status":
            result = status(root)
        else:
            result = runtime_env(root)
    except RuntimeLayoutError as exc:
        _emit({"ok": False, "error": str(exc)}, args.json)
        return exc.code
    _emit(result, args.json)
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
