"""Which nightly is the newest one that can be installed (F10.12)."""

from __future__ import annotations

from typing import Any

from github_issue_worker.domain.nightly import Nightly, newest_nightly

WHEEL = "github_issue_worker-0.1.0-py3-none-any.whl"


def release(tag: str, **changes: Any) -> dict[str, Any]:
    asset = {"name": WHEEL, "state": "uploaded", "digest": f"sha256:{tag}"}
    source = {"name": "github_issue_worker-0.1.0.tar.gz", "state": "uploaded", "digest": "sha256:0"}
    return {"tag_name": tag, "draft": False, "assets": [source, asset], **changes}


def test_given_several_releases_then_the_newest_nightly_by_date_is_taken() -> None:
    releases = [
        release("v20270101"),
        release("nightly-20261208"),
        release("nightly-20261230"),
        release("nightly-20261206"),
    ]
    assert newest_nightly(releases) == Nightly("nightly-20261230", WHEEL, "nightly-20261230")


def test_given_a_nightly_that_is_not_complete_then_the_one_before_is_taken() -> None:
    uploading = {"name": WHEEL, "state": "starter", "digest": None}
    releases = [
        release("nightly-20261205", draft=True),
        release("nightly-20261204", assets=[]),
        release("nightly-20261203", assets=[uploading]),
        release("nightly-20261202"),
    ]
    newest = newest_nightly(releases)
    assert newest is not None and newest.tag == "nightly-20261202"


def test_given_a_wheel_name_that_is_a_path_or_no_nightly_then_there_is_none() -> None:
    odd = {"name": "../x.whl", "state": "uploaded", "digest": "sha256:1"}
    assert newest_nightly([release("nightly-20261202", assets=[odd]), release("v1")]) is None
