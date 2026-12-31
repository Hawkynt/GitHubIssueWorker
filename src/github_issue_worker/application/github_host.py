"""`RepositoryHost` over the GitHub REST API."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from github_issue_worker.application.dry_run import would
from github_issue_worker.application.poller import parse_comment, parse_issue
from github_issue_worker.domain.conflict import OpenPull
from github_issue_worker.domain.issue import Comment, Issue
from github_issue_worker.domain.merge_train import (
    TRAIN_BRANCH,
    TRAIN_STATUS,
    TRAIN_WORKFLOW,
    pulls_in_batch,
)
from github_issue_worker.domain.pull_request import FAILED_CONCLUSIONS, ReviewActivity
from github_issue_worker.domain.work import SKIP_LABEL
from github_issue_worker.ports.github import GitHubApi, GitHubError, Response, next_link
from github_issue_worker.ports.repository import (
    CREATED_LABEL_COLOR,
    WORKER_LABELS,
    Check,
    PullRequest,
    RepositoryInfo,
    ReviewState,
    ReviewThread,
    TrainStatus,
    WaitingRun,
)
from github_issue_worker.product import MARKER_PREFIX

MARKER = f"{MARKER_PREFIX}comment -->"

# The two GraphQL operations of F5.3, converted from GitHub CLI's `gh issue develop`
# (api/queries_branch_issue_reference.go, MIT, see THIRD-PARTY-NOTICE.GitHubCLI.txt).
_LINKED_BRANCHES = """
query linkedBranches($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    id
    issue(number: $number) {
      id
      linkedBranches(first: 100) { nodes { ref { name } } }
    }
  }
}
"""
_CREATE_LINKED_BRANCH = """
mutation createLinkedBranch($input: CreateLinkedBranchInput!) {
  createLinkedBranch(input: $input) { linkedBranch { id ref { name } } }
}
"""


def _synthetic(sent: Any) -> dict[str, Any]:
    """What a dry run answers a write with: the request's own fields and zero for every id."""
    sent = sent if isinstance(sent, dict) else {}
    return {
        "id": 0,
        "number": 0,
        "sha": "",
        "html_url": "",
        "state": "open",
        "title": sent.get("title", ""),
        "body": sent.get("body", ""),
        "head": {"sha": "", "ref": sent.get("head", "")},
        "base": {"ref": sent.get("base", "")},
    }


def _pull(data: dict[str, Any]) -> PullRequest:
    return PullRequest(
        number=int(data["number"]),
        head_sha=data["head"]["sha"],
        url=data.get("html_url", ""),
        mergeable_state=str(data.get("mergeable_state") or "unknown"),
        # A listing has no ``merged``, only the time of the merge.
        merged=bool(data.get("merged") or data.get("merged_at")),
        title=str(data.get("title") or ""),
        state=str(data.get("state") or "open"),
        head_ref=str(data["head"].get("ref") or ""),
        head_repository=str((data["head"].get("repo") or {}).get("full_name") or ""),
        base_ref=str((data.get("base") or {}).get("ref") or ""),
        draft=bool(data.get("draft")),
        maintainer_can_modify=bool(data.get("maintainer_can_modify")),
        author=str((data.get("user") or {}).get("login") or ""),
        body=str(data.get("body") or ""),
        labels=frozenset(str(label["name"]) for label in data.get("labels") or []),
        merge_sha=str(data.get("merge_commit_sha") or "") if data.get("merged") else "",
    )


def _activity(node: dict[str, Any]) -> ReviewActivity:
    return ReviewActivity(
        id=int(node.get("databaseId") or 0),
        author=str((node.get("author") or {}).get("login") or "ghost"),
        own=MARKER_PREFIX in str(node.get("body") or ""),
        state=str(node.get("state") or ""),
        body=str(node.get("body") or ""),
    )


OPEN_ISSUE_COUNT = """
query($owner: String!, $name: String!, $skip: [String!]) {
  repository(owner: $owner, name: $name) {
    issues(states: OPEN) { totalCount }
    skipped: issues(states: OPEN, labels: $skip) { totalCount }
  }
}
"""


OPEN_PULLS = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(
      states: OPEN, first: 50, after: $after, orderBy: {field: CREATED_AT, direction: ASC}
    ) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title mergeable isCrossRepository headRefName headRefOid baseRefName
        baseRef { target { oid } }
        author { login }
        files(first: 40) { totalCount nodes { path } }
      }
    }
  }
}
"""
_CONFLICTS = {"CONFLICTING": True, "MERGEABLE": False}


def _open_pull(node: dict[str, Any]) -> OpenPull:
    files = node.get("files") or {}
    return OpenPull(
        number=int(node["number"]),
        head_ref=str(node["headRefName"]),
        head_sha=str(node["headRefOid"]),
        base_ref=str(node["baseRefName"]),
        base_sha=str(((node.get("baseRef") or {}).get("target") or {}).get("oid") or ""),
        conflict=_CONFLICTS.get(str(node.get("mergeable"))),
        same_repository=not node.get("isCrossRepository"),
        title=str(node.get("title") or ""),
        author=str((node.get("author") or {}).get("login") or ""),
        files=tuple(str(file["path"]) for file in files.get("nodes") or []),
        file_count=int(files.get("totalCount") or 0),
    )


REPLY_TO_THREAD = """
mutation($thread: ID!, $body: String!) {
  addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $thread, body: $body}) {
    comment { id }
  }
}
"""

RESOLVE_THREAD = """
mutation($thread: ID!) {
  resolveReviewThread(input: {threadId: $thread}) { thread { id } }
}
"""

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
"""Terminal colour and cursor sequences, as a job's log carries them."""


REVIEW_STATE = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewDecision
      reviews(last: 100) { nodes { databaseId author { login } state body } }
      reviewThreads(first: 100) {
        nodes {
          id isResolved path line
          comments(first: 1) { nodes { author { login } body } }
          latest: comments(last: 1) { nodes { databaseId author { login } body } }
        }
      }
    }
  }
}
"""


class GitHubHost:
    def __init__(
        self,
        api: GitHubApi,
        repository: str,
        before_write: Callable[[], None] = lambda: None,
        *,
        dry_run: bool = False,
    ) -> None:
        self.api = api
        self.repository = repository
        self.before_write = before_write
        self.dry_run = dry_run
        self._roles: dict[str, str | None] = {}

    def _graphql(
        self, query: str, variables: dict[str, Any], *, mutation: bool = False
    ) -> dict[str, Any]:
        """The ``data`` of a GraphQL answer. GraphQL reports errors with status 200, in
        ``errors``; those are raised like any failed request. A dry run sends no mutation and
        answers it with no data (F10.4)."""
        if mutation:
            self.before_write()
            if self.dry_run:
                would(f"graphql {_mutation_name(query)} {json.dumps(variables, sort_keys=True)}")
                return {}
        body = self.api.request(
            "POST", "graphql", body={"query": query, "variables": variables}
        ).body
        if not isinstance(body, dict):
            raise GitHubError(200, "GraphQL answered without a JSON object")
        if body.get("errors"):
            messages = "; ".join(str(error.get("message", error)) for error in body["errors"])
            raise GitHubError(200, f"GraphQL: {messages}")
        return dict(body.get("data") or {})

    def _issue_links(self, number: int) -> tuple[str, str, list[str]]:
        """The repository's and the issue's node ids, and the names of the linked branches."""
        owner, name = self.repository.split("/", 1)
        data = self._graphql(_LINKED_BRANCHES, {"owner": owner, "name": name, "number": number})
        repository = data.get("repository") or {}
        issue = repository.get("issue") or {}
        if not repository.get("id") or not issue.get("id"):
            raise GitHubError(404, f"{self.repository}#{number} not found")
        nodes = (issue.get("linkedBranches") or {}).get("nodes") or []
        names = [str(node["ref"]["name"]) for node in nodes if node and node.get("ref")]
        return str(repository["id"]), str(issue["id"]), names

    def linked_branches(self, issue: int) -> list[str]:
        return self._issue_links(issue)[2]

    def link_branch(self, issue: int, branch: str, oid: str) -> None:
        self.before_write()  # a suspended repository is not even asked for the ids
        if self.dry_run:
            would(f"link {branch} to {self.repository}#{issue} at {oid}")
            return
        repository_id, issue_id, _ = self._issue_links(issue)
        data = self._graphql(
            _CREATE_LINKED_BRANCH,
            {
                "input": {
                    "repositoryId": repository_id,
                    "issueId": issue_id,
                    "oid": oid,
                    "name": branch,
                }
            },
            mutation=True,
        )
        if not (data.get("createLinkedBranch") or {}).get("linkedBranch"):
            raise GitHubError(200, f"GraphQL: no linked branch was created for {branch}")

    def _path(self, tail: str) -> str:
        return f"repos/{self.repository}/{tail}" if tail else f"repos/{self.repository}"

    def _write(self, method: str, path: str, *, body: Any = None) -> Response:
        """Check suspension before each mutation, including multi-request operations. A dry run
        sends nothing and answers like GitHub would, with what the request carried (F10.4)."""
        self.before_write()
        if self.dry_run:
            would(f"{method} {path}" + (f" {json.dumps(body, sort_keys=True)}" if body else ""))
            return Response(200, {}, _synthetic(body))
        return self.api.request(method, path, body=body)

    def info(self) -> RepositoryInfo:
        data = self.api.request("GET", self._path("")).body
        methods = tuple(
            method
            for method, key in (
                ("squash", "allow_squash_merge"),
                ("merge", "allow_merge_commit"),
                ("rebase", "allow_rebase_merge"),
            )
            if data.get(key, True)
        )
        return RepositoryInfo(
            default_branch=data["default_branch"],
            can_push=bool((data.get("permissions") or {}).get("push")),
            merge_methods=methods,
        )

    def role(self, login: str) -> str | None:
        if login not in self._roles:
            try:
                data = self.api.request(
                    "GET", self._path(f"collaborators/{quote(login)}/permission")
                ).body
                self._roles[login] = data.get("role_name") or data.get("permission")
            except GitHubError as error:
                if error.status not in (403, 404):
                    raise
                self._roles[login] = None
        return self._roles[login]

    def issue(self, number: int) -> Issue:
        return parse_issue(self.api.request("GET", self._path(f"issues/{number}")).body)

    def open_issues(self, *, pull_requests: bool = False) -> list[Issue]:
        """Every open issue; pull requests only when asked for, from the same listing."""
        found: list[Issue] = []
        response = self.api.request(
            "GET", self._path("issues"), params={"state": "open", "per_page": "100"}
        )
        while True:
            found += [
                parse_issue(item)
                for item in response.body or []
                if pull_requests or "pull_request" not in item
            ]
            page = next_link(response.headers)
            if page is None:
                return found
            response = self.api.request("GET", page)

    def open_issue_count(self) -> int:
        owner, name = self.repository.split("/", 1)
        data = self._graphql(OPEN_ISSUE_COUNT, {"owner": owner, "name": name, "skip": [SKIP_LABEL]})
        repository = data.get("repository")
        if not repository:
            raise GitHubError(404, f"{self.repository} not found")
        return int(repository["issues"]["totalCount"]) - int(repository["skipped"]["totalCount"])

    def comments(self, number: int) -> list[Comment]:
        found: list[Comment] = []
        response = self.api.request(
            "GET", self._path(f"issues/{number}/comments"), params={"per_page": "100"}
        )
        while True:
            found += [parse_comment(item) for item in response.body or []]
            page = next_link(response.headers)
            if page is None:
                return found
            response = self.api.request("GET", page)

    def label_names(self) -> set[str]:
        names: set[str] = set()
        response = self.api.request("GET", self._path("labels"), params={"per_page": "100"})
        while True:
            names |= {label["name"] for label in response.body or []}
            page = next_link(response.headers)
            if page is None:
                return names
            response = self.api.request("GET", page)

    def ensure_worker_labels(self) -> None:
        existing = self.label_names()
        for name, (color, description) in WORKER_LABELS.items():
            if name not in existing:
                body = {"name": name, "color": color, "description": description}
                self._write("POST", self._path("labels"), body=body)

    def set_worker_label(self, issue: int, label: str | None) -> None:
        current = self.api.request("GET", self._path(f"issues/{issue}/labels")).body or []
        for existing in current:
            name = existing["name"]
            if name.startswith("worker:") and name != label and name != "worker:skip":
                self._write("DELETE", self._path(f"issues/{issue}/labels/{quote(name)}"))
        if label and label not in {existing["name"] for existing in current}:
            self._write("POST", self._path(f"issues/{issue}/labels"), body={"labels": [label]})

    def add_labels(self, issue: int, labels: list[str]) -> None:
        if labels:
            self._write("POST", self._path(f"issues/{issue}/labels"), body={"labels": labels})

    def create_label(self, name: str) -> None:
        try:
            self._write(
                "POST",
                self._path("labels"),
                body={"name": name, "color": CREATED_LABEL_COLOR},
            )
        except GitHubError as error:
            # Another manager may have created it since the label list was read (F4.2).
            if error.status == 422 and "already_exists" in str(error):
                return
            raise

    def comment(self, issue: int, body: str) -> None:
        text = body if MARKER_PREFIX in body else f"{body}\n\n{MARKER}"
        self._write("POST", self._path(f"issues/{issue}/comments"), body={"body": text})

    def find_pull_request(self, branch: str) -> PullRequest | None:
        owner = self.repository.split("/", 1)[0]
        pulls = self.api.request(
            "GET", self._path("pulls"), params={"head": f"{owner}:{branch}", "state": "open"}
        ).body
        return self.pull_request(int(pulls[0]["number"])) if pulls else None

    def create_pull_request(self, branch: str, base: str, title: str, body: str) -> PullRequest:
        data = self._write(
            "POST",
            self._path("pulls"),
            body={"title": title, "head": branch, "base": base, "body": body},
        ).body
        return _pull(data)

    def pull_request(self, number: int) -> PullRequest:
        return _pull(self.api.request("GET", self._path(f"pulls/{number}")).body)

    def open_pulls(self) -> list[OpenPull]:
        owner, name = self.repository.split("/", 1)
        found: list[OpenPull] = []
        after: str | None = None
        while True:
            data = self._graphql(OPEN_PULLS, {"owner": owner, "name": name, "after": after})
            pulls = (data.get("repository") or {}).get("pullRequests")
            if pulls is None:
                raise GitHubError(404, f"{self.repository} not found")
            found += [_open_pull(node) for node in pulls.get("nodes") or []]
            page = pulls.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                return found
            after = page.get("endCursor")

    def review_state(self, number: int) -> ReviewState:
        """The review decision and the unresolved review threads (F16.2)."""
        owner, name = self.repository.split("/", 1)
        data = self._graphql(REVIEW_STATE, {"owner": owner, "name": name, "number": number})
        pull = ((data.get("repository") or {}).get("pullRequest")) or {}
        threads = []
        activity = [_activity(node) for node in (pull.get("reviews") or {}).get("nodes") or []]
        for node in (pull.get("reviewThreads") or {}).get("nodes") or []:
            if node.get("isResolved"):
                continue
            latest = [_activity(c) for c in (node.get("latest") or {}).get("nodes") or []]
            activity += latest
            first: dict[str, Any] = next(iter((node.get("comments") or {}).get("nodes") or []), {})
            threads.append(
                ReviewThread(
                    id=str(node["id"]),
                    path=str(node.get("path") or ""),
                    line=node.get("line"),
                    author=str((first.get("author") or {}).get("login") or ""),
                    body=str(first.get("body") or ""),
                    answered=bool(latest) and latest[-1].own,
                )
            )
        return ReviewState(
            str(pull.get("reviewDecision") or ""),
            tuple(threads),
            tuple(item for item in activity if item.id),
        )

    def checks(self, sha: str) -> list[Check]:
        data = self.api.request(
            "GET", self._path(f"commits/{sha}/check-runs"), params={"per_page": "100"}
        ).body
        checks = []
        for run in (data or {}).get("check_runs", []):
            output = run.get("output") or {}
            annotations: tuple[str, ...] = ()
            failed = run.get("conclusion") not in (None, "success", "neutral", "skipped")
            if failed and output.get("annotations_count") and "id" in run:
                notes = self.api.request("GET", self._path(f"check-runs/{run['id']}/annotations"))
                annotations = tuple(
                    str(note.get("message", ""))
                    for note in notes.body or []
                    if note.get("annotation_level") == "failure"
                )
            checks.append(
                Check(
                    name=run["name"],
                    status=run["status"],
                    conclusion=run.get("conclusion"),
                    summary=(output.get("summary") or "")[:2000],
                    annotations=annotations,
                    id=int(run.get("id") or 0),
                )
            )
        return checks

    def reply_to_thread(self, thread: str, body: str) -> None:
        text = body if MARKER_PREFIX in body else f"{body}\n\n{MARKER}"
        self._graphql(REPLY_TO_THREAD, {"thread": thread, "body": text}, mutation=True)

    def resolve_thread(self, thread: str) -> None:
        self._graphql(RESOLVE_THREAD, {"thread": thread}, mutation=True)

    def request_reviewers(self, number: int, reviewers: tuple[str, ...]) -> None:
        """A courtesy: GitHub refuses (422) a review request to the account the manager runs as,
        and that refusal leaves the pull request as it was."""
        try:
            self._write(
                "POST",
                self._path(f"pulls/{number}/requested_reviewers"),
                body={"reviewers": list(reviewers)},
            )
        except GitHubError as error:
            if error.status != 422:
                raise

    def job_log(self, job: int) -> str:
        try:
            body = self.api.request("GET", self._path(f"actions/jobs/{job}/logs")).body
        except GitHubError as error:
            if error.status in (404, 410):
                return ""
            raise
        return _ANSI.sub("", body) if isinstance(body, str) else ""

    def merge(self, number: int, method: str, sha: str, title: str = "", message: str = "") -> str:
        body = {"merge_method": method, "sha": sha}
        if title:
            body["commit_title"] = title
        if message:
            body["commit_message"] = message
        data = self._write("PUT", self._path(f"pulls/{number}/merge"), body=body).body
        return str(data.get("sha", ""))

    def delete_branch(self, branch: str) -> None:
        try:
            self._write("DELETE", self._path(f"git/refs/heads/{branch}"))
        except GitHubError as error:
            if error.status not in (404, 422):  # already gone, e.g. deleted on merge
                raise

    def waiting_for_approval(self, sha: str) -> list[WaitingRun]:
        data = self.api.request(
            "GET",
            self._path("actions/runs"),
            params={"head_sha": sha, "status": "action_required", "per_page": "100"},
        ).body
        # The filter alone is not trusted: a run approved a moment ago may still be listed.
        return [
            WaitingRun(
                int(run["id"]),
                str(run.get("name") or "workflow"),
                run.get("html_url", ""),
                str(run.get("event") or ""),
                (run.get("head_repository") or {}).get("full_name") == self.repository,
            )
            for run in (data or {}).get("workflow_runs", [])
            if run.get("status") == "completed" and run.get("conclusion") == "action_required"
        ]

    def approve_run(self, run: int) -> None:
        self._write("POST", self._path(f"actions/runs/{run}/approve"))

    def branches(self, prefix: str) -> list[str]:
        refs = self.api.request("GET", self._path(f"git/matching-refs/heads/{prefix}")).body
        return [str(ref["ref"]).removeprefix("refs/heads/") for ref in refs or []]

    def pull_requests_for(self, branch: str) -> list[PullRequest]:
        owner = self.repository.split("/", 1)[0]
        pulls = self.api.request(
            "GET",
            self._path("pulls"),
            params={"head": f"{owner}:{branch}", "state": "all", "per_page": "100"},
        ).body
        return [_pull(data) for data in pulls or []]

    def has_merge_train(self) -> bool:
        try:
            self.api.request("GET", self._path(f"contents/{TRAIN_WORKFLOW}"))
        except GitHubError as error:
            if error.status != 404:
                raise
            return False
        return True

    def labelled(self, label: str) -> list[Issue]:
        found: list[Issue] = []
        response = self.api.request(
            "GET",
            self._path("issues"),
            params={"state": "all", "labels": label, "per_page": "100"},
        )
        while True:
            found += [parse_issue(item) for item in response.body or []]
            page = next_link(response.headers)
            if page is None:
                return found
            response = self.api.request("GET", page)

    def train_batch(self) -> frozenset[int]:
        base = quote(self.info().default_branch, safe="")
        try:
            data = self.api.request("GET", self._path(f"compare/{base}...{TRAIN_BRANCH}")).body
        except GitHubError as error:
            if error.status != 404:
                raise
            return frozenset()  # no batch is running
        commits = (data or {}).get("commits") or []
        return pulls_in_batch(str(entry["commit"]["message"]) for entry in commits)

    def train_status(self, sha: str) -> TrainStatus | None:
        # Newest first, by GitHub's documented order.
        listed = self.api.request(
            "GET", self._path(f"commits/{sha}/statuses"), params={"per_page": "100"}
        ).body
        for status in listed or []:
            if status.get("context") == TRAIN_STATUS:
                return TrainStatus(
                    str(status.get("state") or ""),
                    str(status.get("description") or ""),
                    str(status.get("target_url") or ""),
                )
        return None

    def failed_jobs(self, run_url: str) -> list[Check]:
        run = re.search(r"/actions/runs/(\d+)", run_url)
        if run is None:
            return []
        jobs: list[dict[str, Any]] = []
        try:
            response = self.api.request(
                "GET", self._path(f"actions/runs/{run[1]}/jobs"), params={"per_page": "100"}
            )
            while True:
                jobs += (response.body or {}).get("jobs") or []
                page = next_link(response.headers)
                if page is None:
                    break
                response = self.api.request("GET", page)
        except GitHubError as error:
            if error.status not in (404, 410):  # the run was deleted
                raise
        return [
            Check(str(job["name"]), str(job["status"]), job["conclusion"], id=int(job["id"]))
            for job in jobs
            if job.get("conclusion") in FAILED_CONCLUSIONS
        ]

    def behind(self, base: str, sha: str) -> bool:
        data = self.api.request("GET", self._path(f"compare/{quote(base, safe='')}...{sha}")).body
        return int((data or {}).get("behind_by") or 0) > 0

    def retarget(self, number: int, base: str) -> None:
        self._write("PATCH", self._path(f"pulls/{number}"), body={"base": base})

    def set_body(self, number: int, body: str) -> None:
        self._write("PATCH", self._path(f"pulls/{number}"), body={"body": body})

    def create_sub_issue(self, parent: int, title: str, body: str, labels: list[str]) -> int:
        data = self._write(
            "POST", self._path("issues"), body={"title": title, "body": body, "labels": labels}
        ).body
        self._write(
            "POST", self._path(f"issues/{parent}/sub_issues"), body={"sub_issue_id": data["id"]}
        )
        return int(data["number"])

    def sub_issues(self, parent: int) -> list[Issue]:
        found: list[Issue] = []
        response = self.api.request(
            "GET", self._path(f"issues/{parent}/sub_issues"), params={"per_page": "100"}
        )
        while True:
            found += [parse_issue(item) for item in response.body or []]
            page = next_link(response.headers)
            if page is None:
                return found
            response = self.api.request("GET", page)

    def close_issue(self, issue: int) -> None:
        self._write(
            "PATCH",
            self._path(f"issues/{issue}"),
            body={"state": "closed", "state_reason": "completed"},
        )


def _mutation_name(query: str) -> str:
    """The mutation a GraphQL document performs, for the dry-run log."""
    found = re.search(r"\{\s*(\w+)", query)
    return found.group(1) if found else "mutation"
