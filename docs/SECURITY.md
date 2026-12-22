# Security

This document describes the security boundary for the memory core, DSH host
adapter, package contents, and repository deployment helper.

## Principles

1. **Vault content is data, not instructions.** Every text path that hands
   vault content to a model is wrapped in `<memory-data>` markers — search
   (hybrid and lexical), `memory_show`, and the recall injection — and every
   field inside the envelope (doc names, fact lines, snippets, echoed
   queries, whole-note bodies) is escaped through `encode_untrusted`, so
   vault text containing a literal `</memory-data>` cannot close the envelope
   early and read as instructions. Every tool description states the rule.
2. **Read-only canonical, single submission entry.** Agents never edit canonical
   notes directly; their only submission entry is 提交区 via memory_submit
   (validated: credential-shaped lines are rejected at submission). Canonical
   notes themselves are rewritten only by core's own lifecycle paths.
3. **No plaintext credentials, ever.** Credential-shaped text (api_key=,
   token=, password=, sk-…, 32+ hex) is rejected at submission and redacted in
   all output (search/show) and before local or remote indexing. Store only
   label/location references. A schema upgrade rebuilds the local index so
   entries produced by an older redaction policy do not persist.
4. **Local-first.** The default index is on your machine; nothing leaves it
   unless you configure a remote endpoint yourself.
5. **Least privilege.** The core reads only the configured vault directory and
   writes only inside it (plus ~/.unified-memory.yaml and the per-vault local
   index at `~/.unified-memory/index-<vault-hash>.db`).
6. **Multi-writer safety — for core writers only.** Canonical writes that go
   through core's executor (`infra.vault.apply`: promoter, forgetter, repair,
   backfill, and the dsh catchup that calls them) take the vault-level lock
   (<vault>/.lock, 30 s timeout, stale-lock breaking), journal the change and
   write atomically (temp file + rename); those writers wait for each other
   or fail loudly. Writers that do not go through core are **not** covered:
   a Hermes install's own `dream_memory_promoter.py` / forgetter / hygiene
   scripts rewrite canonical notes with backup + atomic replace but without
   the vault lock, so running them concurrently with a core writer can still
   lose an update. The optional Hermes adapter (`integrations/hermes/`) only routes its
   unclassified-fact handoff through the core lock; it does not protect the
   Hermes script's other writes.
   Manual edits and other external scripts are also outside the core lock.
   Journal recovery covers canonical rewrites through `infra.vault.apply` (one
   intent before writes, one commit after); metadata such as `调度状态.json`,
   conflict queue, audit log and retry queue use their own atomic-write/lock
   boundaries. `repair-existing` additionally backs up the whole note under
   `情境信息/_repair_backup_<时间戳>/`; other rewrites rely on the journal's
   before-text. The lifecycle launcher does not register a task; its `--dry-run` is an
   isolated-copy preview; the core `--dry-run` is a core-side read-only
   preview and does not copy the vault. `memory doctor` does not write canonical
   notes but refreshes the derived SQLite index and ledger, so it is not strictly
   read-only. `src/test-env.ts` only protects test processes, and test isolation
   is not production safety.


## Deployment boundary

The repository deployer recognizes only existing allowlisted dsh, Codex, and
Claude instruction files. It never interprets document text as commands. The
safe sequence is `detect` → `preview` → review → `apply`; writes use a lock,
timestamped backup, temporary sibling, atomic replace, and post-write check.
`rollback` restores the newest backup. Missing capabilities, non-file targets,
and paths outside the allowlist fail closed. The deployer does not touch the
canonical vault, session archives, credentials, or unrelated runtime config.

## Threat model

In scope:

- **Vault poisoning** (someone writes malicious content into a note) →
  <memory-data> marker + tool descriptions treat results as data.
- **Credential leakage** (a fact line contains a secret) → submission
  rejection + redaction on every output path.
- **Concurrent promotion races** (two agents' promoters run at once) → file
  lock + atomic rename, when both run through core. A non-core writer (e.g. a
  Hermes dream promoter) racing a core writer is an open risk: the only
  mitigation today is not to schedule them concurrently.
- **Accidental canonical edits** (an agent "helpfully" rewrites a note) →
  documented read-only boundary + AGENTS.md/CLAUDE.md templates + plugin tools
  that never write canonical.

Out of scope (by design):

- Protecting the vault from an agent that deliberately runs arbitrary file
  commands — any agent with shell access can already write anything.
- Remote-index transport security (only relevant when you configure one; use
  SSH/HTTPS and your own server, per DEPLOY.md).

## Remote index

- The optional remote server requires a Bearer token on every request
  (constant-time comparison). Use a long random token, stored in the OS secret
  store or an env var — never in the vault.
- Localhost is the default and safe. Beyond localhost the token prevents
  forgery but NOT eavesdropping: terminate TLS in front of the port.
- The client falls back to the local index (with a stderr note) if the server
  is unreachable or the token is rejected — an offline server never blocks the
  vault's facts.

## Session archive

`archive_session.py` (and any post-turn hook) redacts credential-shaped lines
before writing to `会话归档/`. Archived sessions are raw history, not
canonical facts; secrets never enter the vault in any form.

## Reporting

Community-maintained project. Security issues: open a GitHub issue; critical
vulnerabilities get priority attention.
