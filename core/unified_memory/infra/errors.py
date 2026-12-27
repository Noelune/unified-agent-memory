from __future__ import annotations


class VaultMissing(RuntimeError):
    """This machine has no memory vault at the resolved path."""
