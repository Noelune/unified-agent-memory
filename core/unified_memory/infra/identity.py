# -*- coding: utf-8 -*-
"""Cross-runtime file identity helpers.

Windows CPython builds report different ``st_dev`` values for the same file
(observed between 3.11 and 3.14). Including it in content/version identities
makes the same vault look changed after switching interpreters, which breaks
inventory verification, manifest pinning and lock identity. Normalize the
device on Windows while keeping POSIX st_dev unchanged.
"""
from __future__ import annotations

import os


def stable_device(info) -> int:
    """A process-independent device id for a stat result."""
    return 1 if os.name == "nt" else (getattr(info, "st_dev", 0) or 0)
