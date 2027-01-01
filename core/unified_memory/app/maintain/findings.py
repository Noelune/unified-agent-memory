"""Turn diagnostic measurements, never free-form hints, into versioned work."""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path


ROUTES = {
    "index-stale": ("index", "refresh-index"),
    "index-bloat": ("index", "vacuum"),
    "index-unreadable": ("index", "freeze"),
    "embedding-coverage": ("embeddings", "embed"),
    "duplicate-facts": ("canonical", "deduplicate"),
    "inbox-stale": ("inbox", "promote"),
    "conflicts-pending": ("conflicts", "adjudicate"),
    "conflicts-stale": ("conflicts", "adjudicate"),
    "fact-drift": ("drift", "verify-drift"),
    "drift": ("drift", "verify-drift"),
    "sync-conflict-copies": ("sync", "freeze"),
    "unclassified-facts": ("classification", "review-classification"),
    "unindexed-notes": ("index-scope", "review-scope"),
    "orphan-indexes": ("orphans", "review-retention"),
}

GOVERNANCE = {"promote", "adjudicate", "verify-drift"}
REVIEWS = {"review-classification": "reviewed", "review-scope": "restricted", "review-retention": "reviewed"}


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Finding:
    code: str
    scope: str
    target: str
    version: str
    count: int
    action: str
    path: Path | None = None

    @property
    def identity(self) -> str:
        return digest([self.code, self.target])

    @property
    def operation(self) -> str:
        return digest([self.identity, self.version])

    @property
    def executor(self) -> str:
        if self.action == "freeze":
            return "guard"
        if self.action in GOVERNANCE:
            return "governance"
        return "review" if self.action in REVIEWS else "repair"

    def blocked(self, vault: Path, frozen: set[str]) -> bool:
        affected = {self.scope, self.target, self.action}
        if self.path:
            affected.update((self.path.name, str(self.path), self.path.relative_to(vault).as_posix()))
        if self.action == "embed":
            affected.add("index")
        if self.action in {"promote", "adjudicate"}:
            affected.add("canonical")
        if self.action == "verify-drift":
            affected.add("conflicts")
        return bool(frozen & affected)


def _measurements(report: dict) -> dict:
    index = report.get("index", {})
    inbox = report.get("inbox", {})
    canonical = report.get("canonical", {})
    conflicts = report.get("conflicts", {})
    documents = report.get("documents", {})
    return {
        "index-stale": (index.get("stale"), [documents, index["effectiveDate"]]
                        if index.get("effectiveDate") else documents),
        "index-bloat": (index.get("bytes"), documents),
        "embedding-coverage": (index.get("missingVectors"), index.get("activeVersion")),
        "inbox-stale": (inbox.get("count"), inbox.get("versions")),
        "conflicts-pending": (conflicts.get("count"), report.get("conflictVersion")),
        "conflicts-stale": (conflicts.get("staleCount"), report.get("conflictVersion")),
        "unclassified-facts": (canonical.get("unclassifiedLines"), documents),
        "unindexed-notes": (canonical.get("unindexedNotes", {}).get("count"), canonical.get("unindexedNotes")),
        "orphan-indexes": (report.get("orphanIndexes", {}).get("count"), report.get("orphanIndexes", {}).get("files")),
    }


def duplicate_gap(report: dict, target: str) -> int | None:
    duplicates = report.get('canonical', {}).get('duplicateLines')
    if not isinstance(duplicates, list) or not any(digest(path) == target for path in report.get('documents', {})):
        return None
    return sum(digest(row['path']) == target for row in duplicates)


def findings(report: dict) -> list[Finding]:
    if not isinstance(report.get("issues"), list) or (report.get("ok") is False and not report["issues"]):
        raise ValueError("incomplete diagnosis")
    measured = _measurements(report)
    result = {}
    for issue in report["issues"]:
        code = issue["code"]
        if code in {"doctor-failed", "vault-missing"}:
            raise ValueError("diagnosis unavailable")
        scope, action = ROUTES.get(code, (issue.get("scope") or issue.get("object") or code, "freeze"))
        count, source = measured.get(code, (1, report.get("documents", {})))
        target = issue.get("object") or scope
        if not isinstance(target, str) or not target or not isinstance(code, str) or not code:
            raise ValueError("incomplete finding identity")
        version = digest(issue.get("version", source))
        item = Finding(code, scope, target, version, int(issue.get("count") or count or 1), action)
        if code == "duplicate-facts":
            lines = report["canonical"]["duplicateLines"]
            for name, total in Counter(row["path"] for row in lines).items():
                note = Finding(code, scope, name, report["documents"][name], total, action, Path(name))
                result[note.identity] = note
        elif code == "sync-conflict-copies":
            for name in report["canonical"]["conflictCopies"]:
                original = max((Path(path).name for path in report["documents"]
                                if name.startswith(Path(path).stem)), key=len, default=name)
                copy = Finding(code, scope, original, digest(name), 1, action)
                result[copy.identity] = copy
        else:
            result[item.identity] = item
    return list(result.values())
