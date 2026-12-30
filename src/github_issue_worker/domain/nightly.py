"""The nightly prereleases of the worker itself, as an update sees them (F10.12)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

_TAG = re.compile(r"nightly-\d{8}")
_WHEEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*\.whl")


@dataclass(frozen=True, slots=True)
class Nightly:
    tag: str
    wheel: str
    """The file name of its wheel."""
    sha256: str


def newest_nightly(releases: Iterable[Mapping[str, Any]]) -> Nightly | None:
    """The newest one with a complete wheel; one still being uploaded is not taken yet."""
    found = [
        Nightly(release["tag_name"], asset["name"], digest.removeprefix("sha256:"))
        for release in releases
        if _TAG.fullmatch(release["tag_name"]) and not release["draft"]
        for asset in release["assets"]
        if _WHEEL.fullmatch(asset["name"])
        and asset["state"] == "uploaded"
        and (digest := asset.get("digest") or "").startswith("sha256:")
    ]
    return max(found, key=lambda nightly: nightly.tag, default=None)
