"""How much memory this machine can still give to a new run (F13.10)."""

from __future__ import annotations

import psutil

GIGABYTE = 2**30


def available_memory_gb() -> float:
    """Memory available without swapping, as the operating system estimates it."""
    return float(psutil.virtual_memory().available) / GIGABYTE
