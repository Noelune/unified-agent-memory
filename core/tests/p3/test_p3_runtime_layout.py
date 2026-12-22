# -*- coding: utf-8 -*-
"""P3: install / verify / rollback drills of setup/runtime_layout.py — temp roots only."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p3_support as s  # noqa: E402

# Loaded by path: putting setup/ on sys.path would shadow the `setup` package
# with setup/setup.py for every later test in the same process.
_spec = importlib.util.spec_from_file_location("p3_runtime_layout", s.REPO / "setup" / "runtime_layout.py")
rl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rl)


class RuntimeLayoutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = s.Root("p3-runtime-")
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.path / "runtime"

    def cli(self, *argv):
        out = s.io.StringIO()
        with s.redirect_stdout(out):
            code = rl.main([*argv, "--root", str(self.root), "--json"])
        return code, json.loads(out.getvalue())

    def second_repo(self) -> Path:
        repo = self.tmp.path / "repo2"
        shutil.copytree(s.REPO / "core" / "unified_memory", repo / "core" / "unified_memory",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy2(s.REPO / "core" / "pyproject.toml", repo / "core" / "pyproject.toml")
        shutil.copytree(s.REPO / "vault-template", repo / "vault-template")
        marker = repo / "core" / "unified_memory" / "__init__.py"
        marker.write_text(marker.read_text(encoding="utf-8") + "# p3 drill marker\n", encoding="utf-8", newline="\n")
        return repo

    def test_install_writes_a_verified_release_and_no_config(self):
        code, out = self.cli("install")
        self.assertEqual(code, 0, out)
        self.assertRegex(out["release"], r"^\d+\.\d+\.\d+-[0-9a-f]{12}$")
        self.assertTrue(out["switched"])
        self.assertIsNone(out["previous"])
        manifest = json.loads((self.root / "releases" / out["release"] / "MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual({"relpath", "sha256", "size"}, set(manifest["files"][0]))
        self.assertEqual(manifest["version"], out["version"])
        for name in rl.STATE_DIRS:
            self.assertTrue((self.root / name).is_dir(), name)
        self.assertEqual(list((self.root / "config").iterdir()), [], "install never writes a config")
        code, check = self.cli("verify")
        self.assertEqual((code, check["ok"]), (0, True))

    def test_reinstall_of_the_same_code_is_a_no_op(self):
        first = self.cli("install")[1]
        code, again = self.cli("install")
        self.assertEqual(code, 0)
        self.assertEqual(again["release"], first["release"])
        self.assertFalse(again["switched"])

    def test_tampered_missing_or_extra_files_fail_verification(self):
        release = self.cli("install")[1]["release"]
        code_dir = self.root / "releases" / release / "code" / "unified_memory"
        target = code_dir / "memory.py"
        target.write_bytes(target.read_bytes() + b"\n# tampered\n")
        code, out = self.cli("verify")
        self.assertEqual((code, out["modified"]), (1, ["code/unified_memory/memory.py"]))
        (code_dir / "extra.py").write_text("x = 1\n", encoding="utf-8")
        (code_dir / "domain" / "model.py").unlink()
        code, out = self.cli("verify")
        self.assertEqual(code, 1)
        self.assertEqual(out["extra"], ["code/unified_memory/extra.py"])
        self.assertEqual(out["missing"], ["code/unified_memory/domain/model.py"])

    def test_second_release_then_rollback_and_refused_rollback(self):
        first = self.cli("install")[1]["release"]
        code, second = self.cli("install", "--source-repo", str(self.second_repo()))
        self.assertEqual(code, 0, second)
        self.assertNotEqual(second["release"], first)
        self.assertEqual(second["previous"], first)
        code, back = self.cli("rollback")
        self.assertEqual((code, back["current"], back["previous"]), (0, first, second["release"]))
        state = json.loads((self.root / "runtime.json").read_text(encoding="utf-8"))
        self.assertEqual(state["current"], first)
        # Roll forward again, then break the target and see the switch refused.
        self.cli("rollback")
        victim = self.root / "releases" / first / "code" / "unified_memory" / "memory.py"
        victim.write_bytes(b"broken")
        code, out = self.cli("rollback")
        self.assertEqual(code, 1)
        self.assertIn("failed verification", out["error"])
        self.assertEqual(json.loads((self.root / "runtime.json").read_text(encoding="utf-8"))["current"],
                         second["release"])

    def test_untrusted_roots_are_refused(self):
        self.root.mkdir()
        (self.root / "someone-elses-file.txt").write_text("x", encoding="utf-8")
        code, out = self.cli("install")
        self.assertEqual(code, 3)
        self.assertTrue((self.root / "someone-elses-file.txt").exists())
        (self.root / "someone-elses-file.txt").unlink()
        (self.root / "runtime.json").write_text("{nope", encoding="utf-8")
        self.assertEqual(self.cli("status")[0], 3)
        self.assertEqual(self.cli("rollback")[0], 3)

    def test_no_default_root_and_no_home_or_localappdata_lookup(self):
        with self.assertRaises(SystemExit) as ctx, s.redirect_stderr(s.io.StringIO()):
            rl.main(["install"])
        self.assertEqual(ctx.exception.code, 2)
        source = (s.REPO / "setup" / "runtime_layout.py").read_text(encoding="utf-8")
        for needle in ("Path.home", "expanduser", 'environ.get("LOCALAPPDATA', 'getenv("LOCALAPPDATA', "APPDATA\\"):
            self.assertNotIn(needle, source)

    def test_installed_release_runs_core_from_the_release_dir(self):
        release = self.cli("install")[1]["release"]
        env = self.tmp.child_env()
        env.update(rl.runtime_env(self.root))
        env["PYTHONPATH"] = s.os.pathsep.join([str(self.tmp.path / "net"), env["PYTHONPATH"]])
        probe = subprocess.run([sys.executable, "-S", "-c", "import unified_memory; print(unified_memory.__file__)"],
                               env=env, capture_output=True, text=True, timeout=60)
        self.assertTrue(Path(probe.stdout.strip()).is_relative_to(self.root / "releases" / release), probe)
        vault = self.tmp.path / "vault"
        init = subprocess.run([sys.executable, "-S", "-c", s.BOOT_MODULE, "unified_memory.memory",
                               "init", "--vault", str(vault), "--no-config"],
                              env=env, capture_output=True, timeout=120)
        self.assertEqual(init.returncode, 0, init.stderr[-600:])
        (self.root / "config" / "memory.yaml").write_text(f"vault: {vault}\n", encoding="utf-8", newline="\n")
        proc = subprocess.run([sys.executable, "-S", "-c", s.BOOT_MODULE, "unified_memory.memory",
                               "validate", "--json"], env=env, capture_output=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr[-600:])
        data = s.envelope(proc.stdout.decode("utf-8"))["data"]
        self.assertEqual(data["config"]["source"], "env")
        self.assertTrue((vault / s.CTX / "Agent提交区").is_dir(), "init found the release's vault-template")
        code, check = self.cli("verify")
        self.assertEqual((code, check["extra"]), (0, []), "running the release left no bytecode in it")


if __name__ == "__main__":
    unittest.main()
