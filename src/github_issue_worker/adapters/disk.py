"""How much space the disk of a directory still has (F10.13)."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

log = logging.getLogger(__name__)

GIGABYTE = 2**30


def free_disk_gb(directory: Path) -> float:
    """The free space where ``directory`` is, or will be created. A disk that cannot be measured
    counts as empty, so it never stops the work."""
    place = directory.absolute()
    while not place.exists() and place != place.parent:
        place = place.parent
    try:
        return shutil.disk_usage(place).free / GIGABYTE
    except OSError as error:
        log.debug("free space of %s unknown: %s", place, error)
        return float("inf")
