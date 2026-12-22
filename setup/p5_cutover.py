#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""P5 deployable cutover bundle: install, verify, preflight, rollback.

The bundle is a directory with:
  runtime/                       fixed runtime_layout root (installed release)
  launcher/                      copied lifecycle scripts
  hermes/                        copied P5 cron entry
  config/memory.yaml             operator-written, copied by this script
  manifest.json                  versions, hashes and cutover conditions

Nothing here registers a task, changes production, or runs production
lifecycle commands. It only prepares/verifies a bundle or restores a backup
made by this script.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE_VERSION = "0.4.0"
PLUGIN_VERSION = "0.16.0"
FILES = {
    "launcher/lifecycle_runner.py": "setup/lifecycle_runner.py",
    "launcher/lifecycle_check.py": "setup/lifecycle_check.py",
    "launcher/runtime_layout.py": "setup/runtime_layout.py",
    "hermes/cutover_entry.py": "integrations/hermes/cutover_entry.py",
    "hermes/tdai_bridge.py": "integrations/hermes/tdai_bridge.py",
    "p5_cutover.py": "setup/p5_cutover.py",
    "plugin/package.json": "package.json",
    "plugin/dsh.plugin.json": "dsh.plugin.json",
    "plugin/lib/index.js": "lib/index.js",
    "plugin/lib/utils.js": "lib/utils.js",
    "plugin/lib/client-ui.js": "lib/client-ui.js",
}
CONFIG = "config/memory.yaml"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(bundle: Path) -> dict:
    return {
        "schema": 1,
        "core_version": CORE_VERSION,
        "plugin_version": PLUGIN_VERSION,
        "files": {rel: sha256(bundle / rel) for rel in (*FILES, CONFIG)},
        "conditions": {
            "dsh_catchup_mode": "check",
            "hermes_legacy_canonical_calls": "disabled",
            "windows_task_registration": "forbidden",
        },
    }


def _stage(bundle: Path, source_repo: Path, config: Path) -> dict:
    (bundle / "launcher").mkdir(parents=True)
    (bundle / "hermes").mkdir(parents=True)
    (bundle / "config").mkdir(parents=True)
    for rel, src in FILES.items():
        dest = bundle / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_repo / src, dest)
    shutil.copyfile(config, bundle / CONFIG)
    proc = subprocess.run(
        [sys.executable, "-B", str(bundle / "launcher/runtime_layout.py"), "install",
         "--root", str(bundle / "runtime"), "--source-repo", str(source_repo), "--json"],
        capture_output=True, text=True, encoding="utf-8",
    )
    if proc.returncode != 0:
        raise ValueError("runtime install failed")
    data = manifest(bundle)
    data["runtime"] = json.loads(proc.stdout)
    release = data["runtime"]["release"]
    data["runtime_manifest_sha256"] = sha256(bundle / "runtime" / "releases" / release / "MANIFEST.json")
    (bundle / "manifest.json").write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                                           encoding="utf-8", newline="\n")
    return data


def install(bundle: Path, source_repo: Path, config: Path) -> dict:
    if bundle.exists():
        raise ValueError("bundle root must not exist")
    bundle.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".p5-install-", dir=bundle.parent) as tmp:
        staged = Path(tmp) / "bundle"
        data = _stage(staged, source_repo, config)
        if not verify(staged)["ok"]:
            raise ValueError("staged bundle did not verify")
        staged.rename(bundle)
    return data


def verify(bundle: Path) -> dict:
    data = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    if data.get("schema") != 1 or set(data.get("files", {})) != {*FILES, CONFIG}:
        return {"ok": False, "mismatches": ["manifest.json"]}
    mismatches = [rel for rel, digest in data["files"].items()
                  if not (bundle / rel).is_file() or sha256(bundle / rel) != digest]
    if mismatches:
        return {"ok": False, "mismatches": mismatches}
    runtime_state = json.loads((bundle / "runtime/runtime.json").read_text(encoding="utf-8"))
    if runtime_state.get("current") != data["runtime"]["release"]:
        return {"ok": False, "mismatches": ["runtime/runtime.json"]}
    release_manifest = bundle / "runtime" / "releases" / runtime_state["current"] / "MANIFEST.json"
    if not release_manifest.is_file() or sha256(release_manifest) != data["runtime_manifest_sha256"]:
        return {"ok": False, "mismatches": ["runtime release manifest"]}
    proc = subprocess.run(
        [sys.executable, "-B", str(bundle / "launcher/runtime_layout.py"), "verify",
         "--root", str(bundle / "runtime"), "--json"],
        capture_output=True, text=True, encoding="utf-8",
    )
    runtime = json.loads(proc.stdout) if proc.stdout.strip() else {}
    return {"ok": proc.returncode == 0 and not mismatches,
            "mismatches": mismatches, "runtime": runtime, "manifest": data}


def preflight(bundle: Path, vault: Path, config: Path, hermes_state: Path | None) -> dict:
    report = verify(bundle)
    if not report["ok"]:
        return {"ok": False, "verify": report}
    if sha256(config) != report["manifest"]["files"][CONFIG]:
        return {"ok": False, "error": "config does not match bundle"}
    argv = [sys.executable, "-B", str(bundle / "launcher/lifecycle_runner.py"), "--check",
            "--python", sys.executable, "--core", str(bundle / "runtime"),
            "--vault", str(vault), "--config", str(config), "--workdir", str(bundle),
            "--log-dir", str(bundle / "logs"), "--state-dir", str(bundle / "state")]
    if hermes_state is not None:
        argv += ["--hermes-state", str(hermes_state)]
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8")
    checked = json.loads(proc.stdout)
    return {"ok": proc.returncode in (0, 10) and not checked.get("double_writer_risk"),
            "check_exit": proc.returncode, "check": checked}


def rollback(bundle: Path, backup: Path) -> dict:
    if bundle == backup or bundle in backup.parents or backup in bundle.parents or not verify(backup)["ok"]:
        raise ValueError("invalid or unverified bundle backup")
    with tempfile.TemporaryDirectory(prefix=".p5-rollback-", dir=bundle.parent) as tmp:
        target = bundle.with_name(f"{bundle.name}.before-rollback-{uuid.uuid4().hex[:8]}")
        staged = Path(tmp) / "restore"
        shutil.copytree(backup, staged)
        if not verify(staged)["ok"]:
            raise ValueError("staged backup did not verify")
        if bundle.exists():
            bundle.rename(target)
        try:
            staged.rename(bundle)
        except OSError:
            if target.exists():
                target.rename(bundle)
            raise
    return {"restored": str(bundle), "from": str(backup),
            "previous": str(target) if target.exists() else None}


def bind(bundle: Path, args) -> dict:
    verified = verify(bundle)
    if not verified["ok"]:
        return verified
    vault, config = args.vault.absolute(), bundle / CONFIG
    names = ("legacy_promoter", "legacy_cron", "openclaw_pull", "openclaw_publish", "archive_writer")
    externals = {name: getattr(args, name).resolve() for name in names}
    pins = dict(zip(names, (v.lower() for v in args.external_sha256), strict=True))
    if any(sha256(path) != pins[name] for name, path in externals.items()):
        raise ValueError("external script fingerprint did not match")
    executables = {name: getattr(args, name).resolve() for name in ("python", "external_python")}
    if not all(path.is_file() for path in executables.values()):
        raise ValueError("interpreter missing")
    core = bundle / "runtime" / "releases" / verified["manifest"]["runtime"]["release"] / "code"
    binding = {"vault": str(vault), "core": str(core), "config": str(config),
               **{name: str(path) for name, path in {**externals, **executables}.items()},
               "external_sha256": pins,
               "tdai_since": args.tdai_since or dt.datetime.now().isoformat(timespec="seconds")}
    wrapper = args.wrapper.absolute()
    entry = bundle / "hermes/cutover_entry.py"
    expected = sha256(bundle / "manifest.json")
    verifier_sha = verified["manifest"]["files"]["p5_cutover.py"]
    payload = json.dumps(binding, ensure_ascii=False)
    lines = ["# -*- coding: utf-8 -*-", "import hashlib, subprocess, sys", "from pathlib import Path",
             f"root = Path({str(bundle)!r})",
             f"if hashlib.sha256((root / 'manifest.json').read_bytes()).hexdigest() != {expected!r}:",
             "    sys.exit('P5 bundle manifest changed')",
             f"if hashlib.sha256((root / 'p5_cutover.py').read_bytes()).hexdigest() != {verifier_sha!r}:",
             "    sys.exit('P5 verifier changed')",
             f"python = {str(executables['python'])!r}",
             "if subprocess.run([python, '-B', str(root / 'p5_cutover.py'), 'verify', '--bundle', str(root)], capture_output=True).returncode:",
             "    sys.exit('P5 bundle verification failed')",
             "if sys.argv[1:] not in ([], ['--probe']):",
             "    sys.exit('unexpected arguments')",
             f"sys.exit(subprocess.call([python, '-B', {str(entry)!r}, '--binding', {payload!r}, '--json', *sys.argv[1:]]))", ""]
    with wrapper.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines))
    return {"ok": True, "wrapper": str(wrapper), "core": str(core), "manifest_sha256": expected}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="P5 deployable cutover bundle")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("install"); p.add_argument("--bundle", type=Path, required=True); p.add_argument("--source-repo", type=Path, default=REPO); p.add_argument("--config", type=Path, required=True)
    p = sub.add_parser("verify"); p.add_argument("--bundle", type=Path, required=True)
    p = sub.add_parser("preflight"); p.add_argument("--bundle", type=Path, required=True); p.add_argument("--vault", type=Path, required=True); p.add_argument("--config", type=Path, required=True); p.add_argument("--hermes-state", type=Path)
    p = sub.add_parser("rollback"); p.add_argument("--bundle", type=Path, required=True); p.add_argument("--backup", type=Path, required=True)
    p = sub.add_parser("bind", help="generate a no-argument Hermes script without modifying a cron job")
    for name in ("bundle", "vault", "wrapper", "python", "external-python", "legacy-promoter",
                 "legacy-cron", "openclaw-pull", "openclaw-publish", "archive-writer"):
        p.add_argument(f"--{name}", type=Path, required=True)
    p.add_argument("--external-sha256", nargs=5, required=True,
                   metavar=("PROMOTER", "CRON", "PULL", "PUBLISH", "ARCHIVE"))
    p.add_argument("--tdai-since", type=lambda value: dt.datetime.fromisoformat(value).isoformat())
    args = ap.parse_args(argv)
    try:
        bundle = args.bundle.resolve()
        if args.cmd == "install":
            out = install(bundle, args.source_repo.resolve(), args.config.resolve())
        elif args.cmd == "verify":
            out = verify(bundle)
        elif args.cmd == "preflight":
            out = preflight(bundle, args.vault, args.config, args.hermes_state)
        elif args.cmd == "bind":
            out = bind(bundle, args)
        else:
            out = rollback(bundle, args.backup.resolve())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        out = {"ok": False, "error": type(exc).__name__}
    print(json.dumps(out, ensure_ascii=False, sort_keys=True))
    return 0 if out.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
