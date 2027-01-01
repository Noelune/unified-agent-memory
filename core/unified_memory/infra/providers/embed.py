# -*- coding: utf-8 -*-
"""embed — optional semantic-vector enrichment for the memory database.

Uses the user's SiliconFlow embedding model (Qwen/Qwen3-Embedding-4B) to
compute a 1024-dim vector per memory line, stored as a Float32 BLOB in the
per-vault SQLite db. Fully optional:

  - No API key configured  → ``embed_texts`` returns None, callers degrade to
    lexical search silently.
  - Network/HTTP failure    → same graceful None, never crashes a search.
  - Incremental             → ``embed_missing`` only embeds memory lines that
    lack a vector yet.

The API key is a secret: it is read from ``SILICONFLOW_API_KEY`` env or from
``~/.unified-memory/secrets.yaml`` (``siliconflow_api_key: <key>``, file
permissions should be 0600). It is never logged or written into the vault.

Stdlib only (urllib.request). Endpoint is OpenAI-compatible.
"""
from __future__ import annotations

import argparse
import array
import hashlib
import json
import math
import os
import re
import time
import urllib.request
from pathlib import Path

from ..vector_scope import _can_embed, vector_filter
from ..config import parse_config, resolve_vault
from ..schedule import run_command
from ..store import (
    index_counts,
    pending_vector_rows,
    query_cache_get,
    query_cache_put,
    save_vectors,
    update_index,
    vector_search_rows,
)
from ...domain.markdown import cjk_tokens

EMBED_URL = "https://api.siliconflow.cn/v1/embeddings"
EMBED_MODEL = "Qwen/Qwen3-Embedding-4B"
EMBED_DIMS = 1024
BATCH_SIZE = 32  # SiliconFlow accepts up to 32 inputs per call
TIMEOUT_S = 15  # batch embedding (memory embed / memory sync)
# The recall hot path must not inherit the batch timeout: one query vector that
# takes 15 s turns every turn into a 15 s stall. But a timeout that is shorter
# than the provider's real RTT is not a graceful fallback — it silently drops
# the vector stream on every cache miss. Measured SiliconFlow query RTT on this
# machine is 265–318 ms; 0.12 s made every uncached recall fail as
# 'query_unavailable' while the UI still showed healthy vector coverage.
# 1.0 s keeps ~3x headroom, is still far below the 8 s recall budget and the
# 15 s batch timeout, and only applies to the first query for a concept set:
# successful vectors are cached for seven days.
QUERY_TIMEOUT_S = 1.0
# Circuit breaker: after this many consecutive failures the provider is treated
# as down for a cooldown window, so a broken network costs one timeout per
# window instead of one per query.
CIRCUIT_FAILURES = 2
CIRCUIT_COOLDOWN_S = 300.0
SECRETS_PATH = Path.home() / ".unified-memory" / "secrets.yaml"
API_KEY_ENV = "SILICONFLOW_API_KEY"

# Minimal token budget below which we do not even try (no point sending a
# 1-token query to a 4B embedding model).

_failures = 0
_circuit_open_until = 0.0


def circuit_open() -> bool:
    """True while the provider is considered down (see CIRCUIT_COOLDOWN_S)."""
    return time.monotonic() < _circuit_open_until


def reset_circuit() -> None:
    """Forget the failure history (tests, and `memory sync` after a fix)."""
    global _failures, _circuit_open_until
    _failures = 0
    _circuit_open_until = 0.0


def _record_failure() -> None:
    global _failures, _circuit_open_until
    _failures += 1
    if _failures >= CIRCUIT_FAILURES:
        _circuit_open_until = time.monotonic() + CIRCUIT_COOLDOWN_S


def _record_success() -> None:
    global _failures
    _failures = 0


_secrets_hardened = False


def _harden_secrets_file(path: Path) -> None:
    """Restrict the plaintext secrets file to the current user (best effort).

    ``~/.unified-memory/secrets.yaml`` is the documented plaintext key store.
    SECURITY.md promises "No plaintext credentials, ever" for anything the
    tool writes; this file is user-authored, but leaving it world-readable
    (Windows: inherited Authenticated-Users / sandbox ACEs) contradicts the
    spirit of that promise. Idempotent, runs once per process, and never
    raises — a failed hardening must not break key loading.
    """
    global _secrets_hardened
    if _secrets_hardened or not path.exists():
        return
    _secrets_hardened = True
    try:
        if os.name == "nt":
            user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
            if not user:
                return
            run_command(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                timeout=15.0,
            )
        else:
            os.chmod(path, 0o600)
    except Exception:  # noqa: BLE001 — hardening is best effort
        pass


def get_api_key() -> str:
    """Return the SiliconFlow API key from env or secrets.yaml ('' when unset)."""
    key = os.environ.get(API_KEY_ENV, "") or ""
    if key:
        return key.strip()
    _harden_secrets_file(SECRETS_PATH)
    try:
        cfg = parse_config(SECRETS_PATH)
    except OSError:
        return ""
    return (cfg.get("siliconflow_api_key") or "").strip()


def configured() -> bool:
    return bool(get_api_key())


def _request_body(texts: list[str]) -> bytes:
    payload = {
        "model": EMBED_MODEL,
        "input": texts,
        "encoding_format": "float",
        "dimensions": EMBED_DIMS,
    }
    return json.dumps(payload).encode("utf-8")


def embed_texts(texts: list[str], timeout_s: float = TIMEOUT_S) -> list[list[float]] | None:
    """Embed eligible texts (≤32) in input order, skipping short or sensitive
    inputs. Return None if none qualify or the provider is unavailable.

    ``timeout_s`` defaults to the batch budget; the recall hot path passes the
    much shorter ``QUERY_TIMEOUT_S`` so a slow provider degrades the result set
    instead of stalling the turn.
    """
    texts = [text for text in texts if _can_embed(text)]
    if not texts:
        return None
    if circuit_open():
        return None
    try:
        data = _request_embeddings(texts, timeout_s)
    except (OSError, UnicodeError, json.JSONDecodeError):
        _record_failure()
        return None
    if data is None:
        return None
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) != len(texts):
        _record_failure()
        return None
    vectors: dict[int, list[float]] = {}
    for position, item in enumerate(items):
        if not isinstance(item, dict):
            _record_failure()
            return None
        index = item.get("index", position)
        vec = item.get("embedding")
        if (type(index) is not int or not 0 <= index < len(texts) or index in vectors
                or not isinstance(vec, list) or len(vec) != EMBED_DIMS
                or any(type(value) not in (float, int) for value in vec)):
            _record_failure()
            return None
        try:
            stored = array.array("f", vec)
        except OverflowError:
            _record_failure()
            return None
        if not any(stored) or not all(map(math.isfinite, stored)):
            _record_failure()
            return None
        vectors[index] = [float(value) for value in vec]
    _record_success()
    return [vectors[index] for index in range(len(texts))]


def _request_embeddings(texts: list[str], timeout_s: float) -> object:
    key = get_api_key()
    if not key:
        return None
    body = _request_body(texts)
    req = urllib.request.Request(
        EMBED_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8")) or {}


def embed_one(text: str, timeout_s: float = TIMEOUT_S) -> list[float] | None:
    result = embed_texts([text], timeout_s=timeout_s)
    return result[0] if result else None


# --------------------------------------------------------------------------
# Vector <-> BLOB helpers (Float32, little-endian)
# --------------------------------------------------------------------------


def vector_to_blob(vector: list[float]) -> bytes:
    return array.array("f", vector).tobytes()


def blob_to_vector(blob: bytes) -> list[float]:
    return list(array.array("f", blob))


def cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity between two equal-length vectors."""
    n = min(len(a), len(b))
    dot = ab = bb = 0.0
    for i in range(n):
        dot += a[i] * b[i]
        ab += a[i] * a[i]
        bb += b[i] * b[i]
    if ab == 0.0 or bb == 0.0:
        return 0.0
    return dot / (ab ** 0.5 * bb ** 0.5)


# --------------------------------------------------------------------------
# Incremental enrichment of the memory database
# --------------------------------------------------------------------------


def embed_missing(vault: Path, limit: int | None = None, update: bool = True, *, active_only: bool = True) -> dict:
    """Drain missing vectors in bounded pages. A caller limit counts eligible rows only."""
    result = {"ok": False, "embedded": 0, "total": 0, "batches": 0, "reason": "", "fallback": "lexical"}
    if not configured():
        return {**result, "reason": "no SiliconFlow API key"}
    if circuit_open():
        return {**result, "reason": "provider circuit open"}
    if update:
        update_index(vault, force=True)
    version = index_counts(vault)['activeVersion']
    if not version:
        return {**result, 'reason': 'projection unavailable', 'fallback': 'unavailable'}
    result['activeVersion'] = version
    after = ""
    while True:
        page = pending_vector_rows(vault, BATCH_SIZE, active_only=active_only, after=after)
        eligible = vector_filter(vault)
        batch = [row for row in page if eligible(row["line"])]
        if limit is not None and limit >= 0:
            batch = batch[:max(0, limit - result["total"])]
        if batch:
            result["total"] += len(batch)
            try:
                vectors = embed_texts([row["line"] for row in batch])
            except (OSError, ValueError, TypeError):
                vectors = None
            if vectors is None or len(vectors) != len(batch):
                return {**result, "reason": "embedding provider failed mid-batch"}
            eligible = vector_filter(vault)
            items = [(row["id"], vector_to_blob(vector)) for row, vector in zip(batch, vectors)
                     if eligible(row["line"])]
            saved = save_vectors(vault, items, version=version,
                                 revisions={row['id']: row['version'] for row in batch})
            result["embedded"] += saved
            if saved:
                result["batches"] += 1
        if limit is not None and 0 <= limit <= result["total"]:
            result["reason"] = "batch limit reached"
            break
        if len(page) < BATCH_SIZE:
            break
        after = page[-1]["id"]
    if not result["total"]:
        result["reason"] = "no eligible gaps"
    return {**result, "ok": True, "fallback": ""}


QUERY_CACHE_TTL_DAYS = 7


def _cache_key(text: str) -> str:
    """Cache key over the query's CONCEPT bag, not its exact string.

    Exact-string keys almost never hit: natural-language queries rarely repeat
    verbatim (23 cached entries after weeks of use). The key is the sorted bag
    of CJK characters plus the sorted set of ASCII words — the same topic
    reworded or reordered collapses to one key, different topics do not. A
    character bag can theoretically collide on anagrams; for a cache that is
    the harmless direction. The model id is part of the key so switching
    embedding models can never compare vectors across spaces.
    """
    tokens = cjk_tokens(text or "")
    ascii_words = sorted({t for t in tokens if t[0].isascii()})
    # Character bag from the RAW CJK runs, not from the bigram tokens: the
    # overlapping bigrams duplicate characters and would make the bag depend
    # on word order again.
    runs = re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]+", text or "")
    cjk_chars = sorted(ch for run in runs for ch in run)
    basis = " ".join(ascii_words) + "|" + "".join(cjk_chars)
    return hashlib.sha256(
        (EMBED_MODEL + "\x1f" + basis).encode("utf-8")
    ).hexdigest()


def embed_query_cached(vault: Path, text: str) -> list[float] | None:
    """Embed a search query, reusing a recent vector for the same query.

    The cache is derived data in the per-vault SQLite db; a miss or any cache
    failure simply falls through to the provider. Only a successful provider
    response is stored, so an outage never poisons the cache.
    """
    if not _can_embed(text):
        return None
    key = _cache_key(text)
    try:
        cached = query_cache_get(vault, key)
        if cached is not None:
            blob, at = cached
            try:
                age_days = (time.time() - time.mktime(time.strptime(at[:10], "%Y-%m-%d"))) / 86400
            except (ValueError, OverflowError):
                age_days = QUERY_CACHE_TTL_DAYS + 1
            if age_days <= QUERY_CACHE_TTL_DAYS:
                return blob_to_vector(blob)
    except Exception:  # noqa: BLE001 — cache is optional
        pass

    vector = embed_one(text, timeout_s=QUERY_TIMEOUT_S)
    if vector is None:
        return None
    try:
        query_cache_put(vault, key, vector_to_blob(vector), EMBED_MODEL)
    except Exception:  # noqa: BLE001 — never fail a search on a cache write
        pass
    return vector


def vector_search(vault: Path, query_vec: list[float], limit: int = 8) -> list[dict]:
    """Cosine-similarity scan over embedded memory lines (exact, in-process).

    Returns the top-``limit`` active memories with a ``score`` in 0..1.
    """
    rows = vector_search_rows(vault)
    eligible = vector_filter(vault)
    scored: list[dict] = []
    for row in rows:
        if not eligible(row["line"]):
            continue
        vec = blob_to_vector(row["vector"])
        if len(vec) != len(query_vec):
            continue
        score = cosine(query_vec, vec)
        scored.append(
            {
                "id": row["id"],
                "doc": row["doc"],
                "line": row["line"],
                "type": row["type"],
                "importance": row["importance"],
                "score": score,
            }
        )
    scored.sort(key=lambda r: r["score"], reverse=True)
    return scored[:limit]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="memory embed", description="enrich the memory index with semantic vectors")
    parser.add_argument("--vault", default=None, help="vault path (default: config/env)")
    parser.add_argument("--limit", type=int, help="max eligible lines to embed (default: all batches)")
    args = parser.parse_args(argv)

    vault = Path(args.vault) if args.vault else resolve_vault()
    result = embed_missing(vault, limit=args.limit)
    if not result["ok"]:
        print(f"embed: {result['reason']}; {result['embedded']} saved; lexical fallback")
        raise SystemExit(1)
    print(f"embed: {result['embedded']} line(s) embedded ({result['total']} total pending → {result['reason'] or 'done'})")


if __name__ == "__main__":
    main()
