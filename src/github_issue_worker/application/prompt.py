"""The prompt every agent run gets (F6.2, F6.3): the issue, the working contract, the rules."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from github_issue_worker.domain.area import Area
from github_issue_worker.domain.bundle import own_labels
from github_issue_worker.domain.conflict import OpenPull
from github_issue_worker.domain.issue import Comment, Issue
from github_issue_worker.domain.work import RunKind


@dataclass(frozen=True, slots=True)
class Companion:
    """An issue that is worked, or may be worked, together with the one of the run (F4.8)."""

    issue: Issue
    understanding: str | None = None


_KIND = {
    RunKind.FIRST: "This is the first run on this issue.",
    RunKind.REWORK: (
        "This is a rework run: the comments below are new input on work done earlier. Continue on "
        "the existing branch and address them."
    ),
    RunKind.REOPEN: (
        "The issue was reopened after it had been closed as done: the earlier change did not "
        "fully solve it. Read the comments for why, and work on top of the current base branch."
    ),
    RunKind.PULL_REQUEST: (
        "This run works an open pull request that somebody else opened; its branch is checked "
        "out. The work it asks for is listed below: make its failing checks pass, address every "
        "review thread and requested change, and finish what its description says. Keep the "
        "author's commits as they are: add your commits on top, never rebase, amend or squash "
        "theirs."
    ),
    RunKind.CONTINUATION: (
        "This run continues interrupted work. Read .ghiw/journal.md first if it exists, check the "
        "branch's commits and any uncommitted changes, and carry on from there."
    ),
}

CONTRACT = """\
## How to work

Work in this order, and do not skip a step:

1. **Specification first (SDD).** Read the repository's specification (README, SPEC.md, PRD.md, or
   whatever AGENTS.md names). If the issue changes specified behaviour, amend the specification
   first, in its own commit, and write the code against the amended text.
2. **Scenarios (BDD).** Turn the issue into acceptance scenarios in Given / When / Then form. Each
   one is backed by at least one automated test named after it.
3. **Domain language (DDD).** Use the repository's existing vocabulary, keep domain logic in the
   domain layer, and introduce a new term only when the domain genuinely gained one.
4. **Tests first (TDD).** For each scenario: write a failing test, run it and see it fail, make the
   smallest change that passes, then refactor on green. A bug fix starts with the test that
   reproduces the bug.
5. **Docs are part of done.** Before you finish, update every document the change touches: the
   specification and README text, configuration tables and help, examples and screenshots lists.
   Where the repository keeps a checklist of requirements (a PRD or roadmap with `- [ ]` items),
   tick (`- [x]`) each item whose acceptance criterion your passing tests now cover, and only
   those; never tick one that is not covered, and never renumber or delete an item.
6. **Done means verified.** The repository's own build and tests pass. "Looks right" is not done.

Read AGENTS.md, CLAUDE.md and CONTRIBUTING.md in this directory first, if they exist. Where they are
stricter than this text, they win.

## Rules

- Work on the branch that is checked out. Create no other branch (no backups before a rebase),
  tag or stash: once the pull request is merged or closed, the manager deletes the branch on
  GitHub and here, together with this worktree, to keep the disk clean, and anything kept outside
  the branch is lost with it.
- Commit your work in this worktree, one concern per commit. Every subject starts with one of
  `+` (added), `-` (removed), `*` (changed), `#` (bug fixed), `!` (critical todo) and a space,
  never with "fix", "bugfix", "changed", "modified" or "updated". After a blank line comes a body of
  change lines, not prose: one short line per change, each starting with one of the same prefixes
  and a space; a longer change may continue on indented lines. For example:

      + the Settings page marks values that are not yet saved (F14.12)

      + every control carries the value it was loaded with
      * a refused save keeps the typed values marked
      # checkboxes get an outline, their background cannot be styled

  Commits with paragraphs of prose are sent back to be rewritten. No message, comment or file may
  say or hint that a tool, bot or AI wrote it: no Co-Authored-By lines, no "Generated with", no
  tool or vendor names.
- Do not push, do not open pull requests, do not use `gh` or the GitHub API. You have no access to
  GitHub here; the manager pushes, opens the pull request and merges after checking your work.
- You have no GitHub access here on purpose: `gh` is not logged in and tests that need GitHub
  (often marked `e2e`) cannot pass in this worktree. That is expected, not a problem to report;
  leave them to CI and run the rest.
- The manager verifies your work by running the repository's build and tests in this worktree. For
  a Python project it activates the virtual environment in `.venv` here, so create it there with
  the project's development dependencies; the `python` on PATH may be an unrelated one.
- Keep `.ghiw/journal.md` up to date while you work: the scenarios, the decisions you took and why,
  what is done and what is next. Another agent may have to continue from it.
- Stop and ask instead of guessing when the issue has more than one reasonable reading that leads to
  different code, when it needs a large design decision (a new dependency, a breaking public API
  change, a data migration, a new top-level component, a change that contradicts the
  specification), or when it is impossible.

## When you finish

Write `.ghiw/outcome.json`, following the JSON schema in `.ghiw/outcome.schema.json`:

- `outcome`: `done` when the work is committed and verified, `needs-input` when you have to ask
  about the issue, `impossible` when it cannot be done, `blocked` when this machine stops you (a
  missing tool, an interpreter or service you cannot set up yourself). Questions are posted to the
  issue, so they are about the issue only; a problem of the machine is `blocked`, and only after
  you tried to solve it inside this worktree;
- `summary`: what you did, or why you stopped, in a few sentences;
- `scenarios`: the acceptance scenarios, one string each;
- `questions`: for `needs-input`, each question with its options and the option you recommend;
- `labels`: see below, otherwise an empty list;
- `subIssues`: an empty list;
- `threads`: on a pull request, one entry for every unresolved review thread listed below, by its
  id: the `reply` posted to it (what you changed, or why you did not), and `resolved` true when your
  change settles it; otherwise an empty list;
- `waitFor`: 0;
- `bundle`: an empty list, unless a section below says otherwise.
"""

TOGETHER = """\
## Commits of a run with several issues

This run works {issues} together, on this one branch. Everything above applies to each of them.
Make one commit per issue, with its specification, tests, code and documentation, and put the
issue's number at the end of the subject, like `+ retries are counted (#{example})`. No commit may
contain or name two issues. Run the whole build and test suite once, after the last issue.

Issues whose commits have no file in common get a pull request each, made from their commits, so
such a commit must build and pass the tests without those of the other issues. Start each entry of
`scenarios` with the number of its issue, like `#{example}: given ...`.

One of {others} that needs an answer, or cannot be done, must not hold up the rest: take its commits
out of the branch, finish the others, and answer `done` with an entry for it in `bundle`: its number
in `issue`, `fits` false, the `reason` in one or two sentences, and its `questions`, if an answer
would help. The reason and the questions are posted on that issue. `outcome` and the `questions`
beside it are about #{leader}. If only that one cannot go on, answer `needs-input` or `impossible`:
the others are then worked without it.
"""


UNDERSTAND = """\
## This run: understand the issue, change nothing

Do not change any file and do not commit in this run. Read the issue, its comments, and as much of
the repository as you need (its specification first), then restate the request so that it can be
built and checked. Issues are often short and not measurable; your restatement is what the work
will be measured against, and it is posted to the issue for the maintainer to correct.

Write `.ghiw/outcome.json` following `.ghiw/outcome.schema.json`:

- `outcome`: `done` when you can restate the request; `needs-input` with questions when it admits
  readings that lead to different code, or needs a large design decision; `impossible` when it
  cannot be done;
- `restatement`: the issue in your own words, in Markdown: the goal in one or two sentences, what
  is in scope and what is not, the acceptance criteria as Given / When / Then scenarios that a test
  can check, and the assumptions you made;
- `scenarios`: the same acceptance scenarios, one string each;
- `summary`: one sentence;
- `labels`: see below, otherwise an empty list;
- `questions`: for `needs-input`, otherwise an empty list;
- `subIssues`: {sub_issues};
- `threads`: an empty list;
- `waitFor`: {wait_for};
- `bundle`: {bundle}.
"""

BUNDLE = """\
## Working several issues in this run

The candidates listed above are queued issues of the same repository. Working some of them together
with this issue saves a build, a test run and a pull request each. Put one entry per candidate in
`bundle`: its number in `issue`, whether it `fits`, and the `reason` in one sentence.

A candidate fits when it is small and clear, and either changes the same area or files as this issue
or does not get in its way at all. It does not fit when it is large, when it needs a decision or an
answer first (put what has to be answered in its `questions`, like your own; they are posted on that
issue), when it depends on something that is not merged yet, or when this issue is large
itself. If in doubt it does not fit: it is then worked on its own, and nothing is lost.

For each candidate that fits, `restatement` restates it in the same way as this issue; without one
it does not fit. {labels}
"""

WAIT = """\
## Waiting for an open pull request

If this issue has to change the same parts of the same files as one of the open pull requests listed
above, so that the two would conflict, or if it builds on one of them, answer `done` with `waitFor`
set to that pull request's number and the reason in `summary`. The issue then returns to the queue
and is started again once that pull request is closed. A shared file alone is no reason: changes in
different places merge by themselves. Otherwise `waitFor` is 0.
"""


def _open_pulls(pulls: Iterable[OpenPull]) -> list[str]:
    lines = []
    for pull in pulls:
        more = pull.file_count - len(pull.files)
        files = ", ".join(pull.files) + (f" and {more} more" if more > 0 else "")
        lines.append(f"- #{pull.number} {pull.title}: {files}")
    return lines


def _areas(areas: Iterable[Area]) -> list[str]:
    """What the maintainer configured for the areas of the run's issues (F3.12)."""
    lines: list[str] = []
    for area in areas:
        if not area.paths and not area.instructions:
            continue
        lines += ["", f"### `{area.label}`"]
        if area.paths:
            globs = ", ".join(f"`{path}`" for path in area.paths)
            lines += [
                "",
                f"This area lives in {globs}. Look there first, and change files elsewhere only "
                "where the issue needs it.",
            ]
        if area.instructions:
            lines += ["", area.instructions]
    if not lines:
        return []
    return [
        "",
        "## Areas of the repository",
        "",
        "The maintainer set up what follows for the areas this run belongs to. Follow it.",
        *lines,
    ]


def _candidate_labels(candidates: list[Companion], choices: Iterable[str]) -> str:
    """How the candidates without a label get theirs (F4.1)."""
    bare = [other.issue.number for other in candidates if not own_labels(other.issue)]
    names = ", ".join(f"`{name}`" for name in sorted(choices))
    if not bare or not names:
        return "`labels` is an empty list."
    listed = ", ".join(f"#{number}" for number in bare)
    return (
        f"For {listed}, which have no labels yet, choose one to three from exactly this list and "
        f"put them in `labels`: {names}. For the others `labels` is an empty list."
    )


SPLIT = """\
## Splitting a large issue

If the issue is large and has two or more parts that can each be implemented, tested and merged on
its own branch, independently and in any order, split it: put one entry per part in `subIssues`,
with a `title`, a `body` saying what the part is about, and its own Given / When / Then
`scenarios`. Each part becomes a sub-issue that another worker may take in parallel, and nothing is
implemented on this issue itself. Never split when the parts have to be done in sequence or one
builds on another, and never split an issue that is small enough to be done as one: leave
`subIssues` empty and the issue is worked as a whole. Restate the whole issue either way.
"""


def build_prompt(
    repository: str,
    branch: str,
    issue: Issue,
    comments: Iterable[Comment],
    kind: RunKind,
    label_choices: Iterable[str] | None = None,
    feedback: str | None = None,
    understanding: str | None = None,
    phase: str = "implement",
    may_split: bool = False,
    open_pulls: Iterable[OpenPull] = (),
    may_wait: bool = False,
    areas: Iterable[Area] = (),
    companions: Iterable[Companion] = (),
    bundle_labels: Iterable[str] = (),
    asked: Iterable[Comment] = (),
) -> str:
    """``may_split`` offers the understanding run to split the issue into sub-issues (F4.6), and
    ``may_wait`` to put it off until one of ``open_pulls`` is closed (F4.7). ``companions`` are
    the issues worked in the same run; to the understanding run they are candidates (F4.8).
    ``asked`` are the questions that ``comments`` answer (F4.9)."""
    others = list(companions)
    numbers = {other.issue.number for other in others}
    parts = [
        f"# Issue #{issue.number} of {repository}: {issue.title}",
        "",
        f"You are working this GitHub issue in the current directory, a git worktree on branch "
        f"`{branch}`. {_KIND[kind]}",
        "",
        "## The issue",
        "",
        issue.body.strip() or "(no description)",
    ]
    comments = list(comments)
    if comments:
        parts += ["", "## Comments", ""]
        for comment in comments:
            where = f" on #{comment.issue}" if comment.issue in numbers else ""
            parts += [f"**{comment.author.login}** wrote{where}:", "", comment.body.strip(), ""]
    questions = list(asked)
    if questions:
        parts += ["", "## Asked before", "", "The newest comments above answer this:", ""]
        for question in questions:
            where = f"On #{question.issue}:\n\n" if question.issue in numbers else ""
            parts += [where + question.body.strip(), ""]

    choices = sorted(label_choices) if label_choices is not None else None
    if understanding:
        parts += [
            "",
            "## Agreed understanding",
            "",
            "This restatement of the issue was posted to it and is what the work is measured "
            "against. Comments above that came later take precedence over it.",
            "",
            understanding.strip(),
        ]
    if others:
        title = "Candidates for this run" if phase == "understand" else "Also worked in this run"
        parts += ["", f"## {title}"]
        for other in others:
            parts += [
                "",
                f"### Issue #{other.issue.number}: {other.issue.title}",
                "",
                other.issue.body.strip() or "(no description)",
            ]
            if other.understanding and phase != "understand":
                parts += ["", "Agreed understanding:", "", other.understanding.strip()]
    parts += _areas(areas)
    listed = _open_pulls(open_pulls)
    if listed:
        parts += [
            "",
            "## Open pull requests",
            "",
            "Others are changing these files right now. Where you have the choice, keep out of "
            "them, and keep what you must change there small, so that the branches still merge.",
            "",
            *listed,
        ]
    if phase == "understand":
        offer = "the parts of a split, see below, otherwise an empty list"
        wait = "the number of the open pull request to wait for, see below, otherwise 0"
        parts += [
            "",
            UNDERSTAND.format(
                sub_issues=offer if may_split else "an empty list",
                wait_for=wait if may_wait else "0",
                bundle="one entry per candidate, see below" if others else "an empty list",
            ),
        ]
        if may_split:
            parts.append(SPLIT)
        if may_wait:
            parts.append(WAIT)
        if others:
            parts.append(BUNDLE.format(labels=_candidate_labels(others, bundle_labels)))
    else:
        parts += ["", CONTRACT]
        if others:
            listing = ", ".join(f"#{number}" for number in (issue.number, *sorted(numbers)))
            parts.append(
                TOGETHER.format(
                    issues=listing,
                    others=", ".join(f"#{number}" for number in sorted(numbers)),
                    leader=issue.number,
                    example=others[0].issue.number,
                )
            )
    if choices:
        parts += [
            "## Labels",
            "",
            "The issue has no labels yet. Choose one to three that fit from exactly this list and "
            "put them in `labels`: " + ", ".join(f"`{name}`" for name in choices) + ".",
            "",
        ]
    if feedback:
        parts += [
            "## Feedback on your previous attempt",
            "",
            "The manager checked your previous attempt and it is not done yet:",
            "",
            feedback.strip(),
            "",
        ]
    return "\n".join(parts).rstrip() + "\n"
