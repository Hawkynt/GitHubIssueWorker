from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import pytest

from github_issue_worker.application.github_host import GitHubHost
from github_issue_worker.ports.github import GitHubError, Response
from github_issue_worker.ports.repository import WORKER_LABELS

REPO = "Hawkynt/ShiftDiff"


class RecordingApi:
    def __init__(self, routes: dict[tuple[str, str], Any] | None = None) -> None:
        self.routes = routes or {}
        self.calls: list[tuple[str, str, Any]] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: Any = None,
    ) -> Response:
        self.calls.append((method, path, body))
        reply = self.routes.get((method, path))
        if isinstance(reply, Exception):
            raise reply
        return Response(200, {}, reply)


def host(routes: dict[tuple[str, str], Any]) -> tuple[GitHubHost, RecordingApi]:
    api = RecordingApi(routes)
    return GitHubHost(api, REPO), api


def test_info_reads_branch_push_and_merge_methods() -> None:
    gh, _ = host(
        {
            ("GET", f"repos/{REPO}"): {
                "default_branch": "main",
                "permissions": {"push": True},
                "allow_squash_merge": True,
                "allow_merge_commit": False,
                "allow_rebase_merge": False,
            }
        }
    )
    info = gh.info()
    assert (info.default_branch, info.can_push, info.merge_methods) == ("main", True, ("squash",))


def test_role_prefers_role_name_and_is_cached() -> None:
    path = f"repos/{REPO}/collaborators/alice/permission"
    gh, api = host({("GET", path): {"permission": "write", "role_name": "maintain"}})
    assert gh.role("alice") == "maintain"
    assert gh.role("alice") == "maintain"
    assert len(api.calls) == 1


def test_a_non_collaborator_has_no_role() -> None:
    path = f"repos/{REPO}/collaborators/mallory/permission"
    gh, _ = host({("GET", path): GitHubError(404, "Not Found")})
    assert gh.role("mallory") is None


def test_missing_worker_labels_are_created() -> None:
    gh, api = host({("GET", f"repos/{REPO}/labels"): [{"name": "worker:working"}, {"name": "bug"}]})
    gh.ensure_worker_labels()
    created = {body["name"] for method, path, body in api.calls if method == "POST"}
    assert created == set(WORKER_LABELS) - {"worker:working"}


def test_a_triage_label_is_created_on_the_repository() -> None:
    gh, api = host({})
    gh.create_label("invented")
    assert ("POST", f"repos/{REPO}/labels", {"name": "invented", "color": "ededed"}) in api.calls


def test_creating_a_label_another_manager_created_first_is_ignored() -> None:
    gh, api = host({("POST", f"repos/{REPO}/labels"): GitHubError(422, "already_exists")})
    gh.create_label("invented")
    assert ("POST", f"repos/{REPO}/labels", {"name": "invented", "color": "ededed"}) in api.calls


def test_creating_a_label_with_an_invalid_name_still_raises() -> None:
    gh, _ = host({("POST", f"repos/{REPO}/labels"): GitHubError(422, "invalid name")})
    with pytest.raises(GitHubError):
        gh.create_label("invented")


def test_setting_a_worker_label_removes_the_other_worker_labels_but_not_skip() -> None:
    labels = [{"name": "bug"}, {"name": "worker:queued"}, {"name": "worker:skip"}]
    gh, api = host({("GET", f"repos/{REPO}/issues/7/labels"): labels})
    gh.set_worker_label(7, "worker:working")
    assert ("DELETE", f"repos/{REPO}/issues/7/labels/worker%3Aqueued", None) in api.calls
    assert not any("worker%3Askip" in path for _, path, _ in api.calls)
    assert ("POST", f"repos/{REPO}/issues/7/labels", {"labels": ["worker:working"]}) in api.calls


def test_comments_carry_the_marker() -> None:
    gh, api = host({})
    gh.comment(7, "Which way?")
    (_, _, body) = api.calls[0]
    assert body["body"].startswith("Which way?") and "<!-- ghiw:" in body["body"]


def test_merge_passes_the_expected_head() -> None:
    gh, api = host({("PUT", f"repos/{REPO}/pulls/3/merge"): {"sha": "m1", "merged": True}})
    assert gh.merge(3, "squash", "abc") == "m1"
    assert api.calls[0][2] == {"merge_method": "squash", "sha": "abc"}


@pytest.mark.parametrize("status", [404, 422])
def test_a_branch_that_is_already_gone_is_fine(status: int) -> None:
    # with delete_branch_on_merge GitHub removes it first and answers 404 "Reference does not exist"
    path = f"repos/{REPO}/git/refs/heads/issue/7-x"
    gh, _ = host({("DELETE", path): GitHubError(status, "Reference does not exist")})
    gh.delete_branch("issue/7-x")


def test_checks_are_read_from_check_runs_with_failure_annotations() -> None:
    runs = {
        "check_runs": [
            {
                "id": 9,
                "name": "CI",
                "status": "completed",
                "conclusion": "failure",
                "output": {"summary": "2 tests failed", "annotations_count": 2},
            },
            {
                "id": 8,
                "name": "Lint",
                "status": "completed",
                "conclusion": "success",
                "output": {"summary": None, "annotations_count": 1},
            },
        ]
    }
    notes = [
        {"annotation_level": "failure", "message": "The job was not started because ..."},
        {"annotation_level": "notice", "message": "ubuntu-latest will migrate"},
    ]
    gh, api = host(
        {
            ("GET", f"repos/{REPO}/commits/abc/check-runs"): runs,
            ("GET", f"repos/{REPO}/check-runs/9/annotations"): notes,
        }
    )
    ci, lint = gh.checks("abc")
    assert (ci.name, ci.conclusion, ci.summary) == ("CI", "failure", "2 tests failed")
    assert ci.annotations == ("The job was not started because ...",)
    assert (ci.id, lint.id) == (9, 8)
    assert lint.annotations == ()  # annotations are only read for failed runs
    assert not any("check-runs/8" in path for _, path, _ in api.calls)


def test_unexpected_errors_propagate() -> None:
    path = f"repos/{REPO}/collaborators/x/permission"
    gh, _ = host({("GET", path): GitHubError(500, "boom")})
    with pytest.raises(GitHubError):
        gh.role("x")


def test_open_issues_leave_pull_requests_out() -> None:
    issue = {
        "number": 3,
        "title": "t",
        "body": None,
        "state": "open",
        "user": {"login": "Hawkynt", "type": "User"},
        "labels": [],
        "created_at": "2026-10-30T12:00:00Z",
        "updated_at": "2026-10-30T12:00:00Z",
    }
    gh, _ = host(
        {("GET", f"repos/{REPO}/issues"): [issue, {**issue, "number": 4, "pull_request": {}}]}
    )
    assert [found.number for found in gh.open_issues()] == [3]


ISSUE_JSON = {
    "number": 40,
    "title": "Export CSV",
    "body": "b",
    "state": "closed",
    "state_reason": "completed",
    "user": {"login": "Hawkynt", "type": "User"},
    "labels": [],
    "created_at": "2026-10-30T12:00:00Z",
    "updated_at": "2026-10-30T12:00:00Z",
}


def test_a_sub_issue_is_created_with_its_labels_and_attached_to_its_parent() -> None:
    created = {**ISSUE_JSON, "id": 9001, "state": "open", "state_reason": None}
    gh, api = host({("POST", f"repos/{REPO}/issues"): created})
    assert gh.create_sub_issue(33, "Export CSV", "b", ["agent:codex", "worker:queued"]) == 40
    assert api.calls[0] == (
        "POST",
        f"repos/{REPO}/issues",
        {"title": "Export CSV", "body": "b", "labels": ["agent:codex", "worker:queued"]},
    )
    assert api.calls[1] == ("POST", f"repos/{REPO}/issues/33/sub_issues", {"sub_issue_id": 9001})


def test_sub_issues_are_listed_with_why_they_were_closed() -> None:
    gh, _ = host({("GET", f"repos/{REPO}/issues/33/sub_issues"): [ISSUE_JSON]})
    (child,) = gh.sub_issues(33)
    assert (child.number, child.state, child.state_reason) == (40, "closed", "completed")


def test_the_split_label_is_one_of_the_worker_labels() -> None:
    assert "worker:split" in WORKER_LABELS


def test_runs_waiting_for_approval_are_found_and_approved() -> None:
    gh, api = host(
        {
            ("GET", f"repos/{REPO}/actions/runs"): {
                "workflow_runs": [
                    {
                        "id": 7,
                        "name": "CI",
                        "event": "pull_request",
                        "status": "completed",
                        "conclusion": "action_required",
                        "html_url": "https://x/runs/7",
                        "head_repository": {"full_name": "someone/fork"},
                    },
                    {
                        "id": 9,
                        "name": "CI",
                        "event": "pull_request",
                        "status": "completed",
                        "conclusion": "action_required",
                        "html_url": "https://x/runs/9",
                        "head_repository": {"full_name": REPO},
                    },
                    # approved a moment ago and running: no longer waiting, whatever the filter
                    {
                        "id": 8,
                        "name": "CI",
                        "event": "pull_request",
                        "status": "in_progress",
                        "conclusion": None,
                        "html_url": "https://x/runs/8",
                    },
                ]
            }
        }
    )
    fork, own = gh.waiting_for_approval("abc")
    assert (fork.id, fork.name, fork.url, fork.own) == (7, "CI", "https://x/runs/7", False)
    assert fork.event == "pull_request"
    assert (own.id, own.own) == (9, True)
    gh.approve_run(7)
    assert ("POST", f"repos/{REPO}/actions/runs/7/approve", None) in api.calls


MUTATIONS: list[Callable[[GitHubHost], object]] = [
    lambda h: h.ensure_worker_labels(),
    lambda h: h.set_worker_label(1, "worker:queued"),
    lambda h: h.set_worker_label(1, None),
    lambda h: h.add_labels(1, ["bug"]),
    lambda h: h.create_label("bug"),
    lambda h: h.comment(1, "text"),
    lambda h: h.create_pull_request("issue/1", "main", "+ title", "body"),
    lambda h: h.merge(1, "squash", "head"),
    lambda h: h.delete_branch("issue/1"),
    lambda h: h.approve_run(1),
    lambda h: h.create_sub_issue(1, "title", "body", []),
    lambda h: h.close_issue(1),
    lambda h: h.link_branch(1, "issue/1", "a" * 40),
]
MUTATION_IDS = [
    "labels",
    "set-label",
    "remove-label",
    "add-label",
    "create-label",
    "comment",
    "pull",
    "merge",
    "branch",
    "approve",
    "sub-issue",
    "close",
    "link",
]


@pytest.mark.parametrize("operation", MUTATIONS, ids=MUTATION_IDS)
def test_given_suspension_when_a_host_mutation_is_attempted_then_no_write_reaches_the_api(
    operation: Callable[[GitHubHost], object],
) -> None:
    from github_issue_worker.ports.repository import RepositorySuspended

    api = RecordingApi({("GET", f"repos/{REPO}/issues/1/labels"): [{"name": "worker:working"}]})

    def suspended() -> None:
        raise RepositorySuspended("lost push access")

    gh = GitHubHost(api, REPO, before_write=suspended)
    with pytest.raises(RepositorySuspended):
        operation(gh)
    assert all(method == "GET" for method, _, _ in api.calls)


def test_given_suspension_between_sub_issue_writes_when_attaching_then_no_second_write() -> None:
    from github_issue_worker.ports.repository import RepositorySuspended

    api = RecordingApi({("POST", f"repos/{REPO}/issues"): {"id": 123, "number": 2}})

    def require_access() -> None:
        if api.calls:
            raise RepositorySuspended("lost push access")

    gh = GitHubHost(api, REPO, before_write=require_access)
    with pytest.raises(RepositorySuspended):
        gh.create_sub_issue(1, "title", "body", [])
    assert len(api.calls) == 1


class GraphQLApi:
    """Answers ``POST graphql`` by the operation the query names; records every request."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.calls: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: Any = None,
    ) -> Response:
        assert (method, path) == ("POST", "graphql")
        self.calls.append(body)
        for operation, answer in self.answers.items():
            if operation in body["query"]:
                if isinstance(answer, Exception):
                    raise answer
                return Response(200, {}, answer)
        raise AssertionError(f"unexpected query: {body['query']}")


LINKED = {
    "data": {
        "repository": {
            "id": "R_repo",
            "issue": {
                "id": "I_issue",
                "linkedBranches": {
                    "nodes": [
                        {"ref": {"name": "issue/42-retry-on-timeout"}},
                        {"ref": None},
                    ]
                },
            },
        }
    }
}


def test_linked_branches_reads_the_issues_development_panel() -> None:
    api = GraphQLApi({"linkedBranches": LINKED})
    gh = GitHubHost(api, REPO)

    assert gh.linked_branches(42) == ["issue/42-retry-on-timeout"]
    (call,) = api.calls
    assert call["variables"] == {"owner": "Hawkynt", "name": "ShiftDiff", "number": 42}


def test_linking_sends_create_linked_branch_for_the_repository_issue_and_branch() -> None:
    created = {
        "data": {
            "createLinkedBranch": {
                "linkedBranch": {"id": "LB_1", "ref": {"name": "issue/42-retry-on-timeout"}}
            }
        }
    }
    api = GraphQLApi({"createLinkedBranch": created, "linkedBranches": LINKED})
    gh = GitHubHost(api, REPO)

    gh.link_branch(42, "issue/42-retry-on-timeout", "a" * 40)

    mutation = api.calls[-1]
    assert "createLinkedBranch(input:" in mutation["query"]
    assert mutation["variables"] == {
        "input": {
            "repositoryId": "R_repo",
            "issueId": "I_issue",
            "oid": "a" * 40,
            "name": "issue/42-retry-on-timeout",
        }
    }


def test_a_graphql_error_with_status_200_is_a_failed_link() -> None:
    rejected = {
        "data": {"createLinkedBranch": None},
        "errors": [{"type": "UNPROCESSABLE", "message": "Name already exists on this repository"}],
    }
    api = GraphQLApi({"createLinkedBranch": rejected, "linkedBranches": LINKED})
    gh = GitHubHost(api, REPO)

    with pytest.raises(GitHubError, match="Name already exists"):
        gh.link_branch(42, "issue/42-retry-on-timeout", "a" * 40)


def test_a_link_answer_without_a_linked_branch_is_a_failed_link() -> None:
    empty = {"data": {"createLinkedBranch": {"linkedBranch": None}}}
    api = GraphQLApi({"createLinkedBranch": empty, "linkedBranches": LINKED})
    gh = GitHubHost(api, REPO)

    with pytest.raises(GitHubError, match="no linked branch"):
        gh.link_branch(42, "issue/42-retry-on-timeout", "a" * 40)


def test_a_graphql_error_reading_the_links_is_raised_not_read_as_unlinked() -> None:
    api = GraphQLApi({"linkedBranches": {"data": None, "errors": [{"message": "Bad credentials"}]}})
    gh = GitHubHost(api, REPO)

    with pytest.raises(GitHubError, match="Bad credentials"):
        gh.linked_branches(42)


def test_a_pull_request_carries_what_decides_whether_it_is_worked() -> None:
    gh, _ = host(
        {
            ("GET", f"repos/{REPO}/pulls/7"): {
                "number": 7,
                "state": "open",
                "draft": True,
                "title": "Retry uploads",
                "body": "Fixes the gateway timeout.",
                "user": {"login": "contributor"},
                "maintainer_can_modify": True,
                "html_url": "https://github.com/Hawkynt/ShiftDiff/pull/7",
                "mergeable_state": "unstable",
                "head": {
                    "sha": "abc123",
                    "ref": "retry-uploads",
                    "repo": {"full_name": "contributor/ShiftDiff"},
                },
                "base": {"ref": "main"},
            }
        }
    )
    pr = gh.pull_request(7)
    assert (pr.head_ref, pr.head_repository, pr.base_ref) == (
        "retry-uploads",
        "contributor/ShiftDiff",
        "main",
    )
    assert pr.draft and pr.maintainer_can_modify and pr.author == "contributor"
    assert pr.body == "Fixes the gateway timeout." and not pr.same_repository(REPO)


def test_a_pull_request_whose_fork_is_gone_is_not_in_the_repository() -> None:
    gh, _ = host(
        {
            ("GET", f"repos/{REPO}/pulls/8"): {
                "number": 8,
                "head": {"sha": "abc", "ref": "x", "repo": None},
                "base": {"ref": "main"},
            }
        }
    )
    pr = gh.pull_request(8)
    assert pr.head_repository == "" and not pr.same_repository(REPO)


def test_the_review_state_names_the_decision_and_only_unresolved_threads() -> None:
    gh, api = host(
        {
            ("POST", "graphql"): {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewDecision": "CHANGES_REQUESTED",
                            "reviewThreads": {
                                "nodes": [
                                    {
                                        "id": "T1",
                                        "isResolved": False,
                                        "path": "src/upload.py",
                                        "line": 42,
                                        "comments": {
                                            "nodes": [
                                                {
                                                    "author": {"login": "reviewer"},
                                                    "body": "Retry only on 5xx.",
                                                }
                                            ]
                                        },
                                    },
                                    {"id": "T2", "isResolved": True, "path": "a", "line": 1},
                                ]
                            },
                        }
                    }
                }
            }
        }
    )
    review = gh.review_state(7)
    assert review.decision == "CHANGES_REQUESTED"
    assert [(t.id, t.path, t.line, t.author, t.body) for t in review.threads] == [
        ("T1", "src/upload.py", 42, "reviewer", "Retry only on 5xx.")
    ]
    variables = api.calls[0][2]["variables"]
    assert variables == {"owner": "Hawkynt", "name": "ShiftDiff", "number": 7}


def test_the_review_state_lists_every_review_and_the_latest_comment_of_each_open_thread() -> None:
    marker = "<!-- ghiw:comment -->"
    gh, _ = host(
        {
            ("POST", "graphql"): {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewDecision": "APPROVED",
                            "reviews": {
                                "nodes": [
                                    {
                                        "databaseId": 11,
                                        "author": {"login": "rev"},
                                        "state": "CHANGES_REQUESTED",
                                        "body": "Split it.",
                                    },
                                    {"databaseId": 12, "author": None, "body": "ok"},
                                ]
                            },
                            "reviewThreads": {
                                "nodes": [
                                    {
                                        "id": "T1",
                                        "isResolved": False,
                                        "path": "a.py",
                                        "line": 1,
                                        "comments": {
                                            "nodes": [{"author": {"login": "rev"}, "body": "?"}]
                                        },
                                        "latest": {
                                            "nodes": [
                                                {
                                                    "databaseId": 30,
                                                    "author": {"login": "Hawkynt"},
                                                    "body": f"Done. {marker}",
                                                }
                                            ]
                                        },
                                    },
                                    {
                                        "id": "T2",
                                        "isResolved": True,
                                        "path": "b.py",
                                        "line": 2,
                                        "latest": {"nodes": [{"databaseId": 40, "body": ""}]},
                                    },
                                ]
                            },
                        }
                    }
                }
            }
        }
    )
    review = gh.review_state(7)
    assert [(a.id, a.author, a.own) for a in review.activity] == [
        (11, "rev", False),
        (12, "ghost", False),
        (30, "Hawkynt", True),
    ]
    assert (review.activity[0].state, review.activity[0].body) == ("CHANGES_REQUESTED", "Split it.")
    assert review.newest == 30


def test_no_review_decision_reads_as_empty() -> None:
    gh, _ = host(
        {
            ("POST", "graphql"): {
                "data": {
                    "repository": {
                        "pullRequest": {"reviewDecision": None, "reviewThreads": {"nodes": []}}
                    }
                }
            }
        }
    )
    review = gh.review_state(7)
    assert review.decision == "" and review.threads == ()


def test_a_jobs_log_is_read_as_text() -> None:
    log = "Run pytest\n\x1b[31mE   assert 2 == 3\x1b[0m"
    gh, _ = host({("GET", f"repos/{REPO}/actions/jobs/901/logs"): log})
    assert gh.job_log(901) == "Run pytest\nE   assert 2 == 3"  # without its colours


def test_a_check_run_that_is_no_actions_job_has_no_log() -> None:
    gh, _ = host({("GET", f"repos/{REPO}/actions/jobs/901/logs"): GitHubError(404, "Not Found")})
    assert gh.job_log(901) == ""


# --- F16.8: answering and resolving review threads, asking for a review again --------------------


def test_a_thread_whose_latest_comment_is_a_managers_reply_reads_as_answered() -> None:
    marker = "<!-- ghiw:comment -->"

    def thread(tid: str, latest: str) -> dict[str, object]:
        return {
            "id": tid,
            "isResolved": False,
            "path": "a.py",
            "line": 1,
            "comments": {"nodes": [{"author": {"login": "rev"}, "body": "?"}]},
            "latest": {"nodes": [{"databaseId": 1, "author": {"login": "x"}, "body": latest}]},
        }

    data = {"reviewDecision": "", "reviewThreads": {"nodes": [thread("T1", f"Done. {marker}")]}}
    data["reviewThreads"]["nodes"].append(thread("T2", "Still wrong."))  # type: ignore[index]
    gh, _ = host({("POST", "graphql"): {"data": {"repository": {"pullRequest": data}}}})
    assert [(t.id, t.answered) for t in gh.review_state(7).threads] == [
        ("T1", True),
        ("T2", False),
    ]


def test_a_reply_to_a_thread_carries_the_marker_and_a_resolve_names_the_thread() -> None:
    gh, api = host({("POST", "graphql"): {"data": {}}})
    gh.reply_to_thread("T1", "Done: only 5xx retries.")
    gh.resolve_thread("T1")
    reply, resolve = (call[2] for call in api.calls)
    assert "addPullRequestReviewThreadReply" in reply["query"]
    assert reply["variables"]["thread"] == "T1"
    assert reply["variables"]["body"].startswith("Done: only 5xx retries.")
    assert "<!-- ghiw:" in reply["variables"]["body"]
    assert "resolveReviewThread" in resolve["query"]
    assert resolve["variables"] == {"thread": "T1"}


def test_a_review_is_requested_again_from_the_named_reviewers() -> None:
    gh, api = host({("POST", f"repos/{REPO}/pulls/7/requested_reviewers"): {}})
    gh.request_reviewers(7, ("ann", "bob"))
    assert api.calls == [
        ("POST", f"repos/{REPO}/pulls/7/requested_reviewers", {"reviewers": ["ann", "bob"]})
    ]


def test_a_review_request_github_refuses_leaves_the_pull_request_as_it_was() -> None:
    refused = GitHubError(422, "Review cannot be requested from pull request author.")
    gh, _ = host({("POST", f"repos/{REPO}/pulls/7/requested_reviewers"): refused})
    gh.request_reviewers(7, ("Hawkynt",))  # no error


def test_a_review_request_that_fails_otherwise_is_raised() -> None:
    gh, _ = host({("POST", f"repos/{REPO}/pulls/7/requested_reviewers"): GitHubError(502, "x")})
    with pytest.raises(GitHubError):
        gh.request_reviewers(7, ("ann",))


def test_open_pull_requests_come_with_the_issues_when_asked_for() -> None:
    items = [
        {
            "number": 3,
            "title": "Bug",
            "state": "open",
            "created_at": "2026-10-30T10:00:00Z",
            "updated_at": "2026-10-30T10:00:00Z",
            "labels": [],
            "user": {"login": "a"},
        },
        {
            "number": 4,
            "title": "PR",
            "state": "open",
            "created_at": "2026-10-30T10:00:00Z",
            "updated_at": "2026-10-30T10:00:00Z",
            "labels": [],
            "user": {"login": "a"},
            "pull_request": {},
        },
    ]
    gh, _ = host({("GET", f"repos/{REPO}/issues"): items})
    assert [(i.number, i.is_pull_request) for i in gh.open_issues(pull_requests=True)] == [
        (3, False),
        (4, True),
    ]
    assert [i.number for i in gh.open_issues()] == [3]


def test_given_dry_run_when_a_review_thread_is_answered_and_resolved_then_nothing_is_sent(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # F10.4 with F16.8: the thread mutations go through GraphQL, not the REST write path.
    gh, api = host({})
    gh.dry_run = True
    with caplog.at_level("INFO"):
        gh.reply_to_thread("T1", "Done.")
        gh.resolve_thread("T1")
    assert api.calls == []
    assert "graphql addPullRequestReviewThreadReply" in caplog.text
    assert "graphql resolveReviewThread" in caplog.text
    assert '"thread": "T1"' in caplog.text


def test_open_issues_are_counted_without_the_skipped_ones_in_one_request() -> None:
    # F3.10; the answer's shape as GitHub sends it
    counted = {"issues": {"totalCount": 1500}, "skipped": {"totalCount": 40}}
    gh, api = host({("POST", "graphql"): {"data": {"repository": counted}}})
    assert gh.open_issue_count() == 1460
    ((_, _, sent),) = api.calls
    assert sent["variables"]["skip"] == ["worker:skip"]


def test_counting_the_issues_of_a_repository_that_is_gone_fails() -> None:
    gh, _ = host({("POST", "graphql"): {"data": {"repository": None}}})
    with pytest.raises(GitHubError):
        gh.open_issue_count()


def test_open_pull_requests_are_listed_with_their_conflicts_and_files_page_by_page() -> None:
    def node(number: int, mergeable: str, **changes: object) -> dict[str, object]:
        return {
            "number": number,
            "title": f"Change {number}",
            "mergeable": mergeable,
            "isCrossRepository": False,
            "headRefName": f"b{number}",
            "headRefOid": f"h{number}",
            "baseRefName": "main",
            "baseRef": {"target": {"oid": "m1"}},
            "author": {"login": "Hawkynt"},
            "files": {"totalCount": 3, "nodes": [{"path": "a.py"}, {"path": "b.py"}]},
            **changes,
        }

    pages = [
        ([node(7, "CONFLICTING"), node(8, "MERGEABLE")], True),
        (
            [node(9, "UNKNOWN", author=None, baseRef=None, files=None, isCrossRepository=True)],
            False,
        ),
    ]
    asked: list[object] = []

    class Pages:
        def request(self, method: str, path: str, **sent: Any) -> Response:
            asked.append(sent["body"]["variables"]["after"])
            nodes, more = pages[len(asked) - 1]
            info = {"hasNextPage": more, "endCursor": "c1"}
            pulls = {"pageInfo": info, "nodes": nodes}
            return Response(200, {}, {"data": {"repository": {"pullRequests": pulls}}})

    first, second, third = GitHubHost(Pages(), REPO).open_pulls()  # type: ignore[arg-type]
    assert asked == [None, "c1"]
    assert (first.conflict, second.conflict, third.conflict) == (True, False, None)
    assert (first.head_ref, first.head_sha, first.base_ref, first.base_sha) == (
        "b7",
        "h7",
        "main",
        "m1",
    )
    assert first.files == ("a.py", "b.py") and first.file_count == 3 and first.same_repository
    assert third.base_sha == "" and third.author == "" and not third.same_repository


# --- F7.9 to F7.12: the merge train ------------------------------------------------------------


def test_a_repository_has_a_merge_train_when_the_default_branch_has_its_workflow() -> None:
    path = f"repos/{REPO}/contents/.github/workflows/train.yml"
    assert host({("GET", path): {"name": "train.yml"}})[0].has_merge_train()
    assert not host({("GET", path): GitHubError(404, "Not Found")})[0].has_merge_train()
    with pytest.raises(GitHubError):
        host({("GET", path): GitHubError(502, "Bad Gateway")})[0].has_merge_train()


def test_the_running_batch_is_read_from_the_commits_of_the_train_branch() -> None:
    compare = f"repos/{REPO}/compare/main...merge-train"
    info = {("GET", f"repos/{REPO}"): {"default_branch": "main"}}
    cars = [
        {"commit": {"message": f"+ x (#{n})\n\nMerge-Train-Pull: {n}\nMerge-Train-Head: a\n"}}
        for n in (7, 9)
    ]
    assert host({**info, ("GET", compare): {"commits": cars}})[0].train_batch() == {7, 9}
    gone = host({**info, ("GET", compare): GitHubError(404, "Not Found")})[0]
    assert gone.train_batch() == frozenset()


def test_the_newest_train_status_decides() -> None:
    path = f"repos/{REPO}/commits/abc/statuses"
    listed = [
        {"context": "other", "state": "success"},
        {"context": "train/full", "state": "failure", "description": "red", "target_url": "u"},
        {"context": "train/full", "state": "pending"},
    ]
    status = host({("GET", path): listed})[0].train_status("abc")
    assert status is not None
    assert (status.state, status.description, status.url) == ("failure", "red", "u")
    assert host({("GET", path): []})[0].train_status("abc") is None


def test_the_failed_jobs_of_a_train_run_are_found_by_its_link() -> None:
    jobs = [
        {"id": 1, "name": "ubuntu", "status": "completed", "conclusion": "success"},
        {"id": 2, "name": "windows", "status": "completed", "conclusion": "failure"},
        {"id": 3, "name": "late", "status": "in_progress", "conclusion": None},
    ]
    gh, _ = host({("GET", f"repos/{REPO}/actions/runs/77/jobs"): {"jobs": jobs}})
    found = gh.failed_jobs(f"https://github.com/{REPO}/actions/runs/77")
    assert [(job.name, job.id) for job in found] == [("windows", 2)]
    assert gh.failed_jobs("https://example.org/elsewhere") == []


def test_a_listed_pull_request_shows_that_it_was_merged() -> None:
    pull = {
        "number": 5,
        "head": {"sha": "a", "ref": "x"},
        "state": "closed",
        "merged_at": "2026-10-30T10:00:00Z",
        "labels": [{"name": "needs-rebase"}],
    }
    gh, _ = host({("GET", f"repos/{REPO}/pulls"): [pull]})
    (found,) = gh.pull_requests_for("x")
    assert found.merged and found.labels == {"needs-rebase"}


def test_a_stacked_pull_request_is_moved_and_its_distance_read() -> None:
    gh, api = host({("GET", f"repos/{REPO}/compare/main...abc"): {"behind_by": 2}})
    assert gh.behind("main", "abc")
    gh.retarget(5, "main")
    assert api.calls[-1] == ("PATCH", f"repos/{REPO}/pulls/5", {"base": "main"})


def test_the_description_of_a_pull_request_is_replaced() -> None:
    github, api = host({("PATCH", "repos/Hawkynt/ShiftDiff/pulls/7"): {}})
    github.set_body(7, "+ a\n\nCloses #1")
    assert api.calls[-1][-1] == {"body": "+ a\n\nCloses #1"}
