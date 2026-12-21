# -*- coding: utf-8 -*-
"""Console encoding guard (moved verbatim from common.py, B1).

Every CLI module imports ``common`` (now: the shim, which imports this), so the
module-level call below still covers all of them exactly as before. Importing
this module is the side effect; nothing else may move console state.
"""
from __future__ import annotations

import json
import sys


def ensure_utf8_console(stream=None) -> None:
    """Make a text stream tolerate CJK output on non-UTF-8 consoles.

    Windows gives Python a cp1252 stdin/stdout/stderr when it is not a real
    console (CI runners, redirected pipes), and core prints CJK paths such as
    记忆遗忘区. Without this the encode raises UnicodeEncodeError and the
    command dies — hooks swallow that into empty stdout, scheduled jobs exit 1.
    Every CLI module that imports this file is covered by the call at the
    bottom. Safe on streams that cannot be reconfigured.
    """
    targets = (sys.stdin, sys.stdout, sys.stderr) if stream is None else (stream,)
    for target in targets:
        reconfigure = getattr(target, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError, AttributeError):
            pass  # detached or already-closed stream: leave it as-is


ensure_utf8_console()


def emit_json(command: str, data: dict) -> None:
    """Print one machine-readable JSON envelope (moved from memory.py, B5.2).

    Vault-derived values carry ``untrusted: true`` on their record instead of
    the text DATA envelope, because this stream is consumed by scripts that
    must treat those fields as data. See docs/JSON-CONTRACT.md.
    """
    print(json.dumps({"ok": True, "command": command, "data": data}, ensure_ascii=False))
