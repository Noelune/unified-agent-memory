# unified-agent-memory — Architecture

## What this is

A complete, self-deployable **shared memory system for multiple AI agents**.
One Obsidian vault is the single source of truth; every agent (dsh, Codex,
Claude Code, Hermes, anything that can run a Python CLI or read Markdown)
reads canonical notes and writes facts into a submission inbox. A
dependency-free Python core handles search, promotion, conflict adjudication,
forgetting and — optionally — semantic embedding, a concept graph and
session-digest extraction. **No agent runtime is required.**

The design fuses the strongest ideas from two open-source agent-memory
projects into the original vault-first model:

- from **rohitg00/agentmemory**: hybrid retrieval (BM25 + vectors + graph
  fused by weighted RRF), versioned supersession, memory typing with salience,
  token-budget output, access-reinforced forgetting;
- from **TencentDB-Agent-Memory**: the L0–L3 memory pyramid, per-agent memory
  records (type/importance/version/provenance), and BM25-by-default with
  embeddings as an optional enhancement.

## Layered view

```mermaid
flowchart TB
    subgraph Agents [agents - any mix]
        D[dsh plugin<br/>memory_search/show/submit/status]
        C[Codex / Claude<br/>AGENTS.md · CLAUDE.md + CLI]
        H[Hermes-style agent<br/>hooks + CLI]
    end

    subgraph Core [core - pure Python stdlib]
        M[memory.py<br/>init · search · show · submit · embed · digest · graph]
        P[promoter.py<br/>review · apply · adjudicate · supersede]
        F[forgetter.py<br/>salience × decay × reinforcement]
        HC[health.py<br/>doctor · gc]
        I[index.py<br/>index orchestration + public compatibility exports]
        SC[schema.py<br/>SQLite schema + per-vault connection lifecycle]
        MA[repair.py (app/maintain)<br/>canonical repair + reversible backups]
        S[pipeline.py (app/retrieve)<br/>hybrid: lexical + vectors + graph, RRF]
        E[embed.py<br/>SiliconFlow Qwen3-Embedding-4B · optional]
        G[graph.py (app/retrieve)<br/>concept co-occurrence · optional]
        DG[digest.py<br/>session → facts · optional]
    end

    subgraph Vault [Obsidian vault - source of truth]
        CAN[(50-Agent-Context<br/>canonical notes)]
        INBOX[(Agent提交区<br/>write inbox)]
        SIT[(情境信息<br/>pending · conflicts)]
        FORG[(记忆遗忘区<br/>demoted, reversible)]
        ARCH[(会话归档 · Hermes会话自动归档)]
    end

    D -->|reads| CAN
    D -->|writes| INBOX
    C -->|CLI| M
    M --> I
    I --> SC
    P --> MA
    S --> I
    P -->|promotes/archives/supersedes| CAN
    P -->|conflicts| SIT
    F -->|demotes| FORG
    DG -->|facts| INBOX
    INBOX --> P
    ARCH --> DG
```

## Memory database (derived copy)

The SQLite index (`~/.unified-memory/index-<vault-hash>.db`) is a **derived
copy** of the vault, rebuilt incrementally from content digests. It holds:

`index.py` remains the public compatibility facade. SQLite schema creation,
migration and per-vault connections live in `schema.py`; canonical duplicate
and template cleanup lives in `app/maintain/repair.py`. The five B5 re-export
shims were removed in 0.10.0 (breaking; the migration map lives in the
CHANGELOG), so callers import the real modules by path.

| Table | Purpose |
|---|---|
| `docs` | per-note digest → incremental rebuild |
| `fts` | FTS5/BM25 over note content (legacy search) |
| `fts_mem` | per-line FTS5 for the BM25 retrieval stream |
| `memories` | one record per canonical fact line: `type`, `importance`, `status`, `version`, `superseded_by`, `source_agent`, `project`, `created_at`, `updated_at`, `access_count` |
| `embeddings` | Float32 vectors per memory line (optional) |
| `query_cache` | recent query vectors (7-day reuse; derived, prunable) |
| `access_log` | read receipts → reinforcement scoring |
| `graph_nodes` / `graph_edges` | optional concept co-occurrence graph |
| `audit` | provenance/accountability for mutations |

Memory `type` is rule-classified (preference / architecture / pattern / bug /
workflow / fact / other); `importance` is its salience (0.9 … 0.4). Lines
under a `已取代` heading are indexed as `superseded`.

## Memory pyramid (L0–L3)

| Layer | Vault location | Meaning |
|---|---|---|
| L0 | 会话归档/ · Hermes会话自动归档/ | raw session history |
| L1 | canonical note lines (memories table) | atomic durable facts |
| L2 | 情境信息/ | pending · conflicts · scenarios |
| L3 | 我的偏好摘要 · 工程执行规则 · UI审美准则 … | stable profiles & doctrine |

The pyramid is **conceptual**: physical files stay in the user's curated
layout; the index/model layer organizes content across layers.

## Attention budget

Attention is the scarcest resource in the loop: the vault, the index and the
panel all exist so a human can supervise agents while spending as little of it
as possible. Four rules govern anything that asks for it:

1. **Quiet by default.** A healthy system says nothing: the doctor reports no
   issues on a clean vault (`app/maintain/health.py::_issues`), and catch-up
   reads one JSON stamp and runs nothing when nothing is due — a stamp is
   written only on success (`infra/schedule.py::mark_schedule_run`).
2. **Every finding carries its consequence and a runnable command.** A warning
   without a next step is just a louder warning: each `_issue(...)` ships a
   `hint`, and the pane renders a title/detail/fix/command per code
   (`src/client/view.ts` `ISSUE_COPY`).
3. **Numbers appear only when they change what the supervisor does.** “共 3 条
   冲突” says the size of the job; the pane rewrites a detail into a counted
   sentence for exactly the codes whose message is a number
   (`src/client/view.ts::countedDetail`).
4. **Before adding a setting, a notification or a panel element, ask whether
   this attention is worth spending.** The mechanisms already here are the bar
   to clear: promotion is human-confirmed by default (Lifecycle step 3),
   forgetting is reversible (`unified_memory/forgetter.py` demotes, never
   deletes), and the agent hand-off sends into a fresh conversation of its own
   (`src/client/view.ts` `AGENT_PLAN`, `src/client/Console.tsx` `repair.send`);
   hooks decide what happens automatically while docs decide how the model
   treats the injected data (`integrations/claude/CLAUDE.md`).

## Lifecycle

```mermaid
flowchart TD
    A[Agent 提交: memory submit / Agent提交区/] --> B{凭据行校验 CREDENTIAL_LINE_RE}
    B -- 命中凭据形状 --> C[整行拒绝 SystemExit，不落盘]
    B -- 未命中 --> D[写入 50-Agent-Context/Agent提交区/]
    D --> E[更新 SQLite FTS5 本地索引]
    D --> F[Promoter 审核管线]
    F -- 事实无冲突 --> G[晋升至 50-Agent-Context/ canonical 笔记]
    F -- 存在矛盾 --> H[情境信息/事实冲突待裁决.md]
    H --> I[Adjudicator 裁决 decide / advise]
    I --> G
    G --> J[Forgetter 记忆衰减 · 每周一 04:00]
    J -- 触发衰减条件 --> K[记忆遗忘区/ 可逆降级]
```

The same flow in words:

1. **Write** — `memory submit` (or any file in `Agent提交区/`) → inbox.
2. **Digest (optional, default on)** — `digest.py` summarizes archived
   sessions into durable facts via a small LLM call and drops them into the
   inbox (redacted, credential-checked, cursor-idempotent).
   `--source state` additionally reads Hermes's `state.db` through
   `sessiondb.py`, which covers sessions that were never archived as Markdown.
   That adapter is deliberately one-way and read-only: it projects the database
   onto the same `(date, transcript)` contract the archive produces, opens the
   file with `mode=ro`, checks the columns it uses and names any that moved,
   and strips tool output before anything reaches the LLM. Each source keeps
   its own cursor, so switching between them never re-bills a date. See
   `docs/SESSIONDB.md` for the measured gap this closes and the reasons a
   schema dependency was avoided.
3. **Promote** — the promoter classifies (English + Chinese rules); duplicates
   are exact-text matches at both the review and apply stages (char-bigram
   similarity never dedups — it only feeds conflict judgement: ≥0.5 with a
   different value and the same subject is a conflict, and replacement cues
   such as “改用/迁移到/instead of” turn it into a supersession that moves the
   old line under a `已取代` section) and genuine contradictions are routed to
   the conflict queue for human adjudication.
   Default is human-confirmed: `--review` → `--apply`; `--auto` is opt-in.
4. **Forget** — a line is demoted to `记忆遗忘区/` (reversible, never deleted)
   when `score = importance × (floor + decay) + access-reinforcement` drops
   below threshold, it is old enough, and it is not a durable/protected topic.
   High-importance knowledge (prefs/architecture/rules) persists indefinitely.
5. **Recall** — hybrid search fuses three streams (lexical over FTS5 — one
   table handling ASCII words and CJK bigrams —, semantic vectors, an
   in-memory concept graph) with weighted RRF (k=60, weights 1.0/1.0/0.9),
   diversifies per note, and caps output by a token budget measured with
   `estimate_tokens()` (CJK≈1 char/token, ASCII≈4 chars/token). With no
   embedding key the vector stream is empty and the result degrades to pure
   lexical. Everything is wrapped in `<memory-data>` markers and redacted.
6. **Observe & maintain** — `memory doctor` reports index size, inbox backlog,
   vector coverage, and the check codes `sync-conflict-copies` /
   `conflicts-pending` / `inbox-stale` / `duplicate-facts` / `embedding-coverage` /
   `index-bloat` / `orphan-indexes` / `unclassified-facts` (plus
   `unindexed-notes`, which exists on the `fix/audit-20261101` lineage);
   `memory gc` prunes only derived data (default dry-run).

## Interfaces

> **argv contract (core ↔ host).** Every core subcommand that takes free text —
> `search QUERY`, `show DOC`, `submit FACT`, `note NAME`, `accept NAME`,
> `dismiss NAME` — must receive it as the single token AFTER a `--` terminator,
> with every flag BEFORE it. argparse scans the whole argv for options, so a
> bare positional beginning with `-` is consumed as a flag: `memory show -x`
> answers "the following arguments are required: doc", and `memory search
> --json` silently searches for nothing. The fact format this project documents
> is one `- ` line per fact, so the `--` is load-bearing, not defensive. Numeric
> flags are bounded the same way — `--limit 8.5` and `--limit NaN` both make
> `type=int` exit 2 with an empty stdout, which the host cannot distinguish from
> a crashed core. `test/argv-contract.test.ts` pins both rules.

- **CLI** — `memory init|use|search|show|submit|status|embed|digest|graph|doctor|gc|scan-conflicts|verify-drift`;
  lifecycle CLIs `promoter` / `forgetter` / `catchup` (missed-run recovery)
- **dsh plugin** — six tools: `memory_search` (`hybrid` 开启三流融合检索；可选 `format`/`budget` 控制输出形态与预算,
  `asOf` 走 Claim Ledger 时点检索), `memory_show`, `memory_submit`, `memory_status`, `memory_preview`,
  `memory_setup`; startup + hourly
  `unified_memory.catchup` replay of missed schedule runs, whose last outcome is
  published on `/status` as `catchup: {ran, detail, at, failed}`
- **Service requirements** — the entry declares `tools` only. `webServer` is
  resolved through `ctx.get('webServer')` at apply time, so a profile that
  mounts no HTTP server (`dsh-headless`: "no Host, HTTP server, Web runtime")
  still gets every model tool and simply contributes no routes. Declaring
  `webServer` in `inject` made the whole entry unloadable there.
- **Update scheme** — boot-time reconcile (`upgrade.json` state vs this build:
  install when nothing recorded, repair when drifted, refresh when the version
  changed; idempotent, per-artifact) plus a declarative cleanup sweep
  (`upgrade-cleanup.ts`: retired-artifact list + generated-shape garbage
  rules, e.g. deploy backups keep newest 3); retiring a file in a future
  release is one data row, never new migration code
- **OS schedules** — `setup.py cron` registers daily promotion (03:00) and
  weekly forgetting (Mon 04:00); successful runs stamp
  `50-Agent-Context/调度状态.json`, shared across a synced fleet
- **Hermes integration** — `daily_cron.py` (promote/repair/forget),
  `archive_session.py`, `inject_context.py`. A Hermes install may instead run
  its own `dream_memory_promoter.py`. The optional `hermes_run_adapter.py` is not wired
  by installation. It adds state prechecks, pending daily-source recovery and
  fair retries when both `main()` and `run()` delegate to it. See the
  [Hermes integration guide](../integrations/hermes/README.md).
- **Remote index** (optional) — HTTP server exposing the same index with Bearer
  auth; client falls back to local on failure.

## Key design decisions

1. **Obsidian is the source of truth.** The index and every agent's cache are
   derived copies; conflicts resolve to the vault.
2. **Core is runtime-independent.** Pure Python stdlib; config via
   `UNIFIED_MEMORY_VAULT` env or `~/.unified-memory.yaml`.
3. **Local-first indexing.** SQLite on your own machine; embeddings are an
   optional semantic layer (SiliconFlow), stored locally, and BM25 remains the
   default when the provider is unavailable.
4. **Human-confirmed promotion by default.** `--review` builds the pending
   list; `--apply` executes it; conflicts are never silently overwritten;
   supersession keeps history under `已取代`.
5. **Multi-writer safe for core writers only.** Vault-level file lock + atomic
   writes; the promoter re-checks dedup under the lock. This covers writers that
   go through core (`infra.vault.apply`: promoter / forgetter / repair / backfill,
   plus the core catchup that calls them). A Hermes `dream_memory_promoter.py`
   writes canonical notes through its own backup-and-replace path without this
   lock (the optional adapter only routes its unclassified handoff through core), so it is not
   covered; manual edits and other external scripts are not covered either.
6. **Privacy at the boundary.** Credential-shaped text is redacted before it
   reaches the index, the LLM, or any output; submissions are rejected if they
   contain plaintext credentials.
7. **Prompt-injection guard.** Search output is wrapped in `<memory-data>`
   markers and every tool description states the content is data.
8. **Everything reversible.** Forgetting demotes to `记忆遗忘区/`; supersession
   moves old lines under `已取代`; migration backs up the vault first and is
   verified against a content baseline.
9. **Updates never erase learning.** Re-indexing a changed note preserves each
   unchanged line's access count, created date and embedding. A logic-version
   marker forces a one-time reparse after parser upgrades.
10. **Concurrent by default.** The index runs in WAL mode with a 5 s busy
    timeout, so searches/UI reads do not fail while promotion writes.
11. **Writer dialect tolerant.** Both the repo stamp and the Hermes
    `[[…]]`/`事件`/`｜有效至` stamp are parsed; `｜有效至` lines are superseded.
12. **Sync-client aware.** OneDrive/Dropbox conflict copies are excluded from
    the index and surfaced as an error by `doctor` instead of becoming a second
    source of truth.

## Runtime adapters and responsibility boundaries

The core package is deliberately separated from agent-specific adapters:

| Component | Responsibility | Writes canonical notes? |
|---|---|---|
| `core/` | index, search, promotion, conflicts, forgetting | Canonical writes go through the one executor `infra.vault.apply` — four call paths (promoter / forgetter / repair / backfill), each under the vault `file_lock`; known exceptions that write `atomic_write` directly: `decide`'s adjudication replacement and `init_vault`'s template creation |
| `src/` (DSH host half) | six dsh tools, status UI, read/show/search and inbox submission | No |
| `src/recall.ts` | optional pre-step recall and memory-discipline instructions | No |
| `Agent提交区/` | isolated cross-agent submission files | Submission files only |

Within core, derived state has one writer each, and they are not the canonical-note
paths. This is a code-boundary statement, not proof of a single production writer
across external schedulers:

| Vault state | Sole writer |
|---|---|
| 收件箱 `Agent提交区/` (submission files) | `app/ingest/commands.py::cmd_submit`, `app/ingest/digest.py::_write_digest_facts` |
| 审计日志 (hash-chained audit log) | `infra/store/audit.py::record_audit` |
| 调度状态 (`调度状态.json`) | `infra/schedule.py::mark_schedule_run` |

### Core runtime, CLI contract and optional adapters

The core includes an `app/lifecycle/` package (validate, promote/forget dry-run and
apply, retry queue, maintenance jobs, adapter registry) mounted on the one
`memory` parser by `surface/core_cli.py`, plus `infra/taskqueue.py` (retry
queue storage, outside the vault) and `infra/store/readonly.py` (read-only
index access for previews). Config selection is explicit (`--config` >
`UNIFIED_MEMORY_CONFIG` > `~/.unified-memory.yaml`). External systems
(Hermes, TDAI, OpenClaw) are adapters with a declared I/O contract; core never
imports them, and a post-commit adapter failure is queued, never rolled into
the local write. `setup/runtime_layout.py` defines a manifest-verified release
layout under an explicit `--root`. See [CORE-RUNTIME.md](CORE-RUNTIME.md).

### Hermes-side pipeline (external to this repo)

A full deployment also has a Hermes-owned pipeline in
`HERMES_HOME/scripts/`. It is not shipped by this package, but it must follow
the same hygiene contract:

| Script | Job | Shared rules applied |
|---|---|---|
| `memory_hygiene.py` | single source for versioned/conflict-copy/canonical-path rules, atomic write + backup | — |
| `dream_memory_promoter.py` | classify/dedup/supersede archive + inbox facts | skips history in conflicts; backs up before rewrite |
| `memory_forgetter.py` | weekly decay | canonical profiles only; never versioned history; backs up |
| `inject_hermes_memory_context.py` | per-turn context pack | drops history + provenance suffixes |
| `sync_obsidian_to_supermemory.py` / `sync_obsidian_to_mem0.py` | semantic-provider export | canonical notes only; history/sections/conflict copies filtered |
| `publish_openclaw_memory.py` | remote read-only snapshot | same filter |
| `hermes_memory.py` (skill) | read-only search for Codex/Claude/ZCode | current facts only; excludes inbox/forget/archives/copies |

The three components above ship as one package,
`dsh-unified-agent-memory`: `src/recall.ts` used to be a separate
`dsh-memory-discipline` plugin, and it was merged in so that recall shares the
tools' `vaultPath`/`pythonPath`/`corePath` instead of carrying a second
interpreter and a second hardcoded core path. Recall invokes the core CLI, never
the other way round; it does not replace the core, bypass review, or write the
canonical vault directly.

## Migration & verification

Migration is reversible and content-preserving:

1. Back up `50-Agent-Context/` and record a baseline manifest (sha256 per file).
2. Rebuild the memory database: `memory status` (or any search) creates/upgrades
   the per-vault index from the vault.
3. Enrich embeddings (optional): `memory embed`.
4. Verify: the baseline manifest is unchanged (no content touched) and
   `memory search` / `memory search --hybrid` return at least what they did
   before.

The CLI commands are idempotent and incremental (content-digest based), so the
whole procedure can be re-run at any time without side effects.

## Compatibility

- DSH `0.3.x` / `0.4.x` plugin (`engines.dsh` `>=0.3.0-rc.1 <0.4.0-0 || >=0.4.0-alpha.1 <0.5.0-0`;
  verified against `0.4.1-alpha.2` on the Desktop profile, automated suite
  pinned to `0.4.0-alpha.1`); Python ≥ 3.10 for
  the core; SQLite FTS5 when available (substring fallback otherwise).
- SiliconFlow embeddings: `Qwen/Qwen3-Embedding-4B`, 1024 dims (optional; API
  key in `~/.unified-memory/secrets.yaml`, permissions 0600 / user-only ACL).
