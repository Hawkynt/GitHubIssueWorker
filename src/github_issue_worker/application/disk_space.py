"""Whether the disk the work happens on has room for another run (F10.13)."""

from __future__ import annotations


def shortage(free: float, needed: float) -> str:
    """The free and the needed space, in GB, while too little is free; empty while it is enough."""
    return f"{free:.1f} GB free, {needed:g} GB needed" if free < needed else ""
