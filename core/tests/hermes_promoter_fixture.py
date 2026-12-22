# -*- coding: utf-8 -*-
"""Install and load an isolated Hermes promoter for the P1 adapter tests.

Two layers:

* default -- the synthetic fixture ``fixtures/hermes_promoter`` (always runs,
  needs no Hermes installation);
* opt-in real-script compatibility -- set ``UNIFIED_MEMORY_HERMES_PROMOTER``
  to the path of a COPY of a Hermes ``dream_memory_promoter.py`` whose
  directory also holds the local modules it imports.  The copy is copied
  again into each test's temporary Hermes home; the given path is only read.

Environment (Hermes home, vault, journal, fake TDAI endpoint and token) is
applied before the module is imported, because Hermes binds its paths and
token at import time.
"""
from __future__ import annotations

import importlib.util
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parents[1]
ADAPTER_DIR = REPO / "integrations" / "hermes"
FIXTURE_SCRIPT = TESTS / "fixtures" / "hermes_promoter" / "dream_memory_promoter.py"
REAL_PROMOTER_ENV = "UNIFIED_MEMORY_HERMES_PROMOTER"
PATH_ATTRS = (
    "VAULT", "HERMES_HOME", "STATE", "PENDING_FILE", "SUBMISSION_DIR", "SUBMISSION_DONE",
    "ARCHIVE_DIR", "INBOX", "CONFLICT_QUEUE", "ADJUDICATED_FILE", "CAPTURE_SCRIPT",
)

if str(ADAPTER_DIR) not in sys.path:
    sys.path.insert(0, str(ADAPTER_DIR))
if str(REPO / "core") not in sys.path:
    sys.path.insert(0, str(REPO / "core"))

import promoter_wiring  # noqa: E402


def promoter_source() -> Path:
    explicit = os.environ.get(REAL_PROMOTER_ENV)
    if not explicit:
        return FIXTURE_SCRIPT
    path = Path(explicit).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"{REAL_PROMOTER_ENV} does not point to a file")
    return path


def layer() -> str:
    return "real-script copy" if os.environ.get(REAL_PROMOTER_ENV) else "synthetic fixture"


def make_root(prefix: str) -> Path:
    root = Path(tempfile.mkdtemp(prefix=prefix))
    shutil.copytree(REPO / "vault-template", root / "vault")
    (root / "hermes" / "scripts").mkdir(parents=True)
    return root


def isolated_env(root: Path, **extra: str) -> dict:
    return {
        "HERMES_HOME": str(root / "hermes"),
        "OBSIDIAN_VAULT_PATH": str(root / "vault"),
        "TDAI_GATEWAY_URL": "http://127.0.0.1:9",
        "TDAI_GATEWAY_API_KEY": "fixture-fake-token",
        "TDAI_MEMORY_SERVICE_ID": "fixture",
        "UNIFIED_MEMORY_JOURNAL_DIR": str(root / "journal"),
        **extra,
    }


def assert_within(path: Path, root: Path) -> None:
    """Raise ValueError unless ``path`` resolves inside ``root``."""
    Path(path).resolve().relative_to(Path(root).resolve())


def _local_imports(text: str, source_dir: Path) -> set[str]:
    pattern = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_]\w*)", re.M)
    found: set[str] = set()
    queue = [text]
    while queue:
        for name in pattern.findall(queue.pop()):
            candidate = source_dir / f"{name}.py"
            if name in found or not candidate.is_file():
                continue
            found.add(name)
            queue.append(candidate.read_text(encoding="utf-8"))
    return found


def install_promoter(root: Path, *, wired: bool) -> Path:
    """Copy the promoter (and its local imports) into ``root``; optionally wire it."""
    source = promoter_source()
    scripts = root / "hermes" / "scripts"
    text = source.read_bytes().decode("utf-8").replace("\r\n", "\n")
    for name in _local_imports(text, source.parent) - {source.stem}:
        shutil.copy2(source.parent / f"{name}.py", scripts / f"{name}.py")
    if wired:
        text = promoter_wiring.render_wired(text, ADAPTER_DIR)
    script = scripts / "dream_memory_promoter.py"
    script.write_text(text, encoding="utf-8")
    return script


def load_promoter(script: Path, root: Path, env: dict, name: str):
    """Import ``script`` as module ``name`` with ``env`` applied first."""
    scripts = Path(script).parent
    local = {p.stem for p in scripts.glob("*.py")}
    spec = importlib.util.spec_from_file_location(name, script)
    module = importlib.util.module_from_spec(spec)
    stash = {mod: sys.modules.pop(mod) for mod in local if mod in sys.modules}
    sys.modules[name] = module
    sys.path.insert(0, str(scripts))
    try:
        with patch.dict(os.environ, env):
            spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(scripts))
        for mod in local:
            if mod != name:
                sys.modules.pop(mod, None)
        sys.modules.update(stash)
    for attr in PATH_ATTRS:
        if hasattr(module, attr):
            assert_within(getattr(module, attr), root)
    if hasattr(module, "_tdai_post") and not hasattr(module, "TDAI_SENT"):
        sent: list = []
        module.TDAI_SENT = sent

        def fake_post(route, payload):
            sent.append((route, payload))
            return {"ok": True}, True

        module._tdai_post = fake_post
    return module
