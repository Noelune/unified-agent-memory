# -*- coding: utf-8 -*-
"""Shared helpers for core tests: scratch vaults under a temp dir.

The real ~/.unified-memory.yaml and ~/.unified-memory/index-*.db are NEVER
touched by any test in this suite:

  * importing this module (which every core test file does, directly or via
    unittest discovery) arms a process-wide guard that pins memory.INDEX_DB,
    infra_config.CONFIG_PATH and the UNIFIED_MEMORY_* env overrides into one
    session-scoped temp dir;
  * that guard is deliberately NEVER lifted. Tests share one process, so
    un-arming it in a single tearDown would re-open the real home for every
    later test — the exact state-dependent leak this file exists to prevent.

The guard is what makes the isolation import-order independent: a test class
that only rebinds memory.INDEX_DB (see test_stats._ScratchIndexTest) still
inherits a non-real infra_config.CONFIG_PATH and env, instead of falling back to the user's
real ~/.unified-memory.yaml through resolve_vault().
"""
import atexit
import hashlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from unified_memory import memory as mem_mod
from unified_memory.infra.store import schema
from unified_memory.infra import config as infra_config
from unified_memory.infra import journal as infra_journal
from unified_memory.infra import taskqueue as infra_taskqueue
from unified_memory.infra.providers import embed as infra_embed
from unified_memory.domain.markdown import is_versioned, parse_stamp, redact, source_agent, strip_suffix
from unified_memory.domain.policy import is_conflict_copy
from unified_memory.infra.console import ensure_utf8_console


def index_db_name_for(vault: Path) -> str:
    """The per-vault DB filename schema.index_db_for() derives from ``vault``.

    Mirrored here instead of imported so the tests keep working even when the
    helper moves; ``vault`` must be resolved exactly as schema.py resolves it.
    """
    key = hashlib.sha256(str(Path(vault).resolve()).encode("utf-8")).hexdigest()[:16]
    return f"index-{key}.db"


# --------------------------------------------------------------------------
# Session-wide isolation guard (armed on import, never lifted)
# --------------------------------------------------------------------------

_REAL_HOME_SUFFIX = ("\\.unified-memory", "/.unified-memory")


def _is_real_home_path(p) -> bool:
    """True when ``p`` lives under the user's real ~/.unified-memory/."""
    norm = str(p).lower().replace("\\", "/").rstrip("/")
    return any(norm == s.replace("\\", "/") or norm.startswith(s.replace("\\", "/") + "/")
               for s in _REAL_HOME_SUFFIX)


_GUARD_ROOT = Path(tempfile.mkdtemp(prefix="um-guard-"))
_GUARD_INDEX_DB = _GUARD_ROOT / "index.db"
_GUARD_CONFIG = _GUARD_ROOT / "config.yaml"
# The write-ahead journal is a THIRD real-home escape hatch: it lives in
# ~/.unified-memory/journal/<vault-tag>.jsonl, outside the vault on purpose.
# B4's executor writes one per apply, so without this pin every promoting test
# left a journal behind in the developer's real home (183 files in one day).
_GUARD_JOURNAL = _GUARD_ROOT / "journal"
_GUARD_STATE = _GUARD_ROOT / "state"

# Fingerprint of the user's real config, taken before any test runs.
#
# This exists because the guard above is not sufficient on its own. It pins
# ``infra_config.CONFIG_PATH``, but a module that copies that value at *import* time
# (``from .common import infra_config.CONFIG_PATH``) keeps the real home path and writes
# there regardless of what the guard rebinds afterwards. That is not
# hypothetical: it happened on 2026-10-19, when ``config.py`` froze the path on
# import and 117 successive test runs repointed the developer's real
# ``vault:`` at deleted temp directories. The redirects were all correct; only
# one module had cached the answer.
#
# So the guard now also records what the real file looked like, and every
# check fails loudly if it changed. Cheap, read-only, and it names the exact
# file — a regression here should be impossible to miss rather than silently
# corrupt a working install.
_REAL_CONFIG = Path.home() / ".unified-memory.yaml"


def _fingerprint(path: Path) -> tuple | None:
    try:
        stat = path.stat()
        return (stat.st_mtime_ns, stat.st_size, hashlib.sha256(path.read_bytes()).hexdigest())
    except OSError:
        return None


_REAL_CONFIG_PRINT = _fingerprint(_REAL_CONFIG)


def _arm_guard() -> None:
    """Pin every real-home escape hatch into the guard dir. Idempotent."""
    infra_config.CONFIG_PATH = _GUARD_CONFIG
    mem_mod.CONFIG_PATH = _GUARD_CONFIG
    infra_config.CONFIG_PATH = _GUARD_CONFIG
    mem_mod.INDEX_DB = _GUARD_INDEX_DB
    os.environ["UNIFIED_MEMORY_INDEX_DB"] = str(_GUARD_INDEX_DB)
    # Same redirect for the journal: the global covers this process, the env
    # var covers spawned children (see infra.journal._base_dir).
    infra_journal.JOURNAL_BASE = _GUARD_JOURNAL
    os.environ["UNIFIED_MEMORY_JOURNAL_DIR"] = str(_GUARD_JOURNAL)
    # P3: the retry queue's state dir is the fourth real-home escape hatch,
    # and an inherited UNIFIED_MEMORY_CONFIG / --config selection would point
    # every resolve_vault() at a config this suite does not own.
    infra_taskqueue.STATE_BASE = _GUARD_STATE
    os.environ["UNIFIED_MEMORY_STATE_DIR"] = str(_GUARD_STATE)
    os.environ.pop(infra_config.CONFIG_ENV, None)
    infra_config.clear_config_override()
    # The real ~/.unified-memory/secrets.yaml must never be read (or have its
    # ACL rewritten by _harden_secrets_file) by a test that calls configured().
    infra_embed.SECRETS_PATH = _GUARD_ROOT / "secrets.yaml"
    # UNIFIED_MEMORY_VAULT keeps resolve_vault() off the real config file. It is
    # overwritten per scratch vault and only restored to the guard dir (never
    # to the real vault) so no test can reach the real one.
    os.environ.setdefault("UNIFIED_MEMORY_VAULT", str(_GUARD_ROOT / "vault"))


_arm_guard()
atexit.register(shutil.rmtree, _GUARD_ROOT, True)


def assert_guard_intact() -> None:
    """Fail loudly if anything re-pointed a redirect at the real home."""
    if (
        _is_real_home_path(mem_mod.INDEX_DB)
        or _is_real_home_path(infra_config.CONFIG_PATH)
        or _is_real_home_path(infra_journal._base_dir())
    ):
        raise AssertionError(
            f"test isolation guard was defeated: INDEX_DB={mem_mod.INDEX_DB} "
            f"CONFIG_PATH={infra_config.CONFIG_PATH} JOURNAL={infra_journal._base_dir()}"
        )
    assert_real_config_untouched()


def assert_real_config_untouched() -> None:
    """Fail if a test wrote the developer's real ~/.unified-memory.yaml.

    Catches the import-time-cache class of leak that the path redirects cannot:
    a module holding its own copy of infra_config.CONFIG_PATH writes the real file even while
    every redirect looks correct.
    """
    now = _fingerprint(_REAL_CONFIG)
    if now != _REAL_CONFIG_PRINT:
        raise AssertionError(
            f"a test wrote the real config file {_REAL_CONFIG} "
            f"(before={_REAL_CONFIG_PRINT}, now={now}). "
            "Some module cached infra_config.CONFIG_PATH at import time instead of resolving "
            "it per call — see config.default_path()."
        )


def make_scratch_vault() -> Path:
    assert_real_config_untouched()
    root = Path(tempfile.mkdtemp(prefix="um-test-"))
    vault = root / "vault"
    # Redirect config + index away from the real home directory.
    CONFIG_PATH = root / "config.yaml"
    mem_mod.CONFIG_PATH = infra_config.CONFIG_PATH
    infra_config.CONFIG_PATH = infra_config.CONFIG_PATH
    mem_mod.INDEX_DB = root / "index.db"
    os.environ["UNIFIED_MEMORY_VAULT"] = str(vault)
    # The parent-process rebind above cannot reach a child process: a spawned
    # script re-imports memory.py and would rebuild INDEX_DB under the real
    # ~/.unified-memory/. Exporting the env override here means EVERY test that
    # spawns a child inherits the scratch redirect for free.
    os.environ["UNIFIED_MEMORY_INDEX_DB"] = str(mem_mod.INDEX_DB)
    mem_mod.init_vault(vault)
    return vault


def destroy_scratch(vault: Path) -> None:
    shutil.rmtree(vault.parent, ignore_errors=True)
    # Re-arm the guard instead of popping: popping would leave the session with
    # no redirect at all, so the next test file to run would resolve the real
    # ~/.unified-memory.yaml and write the user's real index. Popping was the
    # original, too-early reset.
    _arm_guard()


class ScratchIsolationGuardTest(unittest.TestCase):
    """The whole test session must be armoured against the real home dir.

    Regression guard for the leak where a test process reached the user's real
    ~/.unified-memory.yaml (init_vault rewrites it) and the real
    ~/.unified-memory/index-*.db (get_conn writes it). File counts never caught
    it because SQLite rewrites an existing file in place — only the *target
    path* proves which home a test would write to.
    """

    REAL_HOME = Path.home() / ".unified-memory"
    REAL_CFG = Path.home() / ".unified-memory.yaml"

    def test_index_db_base_is_never_under_the_real_home(self):
        self.assertFalse(
            str(mem_mod.INDEX_DB).startswith(str(self.REAL_HOME)),
            f"memory.INDEX_DB leaks into the real home: {mem_mod.INDEX_DB}",
        )
        # index_db_for() is what every get_conn() actually opens: it must be
        # outside the real home for ANY vault (scratch, real, or unknown).
        for vault in (Path.home(), Path(tempfile.gettempdir()), self.REAL_HOME):
            self.assertFalse(
                str(schema.index_db_for(vault)).startswith(str(self.REAL_HOME)),
                f"index_db_for({vault}) leaks into the real home",
            )

    def test_config_path_is_never_the_real_home_config(self):
        self.assertNotEqual(Path(infra_config.CONFIG_PATH), self.REAL_CFG)
        self.assertNotEqual(Path(mem_mod.CONFIG_PATH), self.REAL_CFG)
        # The factory must not silently switch the redirect back on teardown:
        # a later test in the same process would then write the real config.
        vault = make_scratch_vault()
        try:
            self.assertNotEqual(Path(mem_mod.CONFIG_PATH), self.REAL_CFG)
        finally:
            destroy_scratch(vault)
        self.assertNotEqual(
            Path(mem_mod.CONFIG_PATH), self.REAL_CFG,
            "destroy_scratch() un-armed the config redirect (too-early reset)",
        )

    def test_env_overrides_survive_teardown_for_armed_sessions(self):
        # A spawned child re-imports memory.py, so the env override is the only
        # thing that protects it. Tearing one scratch vault down must not drop
        # the override while other tests still run in this process.
        vault = make_scratch_vault()
        destroy_scratch(vault)
        self.assertTrue(
            os.environ.get("UNIFIED_MEMORY_INDEX_DB"),
            "destroy_scratch() dropped UNIFIED_MEMORY_INDEX_DB while the session is still live",
        )
        self.assertFalse(
            str(os.environ["UNIFIED_MEMORY_INDEX_DB"]).startswith(str(self.REAL_HOME)),
            "the surviving env override points into the real home",
        )

    def test_journal_is_never_written_under_the_real_home(self):
        """The journal is the third real-home escape hatch, and it leaked.

        B4's executor appends one ``~/.unified-memory/journal/<vault-tag>.jsonl``
        per apply — deliberately outside the vault. The vault and the index
        were redirected; the journal was not, so every promoting test left a
        file behind in the developer's real home (183 in one day). The redirect
        must exist both as a global (this process) and as an env var (children).
        """
        vault = make_scratch_vault()
        try:
            path = infra_journal.journal_path(vault)
            self.assertFalse(
                _is_real_home_path(path),
                f"journal_path() leaks into the real home: {path}",
            )
            self.assertEqual(path.parent, _GUARD_JOURNAL)
            self.assertEqual(
                os.environ.get("UNIFIED_MEMORY_JOURNAL_DIR"),
                str(_GUARD_JOURNAL),
                "the journal env override is missing, so spawned children would "
                "write the real ~/.unified-memory/journal/",
            )
        finally:
            destroy_scratch(vault)
        self.assertFalse(
            _is_real_home_path(infra_journal._base_dir()),
            "destroy_scratch() un-armed the journal redirect (too-early reset)",
        )

    def test_a_module_that_caches_config_path_cannot_write_the_real_home(self):
        """The regression this suite was rewritten for on 2026-10-19.

        Redirecting `infra_config.CONFIG_PATH` is not enough if a module copied the
        value at import time: it keeps the real path and writes there while
        every redirect looks correct. `config.default_path()` resolves per call,
        and this pins that behaviour plus the guard that notices a relapse.
        """
        from unified_memory.infra import config
        from unified_memory.infra import config as infra_config

        # A rebind after import must be honoured by the next call.
        redirected = _GUARD_ROOT / "rebound.yaml"
        saved = infra_config.CONFIG_PATH
        saved_infra = infra_config.CONFIG_PATH
        CONFIG_PATH = redirected
        infra_config.CONFIG_PATH = redirected
        try:
            self.assertEqual(config.default_path(), redirected)
            config.set_key("vault", "/tmp/redirected")
            self.assertTrue(redirected.exists())
            self.assertIn("vault: /tmp/redirected", redirected.read_text(encoding="utf-8"))
        finally:
            CONFIG_PATH = saved
            infra_config.CONFIG_PATH = saved_infra
        # And the guard can actually SEE a change. Prove it against a synthetic
        # file rather than against the developer's real config: on a clean
        # machine — every CI runner — there is no ~/.unified-memory.yaml, and a
        # test that fails for want of one is testing the developer's laptop
        # instead of the code. This version also asserts the guard *fires*,
        # which the old "a real config should exist here" check never did.
        synthetic = _GUARD_ROOT / "synthetic-real.yaml"
        synthetic.write_text("vault: /tmp/original\n", encoding="utf-8")
        global _REAL_CONFIG, _REAL_CONFIG_PRINT
        saved_path, saved_print = _REAL_CONFIG, _REAL_CONFIG_PRINT
        try:
            _REAL_CONFIG = synthetic
            _REAL_CONFIG_PRINT = _fingerprint(synthetic)
            assert_real_config_untouched()  # unchanged → silent
            synthetic.write_text("vault: /tmp/hijacked\n", encoding="utf-8")
            with self.assertRaises(AssertionError):
                assert_real_config_untouched()  # changed → loud
        finally:
            _REAL_CONFIG, _REAL_CONFIG_PRINT = saved_path, saved_print
            synthetic.unlink()
        # The real file, when the developer has one, is still untouched.
        assert_real_config_untouched()


class StampParsingTest(unittest.TestCase):
    """Both promotion dialects must resolve; Hermes writes the live vault."""

    def test_repo_dialect(self):
        line = "- fact（写入 2026-08-16｜来源：Agent提交区/dsh-20260816-001-01.md）"
        date, source, valid_until = parse_stamp(line)
        self.assertEqual(date, "2026-08-16")
        self.assertEqual(source, "Agent提交区/dsh-20260816-001-01.md")
        self.assertIsNone(valid_until)
        self.assertEqual(source_agent(source), "dsh")

    def test_hermes_dialect_with_event(self):
        line = (
            "- fact（写入 2026-09-23｜来源：[[Hermes会话自动归档/2026-09-23]]，"
            "事件 `3d2f428c`）"
        )
        date, source, valid_until = parse_stamp(line)
        self.assertEqual(date, "2026-09-23")
        self.assertEqual(source, "Hermes会话自动归档/2026-09-23")
        self.assertEqual(source_agent(source), "hermes")
        self.assertIsNone(valid_until)

    def test_valid_until_and_usage_suffix_are_stripped(self):
        line = (
            "- old value（写入 2026-01-01｜来源：[[Agent提交区/x-1.md]]"
            "｜使用 3 次·最近 2026-02-01｜有效至 2026-02-01）"
        )
        date, _source, valid_until = parse_stamp(line)
        self.assertEqual(date, "2026-01-01")
        self.assertEqual(valid_until, "2026-02-01")
        self.assertTrue(is_versioned(line))
        self.assertEqual(strip_suffix(line), "- old value")

    def test_legacy_english_stamp(self):
        line = "- fact (written 2026-01-01｜source:Agent提交区/x.md)"
        self.assertEqual(
            parse_stamp(line),
            ("2026-01-01", "Agent提交区/x.md", None),
        )
        self.assertEqual(strip_suffix(line), "- fact")

    def test_sync_conflict_copies_are_detected_but_dates_are_not(self):
        self.assertTrue(is_conflict_copy("我的偏好摘要 2.md"))
        self.assertTrue(is_conflict_copy("note-副本.md"))
        self.assertTrue(is_conflict_copy("note (conflicted copy).md"))
        self.assertFalse(is_conflict_copy("2026-10-18.md"))
        self.assertFalse(is_conflict_copy("我的偏好摘要.md"))


class RedactTest(unittest.TestCase):
    def test_redacts_short_credential_values(self):
        # Short values (>= 4 chars) after a key must still be redacted so a
        # session archive can't leak even a short test key.
        self.assertIn("<REDACTED>", redact("api_key: abc123"))
        self.assertIn("<REDACTED>", redact("auth_token: abcd"))
        self.assertIn("<REDACTED>", redact("password: pass"))

    def test_redact_does_not_erase_plain_text(self):
        self.assertEqual(redact("the server runs on 127.0.0.1:8080"), "the server runs on 127.0.0.1:8080")
        self.assertNotIn("<REDACTED>", redact("api is a common word"))


class ConsoleEncodingTest(unittest.TestCase):
    """Non-UTF-8 consoles (Windows cp1252) must not crash the CLI on CJK output.

    GitHub's windows-latest runner gives Python a cp1252 stdout, and core
    prints CJK paths such as 记忆遗忘区. Without an explicit reconfigure the
    encode throws UnicodeEncodeError and the command dies.
    """

    def test_ensure_utf8_console_switches_a_cp1252_stream(self):
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1252")
        ensure_utf8_console(stream)
        self.assertEqual(stream.encoding, "utf-8")

    def test_ensure_utf8_console_is_idempotent_and_tolerates_plain_streams(self):
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1252")
        ensure_utf8_console(stream)
        ensure_utf8_console(stream)  # second call must not raise
        self.assertEqual(stream.encoding, "utf-8")
        # A stream without reconfigure (e.g. a test double) is left alone.
        ensure_utf8_console(io.StringIO())

    def test_cjk_output_survives_a_cp1252_console(self):
        vault = make_scratch_vault()
        try:
            raw = io.BytesIO()
            stream = io.TextIOWrapper(raw, encoding="cp1252")
            ensure_utf8_console(stream)
            with redirect_stdout(stream):
                mem_mod.cmd_submit(
                    type("A", (), {"agent": "dsh", "fact": "- the vault keeps CJK in 记忆遗忘区"})()
                )
            stream.flush()
            # The submission path contains CJK (Agent提交区); it must reach the
            # byte stream as UTF-8 instead of raising UnicodeEncodeError.
            self.assertIn("Agent提交区".encode("utf-8"), raw.getvalue())
        finally:
            destroy_scratch(vault)


if __name__ == "__main__":
    unittest.main()
