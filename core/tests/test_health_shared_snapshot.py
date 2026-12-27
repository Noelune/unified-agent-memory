import copy
import unittest
from pathlib import Path
from unittest.mock import patch

from test_common import destroy_scratch, make_scratch_vault
from unified_memory.app.maintain import health
from unified_memory.infra.store import ledger as ledger_store
from unified_memory.infra.vault import canonical_dir, situation_dir


def _seed_vault(vault: Path) -> None:
    canonical = canonical_dir(vault)
    canonical.mkdir(parents=True, exist_ok=True)
    (canonical / "重复文档.md").write_text(
        "- 同一事实\n- 同一事实\n",
        encoding="utf-8",
    )
    (canonical / "无标识文档.md").write_text(
        "- 台账待修复事实\n",
        encoding="utf-8",
    )
    situation = situation_dir(vault)
    situation.mkdir(parents=True, exist_ok=True)
    (situation / "未归类事实.md").write_text(
        "- 未归类事实\n",
        encoding="utf-8",
    )
    unknown = vault / "未知目录"
    unknown.mkdir(parents=True, exist_ok=True)
    (unknown / "未索引文档.md").write_text(
        "- 目录外事实\n",
        encoding="utf-8",
    )


def _legacy_doctor(vault: Path) -> dict:
    health.ensure_vault(vault)
    ctx = health.canonical_dir(vault)
    report: dict = {
        "vault": str(vault),
        "ok": True,
        "index": {},
        "inbox": {},
        "canonical": {},
        "conflicts": {},
        "embeddings": {},
        "digest": {},
        "issues": [],
    }
    db_path = health.store_index_db_for(vault)
    health.store_update_index(vault)
    health.refresh_ledger(vault)
    report["index"] = {
        "path": str(db_path),
        "bytes": db_path.stat().st_size if db_path.exists() else 0,
        **health.index_counts(vault),
    }
    report["digest"] = {"cursor": health.get_meta(vault, "digest_cursor")}
    health._check_inbox(ctx, report)
    health._check_canonical(ctx, vault, report)
    health._check_conflicts(vault, report)
    health._check_embeddings(vault, report)
    health._check_orphans(vault, report)
    report["issues"] = health._issues(report)
    report["ok"] = not any(issue["severity"] == "error" for issue in report["issues"])
    return report


def _semantic_report(report: dict) -> dict:
    result = copy.deepcopy(report)
    result.pop("vault", None)
    result["index"].pop("path", None)
    result["index"].pop("bytes", None)
    return result


class SharedHealthSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.vault = make_scratch_vault()
        _seed_vault(self.vault)

    def tearDown(self):
        destroy_scratch(self.vault)

    def test_findings_match_legacy_scan_and_share_one_snapshot(self):
        expected = _legacy_doctor(self.vault)
        with patch.object(health, "vault_indexed_files", wraps=health.vault_indexed_files) as enumerate_paths:
            with patch.object(health, "refresh_ledger", wraps=health.refresh_ledger) as refresh:
                with patch.object(health, "unindexed_notes", wraps=health.unindexed_notes) as unindexed:
                    actual = health.doctor(self.vault)

        self.assertEqual(_semantic_report(actual), _semantic_report(expected))
        self.assertEqual(enumerate_paths.call_count, 1)
        snapshot = refresh.call_args.kwargs["indexed_paths"]
        self.assertIs(unindexed.call_args.kwargs["indexed_paths"], snapshot)

    def test_ledger_does_not_reenumerate_when_snapshot_is_supplied(self):
        with patch.object(ledger_store, "indexed_files", wraps=ledger_store.indexed_files) as enumerate_paths:
            health.doctor(self.vault)

        self.assertEqual(enumerate_paths.call_count, 0)


if __name__ == "__main__":
    unittest.main()
