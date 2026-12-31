"""Claims stored as hidden git refs, changed only by compare-and-swap pushes (F11.1).

Each claim lives at ``refs/ghiw/claims/<issue>`` on the remote and points at a commit whose tree
holds ``claim.json``. Every change is a new commit whose parent is the version it replaces, so the
ref's history is the claim's history. Writes are ``git push --force-with-lease=<ref>:<expected>``:
the remote applies them only if the ref still holds the expected value. Measured against
github.com, of six concurrent creates exactly one succeeded. The REST ref-update endpoint does not
enforce this and is never used for claims.
"""

from __future__ import annotations

import json

from github_issue_worker.adapters.git_refs import HiddenRefs
from github_issue_worker.domain.claim import Claim
from github_issue_worker.ports.claims import ClaimConflict, ClaimStoreError, StoredClaim

_CLAIMS = "refs/ghiw/claims"
_SEEN = "refs/ghiw-seen/claims"
_FILE = "claim.json"
_REJECTED = ("[rejected]", "stale info", "already exists", "fetch first")


class GitClaimStore(HiddenRefs):
    """A `ClaimStore` over a local clone of the watched repository and its remote."""

    def issues(self) -> list[int]:
        listed = self._run("ls-remote", self._remote, f"{_CLAIMS}/*").stdout
        numbers = []
        for line in listed.splitlines():
            tail = line.rsplit("/", 1)[-1].strip()
            if tail.isdigit():
                numbers.append(int(tail))
        return sorted(numbers)

    def _fetch(self, issue: int) -> str | None:
        """Fetch the claim ref of ``issue`` to its local mirror; None when there is none."""
        seen = f"{_SEEN}/{issue}"
        for attempt in range(1, self._attempts + 1):
            fetched = self._run(
                "fetch",
                "--quiet",
                "--no-tags",
                self._remote,
                f"+{_CLAIMS}/{issue}:{seen}",
                check=False,
            )
            if fetched.returncode == 0:
                return seen
            if "couldn't find remote ref" in fetched.stderr:
                self._run("update-ref", "-d", seen, check=False)
                return None
            # "Empty reply from server", a dropped connection, or another thread of this manager
            # updating the same mirror ref ("incorrect old value provided"): worth another try.
            if attempt < self._attempts:
                self._sleep(float(attempt))
        raise ClaimStoreError(f"reading the claim of issue {issue}: {fetched.stderr.strip()}")

    def read(self, issue: int) -> StoredClaim | None:
        seen = self._fetch(issue)
        if seen is None:
            return None
        version = self._run("rev-parse", seen).stdout.strip()
        content = self._run("cat-file", "blob", f"{version}:{_FILE}").stdout
        return StoredClaim(version, Claim.from_json(json.loads(content)))

    def history(self, issue: int, limit: int) -> list[Claim]:
        seen = self._fetch(issue)
        if seen is None:
            return []
        commits = self._run("log", "--first-parent", "--format=%H", f"-n{limit}", seen).stdout
        wanted = "".join(f"{commit}:{_FILE}\n" for commit in commits.split())
        listed = self._run("cat-file", "--batch", stdin=wanted).stdout
        versions = [Claim.from_json(data) for data in self._documents(listed)]
        return versions[::-1]

    def create(self, claim: Claim) -> str:
        commit = self._commit(claim, parent=None)
        self._push(claim.issue, f"{commit}:{_CLAIMS}/{claim.issue}", expected="")
        return commit

    def replace(self, expected: str, claim: Claim) -> str:
        commit = self._commit(claim, parent=expected)
        self._push(claim.issue, f"{commit}:{_CLAIMS}/{claim.issue}", expected=expected)
        return commit

    def delete(self, issue: int, expected: str) -> None:
        self._push(issue, f":{_CLAIMS}/{issue}", expected=expected)
        self._run("update-ref", "-d", f"{_SEEN}/{issue}", check=False)

    def _commit(self, claim: Claim, parent: str | None) -> str:
        return self._commit_file(
            _FILE,
            claim.to_json(),
            message=f"claim #{claim.issue} gen {claim.generation} {claim.state} by {claim.holder}",
            author=str(claim.holder),
            manager=claim.holder.manager,
            parent=parent,
        )

    def _push(self, issue: int, refspec: str, expected: str) -> None:
        ref = f"{_CLAIMS}/{issue}"
        pushed = self._run(
            "push",
            "--quiet",
            "--porcelain",
            f"--force-with-lease={ref}:{expected}",
            self._push_url,
            refspec,
            check=False,
        )
        if pushed.returncode == 0:
            return
        output = pushed.stdout + pushed.stderr
        if any(marker in output for marker in _REJECTED):
            raise ClaimConflict(f"the claim of issue {issue} changed: {output.strip()}")
        raise ClaimStoreError(f"writing the claim of issue {issue}: {output.strip()}")
