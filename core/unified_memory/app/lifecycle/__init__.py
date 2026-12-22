# -*- coding: utf-8 -*-
"""app.lifecycle — the core CLI's lifecycle verbs (P3).

contract     statuses, exit codes, the JSON envelope, error scrubbing
validate     ``memory validate`` (read-only configuration/vault/state check)
commands     ``memory promote`` / ``memory forget`` (dry-run by default)
tasks        ``memory queue`` / ``memory retry`` (core's retry queue)
adapters     optional external adapters: contract, registry, skeletons
maintenance  ``memory maintain backfill|queue-digest|drift``
"""
