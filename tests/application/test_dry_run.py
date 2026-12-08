"""F10.4: a dry run writes nothing to GitHub or the claim refs, and logs each write left out."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from github_issue_worker.application.dry_run import DryRunClaims
from github_issue_worker.application.github_host import GitHubHost
from github_issue_worker.domain.claim import Claim, ClaimPolicy, Holder
from github_issue_worker.ports.claims import ClaimConflict
from tests.application.test_github_host import MUTATION_IDS, MUTATIONS, REPO, RecordingApi
from tests.fakes import InMemoryClaimStore

NOW = datetime(2026, 11, 25, 12, tzinfo=UTC)
LINKED = {"data": {"repository": {"id": "R", "issue": {"id": "I", "linkedBranches": {}}}}}


class _Api(RecordingApi):
    """Answers reads like GitHub would, so a dry-run operation gets as far as its writes."""

    def request(self, method: str, path: str, **kwargs: object) -> object:  # type: ignore[override]
        if (method, path) == ("POST", "graphql"):
            self.calls.append((method, path, kwargs.get("body")))
            from github_issue_worker.ports.github import Response

            body = kwargs.get("body")
            assert isinstance(body, dict)
            assert "mutation" not in body["query"], "a dry run sent a GraphQL mutation"
            return Response(200, {}, LINKED)
        return super().request(method, path, **kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize("operation", MUTATIONS, ids=MUTATION_IDS)
def test_given_dry_run_when_the_host_would_write_then_nothing_is_sent_and_it_is_logged(
    operation: Callable[[GitHubHost], object], caplog: pytest.LogCaptureFixture
) -> None:
    api = _Api({("GET", f"repos/{REPO}/issues/1/labels"): [{"name": "worker:working"}]})
    gh = GitHubHost(api, REPO, dry_run=True)

    with caplog.at_level("INFO"):
        operation(gh)

    sent = [(method, path) for method, path, _ in api.calls]
    assert all(method == "GET" or path == "graphql" for method, path in sent)
    assert "dry run, not written" in caplog.text


def test_given_dry_run_when_a_pull_request_is_opened_then_a_synthetic_one_comes_back() -> None:
    gh = GitHubHost(RecordingApi(), REPO, dry_run=True)

    pull = gh.create_pull_request("issue/1-x", "main", "+ title", "body")

    assert (pull.head_ref, pull.base_ref, pull.title, pull.body) == (
        "issue/1-x",
        "main",
        "+ title",
        "body",
    )


def test_given_a_dry_run_when_a_sub_issue_is_created_then_its_number_is_synthetic() -> None:
    gh = GitHubHost(RecordingApi(), REPO, dry_run=True)

    assert gh.create_sub_issue(1, "title", "body", []) == 0


def test_given_no_dry_run_when_the_host_writes_then_the_request_is_sent() -> None:
    api = RecordingApi()
    GitHubHost(api, REPO).comment(1, "text")

    assert [method for method, _, _ in api.calls] == ["POST"]


def test_given_a_dry_run_and_a_suspended_repository_when_writing_then_suspension_still_wins() -> (
    None
):
    from github_issue_worker.ports.repository import RepositorySuspended

    def suspended() -> None:
        raise RepositorySuspended("lost push access")

    gh = GitHubHost(RecordingApi(), REPO, before_write=suspended, dry_run=True)
    with pytest.raises(RepositorySuspended):
        gh.comment(1, "text")


# --- claims --------------------------------------------------------------------------------------

POLICY = ClaimPolicy(timedelta(days=7), timedelta(days=1))
HOLDER = Holder("m-1", "w")


def _claim(issue: int = 7) -> Claim:
    return POLICY.new_claim(issue, HOLDER, NOW, f"issue/{issue}")


class _Untouchable(InMemoryClaimStore):
    def create(self, claim: Claim) -> str:
        raise AssertionError("a dry run created a claim")

    def replace(self, expected: str, claim: Claim) -> str:
        raise AssertionError("a dry run replaced a claim")

    def delete(self, issue: int, expected: str) -> None:
        raise AssertionError("a dry run deleted a claim")


def test_given_dry_run_when_a_claim_is_created_renewed_released_then_each_is_only_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    claims = DryRunClaims(_Untouchable())

    with caplog.at_level("INFO"):
        created = claims.create(_claim())
        renewed = claims.replace(created, POLICY.renewed(_claim(), NOW))
        claims.delete(7, renewed)

    assert caplog.text.count("dry run, not written") == 3
    assert "refs/ghiw/claims/7" in caplog.text
    assert claims.read(7) is None and claims.issues() == []


def test_given_a_dry_run_claim_when_read_back_then_it_is_the_one_kept_in_memory() -> None:
    claims = DryRunClaims(InMemoryClaimStore())

    version = claims.create(_claim())

    stored = claims.read(7)
    assert stored is not None and stored.version == version and stored.claim == _claim()
    assert claims.issues() == [7]
    assert claims.history(7, 10) == [_claim()]


def test_given_a_stored_claim_when_a_dry_run_replaces_it_then_the_store_keeps_the_original() -> (
    None
):
    store = InMemoryClaimStore()
    store.force_create(_claim())
    claims = DryRunClaims(store)
    before = store.read(7)
    assert before is not None

    claims.replace(before.version, POLICY.renewed(_claim(), NOW + timedelta(hours=1)))

    assert store.read(7) == before
    after = claims.read(7)
    assert after is not None and after.claim.renewed_at == NOW + timedelta(hours=1)
    assert claims.history(7, 10)[-1] == after.claim


def test_given_a_dry_run_when_a_write_names_a_stale_version_then_it_conflicts_like_a_real_one() -> (
    None
):
    store = InMemoryClaimStore()
    store.force_create(_claim())
    claims = DryRunClaims(store)

    with pytest.raises(ClaimConflict):
        claims.create(_claim())
    with pytest.raises(ClaimConflict):
        claims.replace("stale", _claim())
    with pytest.raises(ClaimConflict):
        claims.delete(7, "stale")
    with pytest.raises(ClaimConflict):
        claims.delete(8, "")


def test_given_a_dry_run_deleted_a_stored_claim_when_listing_then_it_is_gone() -> None:
    store = InMemoryClaimStore()
    store.force_create(_claim(7))
    store.force_create(_claim(8))
    claims = DryRunClaims(store)
    stored = store.read(7)
    assert stored is not None

    claims.delete(7, stored.version)

    assert claims.issues() == [8]
    assert claims.history(7, 10) == []
    assert store.issues() == [7, 8]
