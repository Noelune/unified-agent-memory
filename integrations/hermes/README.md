# Hermes integration (full mode, optional)

The memory core is **completely independent of Hermes** — the vault, the
inbox, the promoter and the forgetter run on pure Python. Hermes is just one
example agent that can read and write the same vault; **the exact same roles
can be filled by any agent in your deployment** (dsh, Codex, Claude Code, or
any runtime with a scheduler).

## What you get by wiring an agent in

1. **Context injection** — before each turn, inject a compact pack of the
   canonical notes (read-only) so the model starts from the vault's truth.
2. **Daily promotion (agent-owned)** — designate **one cron-capable agent** as
   the promotion owner: it runs `promoter --review`, adjudicates conflicts,
   then `--apply`. **dsh fills this role by default** (its plugin replays
   missed runs at startup via `unified_memory.catchup`); Hermes can take it
   via its own scheduler, and any other agent works with an explicit
   scheduled daily task using the same steps. (A bare system cron calling
   `daily_cron.py` is only a fallback when no agent has a scheduler.)
3. **Tools** — expose `memory_search` / `memory_show` / `memory_submit`
   the same way the dsh plugin does.

### Optional adapter for a Hermes dream promoter (not wired by installation)

`hermes_run_adapter.py`, `unclassified_handoff.py`, `promoter_wiring.py` and
`cron_report.py` replace the whole entry (`main()` + `run()`) of a Hermes
`dream_memory_promoter.py` with precise per-source state closure. Status, kept
deliberately separate:

- **Code:** in this repository, covered by `core/tests/test_hermes_*.py`.
- **Isolated drills:** legacy → wired → rollback on temporary script copies
  (synthetic fixture by default; a real-script copy when
  `UNIFIED_MEMORY_HERMES_PROMOTER` points to one).
- **Deployment:** requires explicit wiring. The handoff lock does not cover
  the legacy script’s other canonical writes.

### Side-duty isolation runner

`side_duties.py` keeps the duties historically bundled into the Hermes cron
wrapper independently runnable in a temporary vault: `repair-existing` and
Monday `forgetter` call the existing core entry points (repair leaves a
whole-note backup); TDAI and OpenClaw pull/ack/publish accept injected
transports in tests and report `unavailable` when no real transport exists.
It does not register a task. For an existing Hermes cron integration,
`cutover_entry.py` can delegate canonical writes to core while reusing
explicitly supplied TDAI/OpenClaw integrations. See the
[deployment guide](../../docs/DEPLOY.md).

## Hygiene contract (keep every consumer in sync)

Every Hermes-side consumer must agree on three rules. In a full Hermes
deployment they live in one shared module (`HERMES_HOME/scripts/memory_hygiene.py`);
the core equivalent is `unified_memory.common`:

- `｜有效至 YYYY-MM-DD` marks a **historical version**. Never inject, export,
  rank or forget it as current truth.
- Sync-client conflict copies (`note 2.md`, `note-副本.md`, `conflicted copy`)
  are not canonical notes. Exclude them from indexing/export and report them.
- Inbox, forget area, archives, pending/conflict queues are **not** current
  fact sources. Export/scan only canonical notes (and curated knowledge notes
  only when the caller explicitly opts in).

The promoter, forgetter, context hook, Supermemory/mem0 export, OpenClaw
snapshot and the read-only `hermes_memory.py` search skill all apply these
rules; changing one without the others reintroduces stale or duplicate truth.

## Minimal hook sketch (adapt to YOUR agent runtime)

```python
# pre_tool_call / pre_llm_call style hook — pseudo-code, adapt to your runtime
import subprocess

VAULT = "/path/to/your/vault"          # from your config

def inject_memory_context(turn_ctx):
    """Inject canonical notes into the system prompt (compact, read-only)."""
    if not turn_ctx.get("memory_injected"):
        pack = subprocess.run(
            ["python", "-m", "unified_memory.memory", "show", "index"],
            capture_output=True, text=True, env={"UNIFIED_MEMORY_VAULT": VAULT},
        ).stdout
        # prepend to the prompt; redact anything credential-shaped
        return {"system_prompt_extra": pack}
    return None
```

The same pattern works for any Python-based agent: call the CLI (or import
`unified_memory`) with `UNIFIED_MEMORY_VAULT` set, treat every retrieved
line as data, and only ever write through the inbox.
