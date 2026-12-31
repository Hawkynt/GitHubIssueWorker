# GitHubIssueWorker

[![License](https://img.shields.io/github/license/Hawkynt/GitHubIssueWorker)](https://github.com/Hawkynt/GitHubIssueWorker/blob/main/LICENSE)
[![Language](https://img.shields.io/github/languages/top/Hawkynt/GitHubIssueWorker?color=8957D5)](https://github.com/Hawkynt/GitHubIssueWorker)

[![CI](https://github.com/Hawkynt/GitHubIssueWorker/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Hawkynt/GitHubIssueWorker/actions/workflows/ci.yml)
![Last Commit](https://img.shields.io/github/last-commit/Hawkynt/GitHubIssueWorker?branch=main)
![Activity](https://img.shields.io/github/commit-activity/m/Hawkynt/GitHubIssueWorker)

[![Stars](https://img.shields.io/github/stars/Hawkynt/GitHubIssueWorker?color=FFD700)](https://github.com/Hawkynt/GitHubIssueWorker/stargazers)
[![Forks](https://img.shields.io/github/forks/Hawkynt/GitHubIssueWorker?color=008080)](https://github.com/Hawkynt/GitHubIssueWorker/network/members)
[![Issues](https://img.shields.io/github/issues/Hawkynt/GitHubIssueWorker)](https://github.com/Hawkynt/GitHubIssueWorker/issues)
![Code Size](https://img.shields.io/github/languages/code-size/Hawkynt/GitHubIssueWorker?color=4CAF50)
![Repo Size](https://img.shields.io/github/repo-size/Hawkynt/GitHubIssueWorker?color=FF9800)

[![Release](https://img.shields.io/github/v/release/Hawkynt/GitHubIssueWorker)](https://github.com/Hawkynt/GitHubIssueWorker/releases/latest)
[![Nightly](https://img.shields.io/github/v/release/Hawkynt/GitHubIssueWorker?include_prereleases&sort=date&filter=nightly-*&label=nightly&color=FF9800)](https://github.com/Hawkynt/GitHubIssueWorker/releases)
[![Downloads](https://img.shields.io/github/downloads/Hawkynt/GitHubIssueWorker/total)](https://github.com/Hawkynt/GitHubIssueWorker/releases)

> Write an issue, get a merged pull request. GitHubIssueWorker works each issue in the repositories
> you can push to, from label to merge, by the house rules. Any number of machines and coding agents
> (Claude, Codex, Copilot, Antigravity, OpenCode, local or cloud) share the work without doing anything twice
> or leaving an issue stranded.

![The cockpit: readouts, crew lanes with their issues, and the long-term charts](docs/screenshots/workers.png)

## 🧭 Vision

The issue tracker becomes the only interface a maintainer needs. Writing an issue is the same as
assigning it, a comment is a review, and reopening is "not done yet". Everything between the request
and the merged change is handled by workers that follow the same discipline a careful human
contributor would: the specification is written down before the code, the expected behaviour becomes
executable scenarios, the code speaks the domain's language, and every behaviour starts as a failing
test.

A **worker** is one coding agent (a Claude Code, a Codex, a Copilot, an Antigravity, a Claude Code
on a local model, an OpenCode) that works one issue at a time; to work more at once, add the same agent again
(`claude`, `claude-2`, ...). A **manager** is the `github-issue-worker`
process on a machine. It steers all of that machine's workers at once, does everything outward-facing
(push, pull request, merge, close, comment) on their behalf, and only after it has checked the
result: build and tests green, every commit conforming to the house rules, no trace of who or what
wrote it. A change
that cannot pass those checks is never shipped. It comes back to the issue as a question.

Managers form a fleet without a server. Any number of them, on desktops, laptops, containers or in
the cloud, watch the same repositories and coordinate through the repositories themselves. A claim on
an issue is an atomic write to a hidden git ref, so exactly one worker works an issue at a time. A
claim lasts up to seven days without renewal, so a laptop closed over a weekend keeps its issue. A
claim nobody has renewed for eight days goes back to the fleet, so a worker that was removed for good
never blocks anything. A worker claims only when it is idle and able to start, so nothing is ever
reserved by someone who cannot work on it. Usage limits are treated as weather, not failure: the
limited worker pauses its issue, takes nothing new, and resumes on its own when the limit resets.

```mermaid
flowchart TB
    github[("GitHub: issues, pull requests,<br/>claims in refs/ghiw/claims/*")]
    subgraph desktop["desktop: Arch Linux, GPU"]
        direction TB
        office{{"manager office-pc"}}
        claude["claude: Claude Opus 5.5<br/>3 at once: #214, #57, one idle"]
        codex["codex: GPT 6.1 Sol<br/>2 at once: #88, one idle"]
        local["local: Qwen3.8 Flash Next<br/>1 at once: idle"]
        office --> claude & codex & local
    end
    subgraph laptop["laptop: Windows 11"]
        direction TB
        lap{{"manager laptop-01ab"}}
        lapclaude["claude: Claude Opus 5.5<br/>1 at once: #219,<br/>paused by a usage limit"]
        lap --> lapclaude
    end
    subgraph cloud["cloud VM: Ubuntu"]
        direction TB
        ci{{"manager ci-runner-03"}}
        gemini["antigravity: Gemini 4 Argon<br/>2 at once: #91, #93"]
        opencode["opencode: GPT 6.1 Sol<br/>1 at once: idle"]
        ci --> gemini & opencode
    end
    subgraph studio["studio: macOS"]
        mac{{"manager studio<br/>all workers paused"}}
    end
    github <--> office & lap & ci & mac
```

Every machine runs one manager, on whatever operating system it has, with the agents and models
installed there; each polls, pushes, opens and merges pull requests, and claims issues by
compare-and-swap on the same repositories. A worker whose account allows three runs at once works three issues side by side;
another sits idle until an issue it may take turns up. No manager talks to another: they meet only
in the repositories, where each issue has at most one claim.

A local web UI on each manager shows which worker is on which issue, on which local branch, and
gives access to every setting: watched repositories, workers, accounts, fleet behaviour and defaults.
The configuration file and the UI are two views of the same settings.

It is built for one maintainer running many repositories under their own account, and it never acts
on a repository that account cannot push to.

## ✨ Features

- **Watch list of repositories** — add a repository by URL, from the CLI or the UI. Push access is
  verified up front, on every start, and every hour. A repository that loses it is suspended
  with a log entry; other repositories keep running.
- **All repositories of an owner** — one entry watches every repository of an owner that your account
  can push to, including new ones, without archived ones and those you except.
- **New issues, new comments, reopened issues** — detected by polling with conditional requests, so
  an idle repository costs next to no rate limit. See [API budget](#api-budget).
- **Open pull requests, too** — with `pullRequests` on, open pull requests the manager did not open
  are worked like issues: red CI repaired, review threads answered and resolved, the change finished
  and merged. `issues` and `pullRequests` switch each kind on or off per repository. See
  [Pull requests](#pull-requests).
- **Fewer conflicts, and those that remain are repaired** — a new issue is started knowing which
  files the open pull requests touch and may wait for one of them; a pull request that conflicts
  with its base is repaired, the bottom of a stack first. See [Conflicts](#conflicts).
- **Areas of a repository** — a label can bring its own paths, instructions, preferred worker and
  limit of issues at once. See [Fleet coordination](#-fleet-coordination).
- **Automatic triage** — an unlabelled issue gets labels chosen from the repository's existing label
  set; a label it lacks is only created with `createMissingLabels` on.
- **Spec → scenarios → domain → tests → code** — every issue is worked SDD, BDD, DDD and TDD, in that
  order. See [How an issue is worked](#-how-an-issue-is-worked).
- **One manager, many workers** — a single manager steers a Claude Code, a Codex, an Antigravity and
  a second Claude Code on a local model side by side, each on its own issue. Copilot, OpenCode and
  any other CLI agent can join the same way. See [Workers](#-workers).
- **Any installation** — agents installed the normal way are found on `PATH`. Portable setups
  (ClaudeCodePortable profiles, ClaudeLocal) are supported through installation presets.
- **A fleet without a server** — managers on different machines coordinate through atomic claims
  stored in the watched repositories. No double work, no reservations, no orphaned issues. See
  [Fleet coordination](#-fleet-coordination).
- **Usage-limit aware** — a worker whose agent hits its limit is detected, pauses its issue, takes
  nothing new and resumes when the limit resets. See [Usage limits](#-usage-limits).
- **Local UI** — workers, their issues, steps, branches and worktrees at a glance, and every setting
  editable, with the same validation as the configuration file. See [Local UI](#-local-ui).
- **House-rule commits** — prefixed subjects (`+ - * # !`), one concern per commit, signed with your
  key, authored as you, no AI attribution. A commit gate checks all of it before anything is pushed.
- **Pull request linked to the issue** — the branch appears in the issue's *Development* panel and
  the PR closes the issue on merge.
- **CI-aware merge** — the manager waits for required checks, feeds failures back for repair,
  rebases when the base moves, merges with the repository's allowed method and closes the issue.
- **Clean state after every PR** — worktree, local branch, remote branch and checkpoint are removed
  once the PR is done, so the next issue starts from a clean clone.
- **Asks instead of guessing** — ambiguity, impossibility or a large design decision becomes a
  comment with concrete options and a recommendation. Work resumes on your answer.
- **Rework loop** — a comment on an open issue or its PR becomes follow-up commits. A reopened issue
  gets a new branch and PR that build on the earlier work.
- **Trusted input only** — only issues and comments from people with write access (or an explicit
  allowlist) are acted on.

## 📦 Installation

Requires Python 3.13 or newer on Linux or Windows. Install the command into its own environment
with [`pipx`](https://pipx.pypa.io) or [`uv`](https://docs.astral.sh/uv/), straight from the
repository or from a wheel attached to the
[latest nightly](https://github.com/Hawkynt/GitHubIssueWorker/releases):

```bash
pipx install git+https://github.com/Hawkynt/GitHubIssueWorker
# or
uv tool install git+https://github.com/Hawkynt/GitHubIssueWorker
```

The manager drives tools you already use, and must find each of them working:

| Tool | Needed for | Check |
| --- | --- | --- |
| [`git`](https://git-scm.com) | clone, branch, commit, push, claims. Commit signing configured when your repositories require signatures | `git config commit.gpgsign` |
| [`gh`](https://cli.github.com) | all GitHub API access, as `gh api`, authenticated as you | `gh auth status` |
| at least one agent | the workers, run headless | see [Workers](#-workers) |

The manager never handles a token itself: every REST and GraphQL call is a `gh api` call, so `gh`'s
own login, hosts and environment apply. Networked `git` goes to `https://github.com/<owner>/<repo>.git`
with `gh auth git-credential` as its only credential helper, so it needs no SSH key and no second
login. `gh` and every networked `git` call run with the account's
real home directory, taken from the operating system's user database rather than from `HOME`:
launchers such as ClaudeCodePortable and ClaudeLocal relocate `HOME` into a profile, and there `gh`
reports "not logged into any GitHub hosts". `manager.home` overrides the directory, and an explicit
`GH_CONFIG_DIR` or `GH_TOKEN` works as it does for `gh` itself. Agents do not get it: inside a run
there is no GitHub access at all (see Security). `watch` checks the login with one request before it
polls anything, so an account that is not logged in stops there with `gh auth login` instead of
failing somewhere inside the first poll.

## 🚀 Quick start

```bash
./run.sh                                                      # or run.bat on Windows: sets up .venv and starts watch
```

The launcher prints every step and the exact command it runs. It builds `.venv` with the first
Python 3.13 or newer among `$PYTHON`, `py -3` (Windows), `python3.14`/`python3.13` (POSIX),
`python3`, `python` and `uv python find --system`, listing each candidate with its version, and
rebuilds a `.venv` that an older Python made. When a step fails, `run.bat` waits for a key so a
double-clicked window stays open on the error.

When no configuration file exists yet, `watch` detects the local agents (`claude`, `codex`,
`antigravity` / `agy`, `copilot`, `opencode`, plus local portable and ClaudeLocal installations), writes the
initial configuration with one worker per agent found, each switched off until you switch it on,
serves the web UI with the default settings and opens it in your browser so you can add a repository
and use it right away. That first start is **paused**: it polls and shows everything, but claims,
labels and starts nothing until you press **Resume** in the UI, so nothing is worked while you are
still configuring. **Pause all** in the UI (or `watch --paused`) pauses again at any time; the pause
survives restarts until it is resumed, and a run already going finishes.

From the command line:

```bash
github-issue-worker add https://github.com/Hawkynt/ShiftDiff  # verifies push access, creates worker:* labels
github-issue-worker workers --detect                          # finds installed agents and proposes one worker each
github-issue-worker watch                                     # runs until stopped; the UI is at http://127.0.0.1:8765
github-issue-worker watch --paused                            # the same, but paused until resumed in the UI
github-issue-worker watch --drain                             # the running manager finishes its work and exits
github-issue-worker watch --update                            # drain, install the newest nightly, start again
github-issue-worker once                                      # one poll-and-work pass, for cron or a scheduler
```

Then open an issue in that repository. Within one poll interval an idle worker claims it and it is
labelled `worker:working`. The next thing you see is either a question in the issue or a merged pull
request with the issue closed.

Run the same commands on a second machine and the two managers share the work. Nothing else needs to
be configured: they find each other's claims in the repository.

`github-issue-worker watch --dry-run` does everything except write: it logs every claim, label,
comment, push and merge it would have made. Every command takes `--dry-run`, before or after its
name. Nothing outside the cache directory is written: no claim ref, no branch or checkpoint push, no
GitHub request other than a read, no `config.json`, `state.json` or `history.jsonl`. Each write left
out is logged as `dry run, not written: …`. What a dry run would have written it keeps in memory for
the rest of the command, so a claim it "took" is renewed and released like a real one. Run
transcripts go to the cache's `dry-run/logs/`, the one-manager lock and the local control files to
`dry-run/` there, so a dry run never contends with a real manager, and `remove --dry-run` never asks
a running manager to remove anything. `ui --demo --screenshots <dir> --dry-run` lists the
screenshots it would have taken. A dry run stops where a step has to read back what it never wrote,
such as the checks of a pull request it did not open.

`github-issue-worker once` is `watch --once` as its own command, for cron or a scheduler: the same
startup checks, exactly one poll-and-work pass, and it waits for the work that pass started before
exiting — it never serves the UI.

`github-issue-worker watch --drain` ends the running manager without interrupting anything, for a
restart or an update: it starts nothing new, finishes the runs already going and exits with code 0.
The command waits until that manager is gone and then exits with 0 as well, also when none was
running, so `watch --drain && <update> && watch` works in a script; `Ctrl+C` ends the waiting, not
the drain. Give it the same `--config` and `--state-dir` as the manager. **Finish and exit** on the
Cockpit does the same, and every page then says that the manager is finishing. A drain cannot be
taken back: start the manager again afterwards.

`github-issue-worker watch --update` drains the running manager, installs the newest nightly and
starts the manager again (F10.12). While the manager still runs it downloads the wheel with `gh`,
checks it against the digest GitHub publishes and packs the installed version into a wheel to go back
to; when any of that fails, or the newest nightly is installed already, a running manager is not
interrupted. It installs with `pip`, or with `uv` where the environment has no `pip`, into the
environment the command runs from, so `pipx`, `uv tool` and plain virtual environments all work; an
installation from a checkout (`./run.sh`) is refused: update that one with `git pull`. An installed
service is started again as the service; otherwise the manager runs on in the terminal of the
command. The new version is up when it holds the configuration, has passed its startup checks within
two minutes and still runs 30 seconds later. If it is not, or its installation failed, the version
before is installed again, with the versions its dependencies had, and started. The exit code is 0
after an update or when there was nothing to do, 1 after going back, 2 when nothing could be updated
or no version comes up; in a terminal it follows when that manager ends. Run it from the same
installation as the service, and drain managers of other configurations that share the installation
first.

`github-issue-worker service install` keeps the manager running without anybody looking after it, on
Linux as a systemd user unit, on Windows as a scheduled task (F10.7). `service status` shows whether
it is installed and running (exit code 0 only while it runs), `service remove` stops and removes it.
The service runs `watch` with the `--config`, `--state-dir`, `--cache-dir` and `--verbose` given to
`install`; each configuration gets a service of its own. Stop a manager you started by hand first:
only one runs per configuration, and the service tries again until the other one is gone.

| | Linux: `~/.config/systemd/user/github-issue-worker.service` | Windows: task `github-issue-worker` |
| --- | --- | --- |
| Starts | at boot, before you sign in (`install` enables lingering for your account) | when you sign in: `gh` keeps its login in your credential store, which is closed until then |
| After a crash | again after 30 seconds, without a limit on the number of restarts | again within five minutes, also after you closed its window |
| Memory of the manager and its agents | slowed down above 70 % of the machine's memory, the largest process killed above 80 %; `--memory-high` and `--memory-max` take `60%`, `12G` or `infinity`. A killed agent does not stop the manager | no limit |
| Stopping | claims nothing new and waits two minutes for running agents, then ends them; the claims are kept and the next start continues | ends at once; the claims are kept and the next start continues |
| After a drain (`watch --drain`) | stays stopped until `systemctl --user start github-issue-worker` or the next boot | again within five minutes |
| Log | `journalctl --user -u github-issue-worker` | the task's console window |

`install` writes the current `PATH` into the unit, because a systemd user unit does not see the one
of your shell: run it from a shell that finds `git`, `gh` and your agents, and again after `PATH`
changes. Installing again replaces the definition without interrupting a running manager; restart
the service to apply it. `remove` leaves lingering on, since other services may need it
(`loginctl disable-linger` turns it off).

`github-issue-worker list` shows each watched repository's last successful poll (UTC, or
`never polled`), counts by issue lifecycle state, and its current open issues with number, title,
state and current holder when claimed. It includes queued and remotely worked issues, excludes
pull requests, and does not start workers. Counts and current issues come from the same read-only
snapshot; the poll timestamp is persisted separately from the issue/comment cursors. A successful
unchanged poll advances it; a failed poll does not.

`github-issue-worker remove <repo>` accepts the same repository references as `add`. It stops
watching only that repository and checkpoints and releases all its working or paused claims held
by this manager, including claims retained across a restart. A running manager handles the request
through an authenticated loopback control channel, independent of the optional UI: it stops the
affected runs before publishing their checkpoints and releasing their claims, and acknowledges
completion before the command reports success. When the manager is offline, the command performs
the same operation directly. The watch-list change is saved only after release succeeds; failures
are reported and can be retried without discarding recoverable work. Other managers' claims and
other repositories are untouched. Repeating removal is harmless. Use the same `--config` and
`--state-dir` as `watch` (and the same `--cache-dir` when removing offline). If the manager is
starting, stopping or unreachable while still running, removal reports an error asking for a retry
rather than attempting an unsafe offline release.

`github-issue-worker status` shows what is going on, in headed sections: the manager, its workers
(agent, account, the model each runs on, and `limited until …` while the account waits for its
reset), its accounts (each one `available` or `limited`, when the limit resets, and the issues its
workers paused that wait on it), then one section per watched repository with the known managers,
the claims held by this manager (with the worker's model) apart from those held by other managers,
and any unserved issues (`worker:unserved`, with their routing labels and title). Each claim shows
its worker or holder, state, step, branch, how long ago it was renewed and when it expires; paused
claims show when they resume and claims nobody renewed for validity plus grace show as `abandoned`.
Finished claims (done or released) are only counted. Times are UTC with the distance from now,
`2026-11-06 10:00 UTC (in 6d 23h)`.

## 🖼️ Screenshots

Generated from the UI's demo scenario (`github-issue-worker ui --demo`) on every branch push, so they
always show the current UI with the same believable sample fleet.

**Issues**, the start page. Readouts on top (open, worked here, worked elsewhere, waiting), then
every open issue in the watched repositories, what is happening with it in words, and who works it: a worker of this machine with its model and step, which you can
pause, stop & release (the agent is killed and the issue freed) or watch, or a worker of another
manager, marked remote. Where a repository works pull requests, each one a worker took up (claimed,
or carrying a `worker:` label) is listed beside the issues, marked PR and linked to the pull request.
Issues waiting for a worker come in the order they are taken, each with its place and the reason for it.

![Issues page with local and remote workers and waiting issues](docs/screenshots/issues.png)

**Cockpit.** The crew at work and the long view. Readouts on top: merged today, the last seven days
with a 30-day trace, all time, median time to merge, merge rate. Each worker is a lane, tinted with
the colour of the model it runs: agent, account and model, with a row for the issue it runs: a
square coloured by repository, with the issue (its description as
tooltip), a track through the six steps of a run, its branch, which opens the worktree, and its own
log and stop & release. When other managers hold issues, a remote row follows with a sub-row for
each, its branch linked on GitHub. Then the accounts: each one available or limited, its reset
counting down, and the issues paused on it. Below: a flight log of every run of the last day per
worker, issues merged per day by model, agent or repository over 30, 90 or 180 days, the model share, the
running total of merges per model (a line each, or stacked into the total), time to merge, the busy hours by weekday, the weekly model mix
and a ledger of every model used. Every model carries one colour through all of it, drawn from its
maker's hue segment and the model's own name, so `Opus 5` and `Opus 5.5` stay the same hue and a
new model never repaints an old one. Every chart has a tooltip per mark; the history survives
restarts. The deck boots with one animated sequence and keeps still for anyone who prefers reduced
motion.

![Cockpit with readouts, crew lanes, throughput, model mix and time to merge](docs/screenshots/workers.png)

**Worker.** One worker's every setting: its agent, account and installation, and the model it runs
on, picked from the agent's known models or typed, with the effort the agent reasons at, offered as
exactly the levels that agent accepts.

![The settings of one worker with its model and effort](docs/screenshots/worker.png)

**Log.** What a local agent says and does while it works: its messages, the commands and tools it
runs, and their output, refreshed as it goes.

![The log of a worker: messages, commands and their output](docs/screenshots/log.png)

**Issue.** One issue in full: who holds its claim, at which step and until when; every finished run
on it, by any manager; the outcome and the journal of its worktree on this machine; the tail of the
running agent's log; and the claim's history, newest first, its renewals folded into one row. Skip
it, release it or open its pull request from the top of the page.

![Issue page with its claim, runs, journal, log tail and claim history](docs/screenshots/issue.png)

**Repositories.** Readouts for the watch list, then one panel per repository with its overrides and
one per owner whose repositories are all watched; a repository is added only when your account can
push to it.

![Repositories page with the watched repositories and an owner](docs/screenshots/repositories.png)

**Fleet.** Readouts for the claims, then every claim in the watched repositories, this manager's and
other managers', one panel per repository, with step, renewal and expiry. Releasing another manager's claim needs the issue typed out.

![Fleet page with claims from this and two other managers](docs/screenshots/fleet.png)

**Settings.** Every other key of the configuration, generated from its schema, with its default
and whether it is set; values not yet saved stand out, and saving validates, writes the file and
applies the change live.

![Settings page with every configuration section](docs/screenshots/settings.png)

## 🔄 Issue lifecycle

Every watched issue is in exactly one state, and every state except *idle* and *done* is visible as a
label on the issue. *Queued* means unclaimed: any idle, eligible worker may take it. Within a
repository, queued issues labelled `priority:high` are taken first and those labelled `priority:low`
last; within each band the oldest pending event goes first (`fleet.order: "fewest-issues"` orders
across [repositories](#-fleet-coordination) instead). The labels only reorder, they never
queue an issue by themselves.

```mermaid
stateDiagram-v2
  [*] --> Queued: opened / reopened / trusted comment
  Queued --> Triage: claimed by an idle, eligible worker
  Queued --> Unserved: no known worker is eligible
  Unserved --> Queued: an eligible worker appears
  Triage --> Working: restated and labelled, restatement posted
  Triage --> NeedsInput: too vague to start
  Triage --> Split: large, with independent parts
  Split --> Done: every sub-issue completed
  Split --> Queued: trusted comment
  Triage --> Queued: waits for an open pull request
  Working --> NeedsInput: question or design decision / runTimeout or budget reached
  Working --> Paused: agent hit its usage limit
  Paused --> Working: limit reset, or an idle local worker takes over
  Paused --> Queued: hand-off threshold reached (optional)
  Working --> Shipping: build + tests green, commit gate passed
  Working --> Failed: unrecoverable
  Shipping --> Working: CI red (up to N attempts) / conflict
  Shipping --> AwaitingReview: merge blocked by required review
  Shipping --> Done: merged, issue closed, clean-up done
  Shipping --> Train: handed to the merge train
  Train --> Working: check or train failed / conflict / trusted comment
  Train --> Done: merged by the train, issue closed, clean-up done
  AwaitingReview --> Queued: approved / review comment
  NeedsInput --> Queued: trusted answer
  Failed --> Queued: trusted comment
  Done --> Queued: issue reopened
  Done --> [*]
```

In addition, **a claimed state falls back to Queued when its claim is released** (explicitly, by
removing its worker, or by a worker that is broken) **or abandoned** (not renewed for eight days).
The next worker resumes from the last checkpoint.

| State | Label | Claimed? | What is happening |
| --- | --- | :---: | --- |
| Queued | `worker:queued` | no | Waiting for any idle worker that is eligible and available, or for an open pull request it would [conflict](#conflicts) with. |
| Unserved | `worker:unserved` | no | No known worker matches the issue's routing labels. One comment says which capability is missing. |
| Triage / Working | `worker:working` | yes | Labelling, then implementing in the worker's worktree. |
| Paused | `worker:paused` | yes | The worker's agent hit its usage limit, or the machine blocked the run (a `blocked` outcome). It holds the issue and resumes at the reset; a blocked run tries again an hour later, twice as long after each blocked run in a row, at most a day, and limits nobody's account. |
| Shipping | `worker:working` | yes | Pushed, PR open, waiting for checks or merging. |
| NeedsInput | `worker:needs-input` | no | A question is in the issue, or a run hit `runTimeout` or its budget and the comment says what was finished and what was not. Work is checkpointed, so whoever claims the answer continues from it. |
| AwaitingReview | `worker:awaiting-review` | no | PR is green but the ruleset requires an approving review. |
| Train | `worker:train` | no | The pull request is with the repository's [merge train](#merge-trains), which tests and merges it. |
| Failed | `worker:failed` | no | Gave up. The last comment says why and what was tried. |
| Split | `worker:split` | no | Split into sub-issues that are worked on their own. Closed as soon as every sub-issue is completed. |
| Done | — | no | PR merged, issue closed with a summary comment, local and remote leftovers removed. |

Only states that are actively being worked hold a claim. An issue waiting for a human or a review
holds nothing, so it never ties up a worker.

An issue parked at `worker:needs-input` receives no reminders or repeated questions. Without new
trusted input, polling, elapsed time, a manager restart or another manager discovering the issue
never starts another run or renews its released claim. Its checkpoint and label remain until work
resumes. Previously consumed comments, any manager's marked output, untrusted comments and metadata
updates do not count as an answer. Ordinary repository polling continues; waiting uses no agent run.

What counts as an event:

| Event | Effect |
| --- | --- |
| Issue opened by a trusted author | Queued. |
| Issue reopened | Queued as a *reopen run*: a fresh branch from the current base, primed with the previous run's journal and the reason. |
| Trusted comment on an open issue | Queued as a *rework run*. With an open PR, follow-up commits go onto that PR. While the issue is claimed, the comment waits and is delivered to the claimant when its run ends. |
| Trusted review or review comment on the worker's PR | Same as a comment on the issue. |
| Comment on a closed issue | Ignored. Reopening is the signal. |
| Any comment carrying the manager's marker | Ignored. That is a manager's own output, from any machine, even though it is posted under your account. |
| Anything from an untrusted author | Ignored and logged. |
| Issue labelled `worker:skip` | Never touched. A run in progress is stopped at its next checkpoint and its claim released. |
| Issue labelled `agent:<kind>` or `needs:<tag>` | Routing: only workers with a matching agent kind or tag may claim it. |

## 🧠 How an issue is worked

Issues are often short and not measurable, so a first run starts by **understanding** the issue:
the agent reads it and the repository, changes nothing, and restates the request in its own words,
with the goal, what is in and out of scope, acceptance criteria as Given / When / Then scenarios a
test can check, and its assumptions. The manager posts that restatement as a comment ("How I
understand this issue") together with the labels, before any code is written. It is what the work
is then measured against, and a comment correcting it is new input like any other. The issue text
itself stays as its author wrote it. A request that cannot be restated without guessing becomes a
question instead.

**Splitting a large issue.** The understanding run may also split a large issue into GitHub
sub-issues, when it has two or more parts that can each be implemented, tested and merged on their
own, in any order. Parts that have to be done one after the other are not split: the issue is worked
as one. The manager creates the sub-issues, each with a link to the parent, its own scenarios, the
parent's `agent:*`, `needs:*`, `priority:*` and area labels and `worker:queued`, so idle workers on
any machine take them in parallel. The parent gets its restatement, is labelled `worker:split` and
releases its claim; nothing is implemented on it. Once every sub-issue is closed as completed, a
manager closes the parent with one comment listing the sub-issues and their pull requests. A
sub-issue closed as not planned leaves the parent open for you. Sub-issues are never split again,
and a manager that crashed half-way reuses the sub-issues that already exist instead of creating
them twice. `splitIssues: false` turns splitting off.

**Several issues in one run.** Every run costs an understanding run, a build, a test run and a pull
request. With `bundle.max` above 1, a worker that starts a new issue claims up to `max - 1` further
queued issues of the repository along with it, those that share a label with it first. The
understanding run is shown them as candidates and says of each whether it fits and why: the same
area or files, or small ones that do not get in each other's way. The restatement comment names the
answer; what does not fit goes back to the queue at once and is not offered to a bundle again. The
issues that fit get their own restatement and are worked together: one worktree and branch, one
commit per issue that names it (`+ retries are counted (#43)`), and one build and test run. Issues
whose commits touch a common file share one pull request that closes them all; the others get a
branch and a pull request each, all pushed after that one test run, so a merge train can take them in
one batch.

- Only issues nobody has started on are taken along. Pull requests, sub-issues, `priority:high`
  issues and issues that wait for an answer never are, and large ones do not fit.
- When the first issue turns into a question, a split or a wait before any work began, the others go
  back to the queue at once. So they do when the first issue is closed or labelled `worker:skip`.
- A question about a candidate is posted on that candidate. Nobody has started on it, so its claim is
  released at once, and after the answer any worker on any machine may take it, with the question,
  the answer and what was said before in its brief.
- An issue that raises a question or cannot be done during the work leaves the bundle: it gets the
  question or the reason as a comment, `worker:needs-input` or `worker:failed`, and its claim is
  released. Its commits are taken out before anything is pushed, and the others go on.
- When that is the first issue, whose branch the run works on, the others return to the queue
  together: the next of them leads, on a branch of its own, and their restatements are kept. Once
  their pull request is open they stay together instead and wait for the answer.
- Whatever concerns the whole run holds all of its issues: a pause, the merge train, a used-up
  budget, checks that stay red. Each gets the label and a comment that says where to answer, and a
  trusted comment on any of them continues the work.
- `worker:skip` on one of the others takes only that one out: the run stops, and the next one removes
  its commits and its `Closes` line before anything else is pushed.
- Issues with a pull request of their own leave the bundle when it is opened: from then on they are
  checked, repaired and merged like any other issue, by whichever worker is free. At a merge train
  they get `worker:train`, else `worker:queued` until a worker sees the pull request through.
- A commit that names none of the issues, or commits that do not apply without the others, keep the
  whole bundle in one pull request. So does a pull request that is open already.
- The finished run is recorded for every issue that was still in the bundle at its end, and for those
  it opened a pull request of their own for. Its time and cost are shared among them equally, so the
  cockpit counts three merged issues but one run.

The manager then hands the issue to its worker's agent with a fixed working contract, and checks
the result itself instead of trusting the report. The contract, in order:

1. **Spec-driven (SDD).** Read the repository's specification (README, `SPEC.md`, `PRD.md` or
   whatever the repo's `AGENTS.md` names) and decide whether the issue changes specified behaviour.
   If it does, the spec is amended first, in its own commit, and the code is written against the
   amended text.
2. **Behaviour-driven (BDD).** Turn the issue into acceptance scenarios in *Given / When / Then* form.
   They go into the pull-request description, and each one is backed by at least one automated test
   named after it.
3. **Domain-driven (DDD).** Use the repository's existing vocabulary for the concepts the issue
   touches, keep domain logic in the domain layer, and introduce a new term only when the domain
   genuinely gained one, then use it consistently in code, tests and spec.
4. **Test-driven (TDD).** For each scenario: a failing test, observed failing, then the smallest
   change that makes it pass, then refactor on green. Bug fixes start with the test that reproduces
   the bug.
5. **Done means verified.** The repository's own build and test commands pass on a clean checkout of
   the branch, and every acceptance scenario is green. "Looks right" is not done.

The target repository's own `AGENTS.md`, `CLAUDE.md` and `CONTRIBUTING.md` are part of the prompt
and override the defaults above where they are stricter.

Throughout the run the agent keeps a **journal** (`.ghiw/journal.md` in the worktree, never
committed): the scenarios, the decisions taken and why, what is done and what is next. The journal is
what lets a different agent, or the same agent on a different machine, continue the work after a
pause, a crash or a hand-off without starting over.

**When the worker asks instead of acting.** A run ends with a question in the issue, not a guess,
when:

- the issue admits more than one reasonable reading and they lead to different code;
- the change needs a large design decision: a new dependency, a breaking public-API change, a data or
  storage migration, a new top-level component, or a change that contradicts the spec;
- the request is impossible or contradicts itself;
- CI keeps failing after the configured number of repair attempts.

A run that reaches `runTimeout` or its budget is stopped and not started again. The issue is
parked the same way, with one comment naming the limit that was hit, what was finished (the commits
on the branch and what the journal marks as done) and what was not (what the journal has left).
Commenting continues the work from the journal; raise the limit first if it was too tight.

The question comment names the options, the trade-off of each, and the one the worker recommends, so
that "go with your recommendation" is a complete answer.

### Pull requests

With `pullRequests: true` (off by default) a repository's open pull requests are work items next to
its issues, and `issues: false` turns issues off, so a repository is watched for either or both.
A pull request is taken on when it is open and not a draft, its author is trusted, the manager did not
open it (its own pull requests belong to their issue and are worked there), it carries no
`worker:skip` (and, with `mode: labeled`, carries `worker`), and its branch can be pushed to: the
branch lives in the repository itself, or it comes from a fork whose author allows edits by
maintainers. One whose branch cannot be pushed to is labelled `worker:unserved` with one comment
saying why.

It is worked when something asks for work: it was opened or reopened, its checks turned red, a review
requested changes or left an unresolved thread, or a trusted comment asks for more. One that waits
for a person (`worker:needs-input`, `worker:awaiting-review`, `worker:failed`) is worked again when a
person acts: a trusted comment, a trusted review or review comment newer than the last run saw (an
approval included, so an approved pull request merges), or a new head whose checks fail. A push whose
checks pass asks for nothing by itself, and the head the last run left failing does not wake it
again; the claim records the newest review and the head each run saw. The worker checks
out the pull request's own branch, never a new one, and gets its title and description, the change
against its base, the failing jobs' logs, every unresolved review thread, the trusted reviews and
review comments it has not seen yet, and the trusted comments. A review's text is work even when the
checks are green; an approval's is not.
It works in the same order as an issue (spec, scenarios, domain, tests, code) towards three goals:
the checks are green, every review thread is answered and, where the change addresses it, resolved,
and the change does what its description says. Its commits pass the same commit gate and are pushed
on top of the branch, never forced over the author's commits; a moved base is merged in rather than
rebased onto, so the author's history stays.

When the checks are green, no review requests changes and the repository's rules allow it, the pull
request is merged with `mergeMethod`, and the issues it closes are closed by its own closing
keywords. Otherwise it ends as an issue would: a question on the pull request (`worker:needs-input`),
or `worker:awaiting-review` when only a review is missing. A review that still requests changes holds
the merge even where the branch rules would allow it, until its reviewer approves or it is dismissed,
and a pull request that was made a draft again is never merged; both wait as `worker:awaiting-review`
with a comment saying which. Pull requests and issues share one number space, so claims, labels and
the queue treat both alike.

A pull request from a fork is checked out from `refs/pull/<n>/head` and pushed back to the fork's
own branch, which its author allowed by ticking *Allow edits by maintainers*; one whose fork was
deleted is labelled `worker:unserved`. The brief carries the change against the base (the files,
then the diff, cut at 20 000 characters) and, for each failing GitHub Actions job, the last 120 lines
of its log.

Every unresolved review thread the run is given gets an answer: the worker writes one per thread,
by its id, in `threads` of the outcome (the reply, and whether its change settles the thread), and a
`done` that leaves one out is sent back. Once the change is pushed, the manager posts each reply in
its thread, resolves the settled ones, and asks every reviewer whose latest verdict requested changes
to review again. A thread whose latest comment is the manager's reply waits for its reviewer: it is
neither given to a worker again nor counted as work until the reviewer answers.

### Conflicts

Many workers in one repository produce pull requests that touch the same files.

**Avoided.** An issue is started with the list of open pull requests and the files each of them
changes, at most 40 files each; only those from a branch of the repository itself or by a trusted
author are listed. The understanding run of a new issue may answer that it has to wait for one of
them (`waitFor` in the outcome). The manager then says so once in the issue, removes the worktree and
releases the claim; the issue stays `worker:queued` and starts anew, from the base of that moment,
once that pull request is closed. A trusted comment written meanwhile starts it at once.

**Repaired.** With `pullRequests` on, an open pull request that conflicts with its base is work, also
when nobody commented, no check failed and it was opened before the watch began. One the manager
opened for an issue (`worker:awaiting-review`, `worker:failed`) is repaired through that issue. The
open pull requests are looked at in one request: at the start, when a pull request changed, while
GitHub still works out whether one conflicts, and every ten minutes, since a push to the base is no
event.

- The bottom of a stack comes first, then the oldest; one stacked on a conflicting pull request waits
  until that one is no longer queued or worked.
- The same head and base are repaired once. A later head or base starts another attempt; after three
  that did not resolve the conflict the worker asks. A trusted comment starts the count anew, and so
  does a new head pushed to a pull request that waits for an answer.
- A question that is already open (`worker:needs-input`) is not overtaken by a moved base.
- A generated file is never merged by hand: the worker takes either side and runs the repository's
  own command that generates it.
- One the [merge train](#merge-trains) has is repaired in the same order, but by the train's rules:
  its repair rounds are the ones counted there.

### Merge trains

A repository with a merge train (`.github/workflows/train.yml` of
[RepositoryTemplate](https://github.com/Hawkynt/RepositoryTemplate)) tests and merges its pull
requests in batches. With `mergeMethod: "train"`, or `"auto"` where the default branch has that
file, the manager never merges there. Once the local checks pass and the pull request is open, the
issue is labelled `worker:train`, its claim is released and the worker takes the next issue while CI
and the train run.

Every five minutes the manager looks at the pull requests it handed over, and at once when a trusted
comment arrives on the issue. An idle worker takes one up again when:

- a check of its head failed (the newest run of each check decides), or the train rejected it (a
  failed `train/full` status): the brief carries the end of the failed jobs' logs;
- it conflicts with its base, or the train labelled it `needs-rebase` and its base has moved on;
- a trusted comment on the issue or on the pull request asks for more. `/merge` is a word to the
  train, not to a worker.

The repair rounds count across these runs: after `ciRepairAttempts` of them without a trusted
comment in between, the worker asks. A pull request the running batch contains (a
`Merge-Train-Pull` trailer in `main...merge-train`) is never pushed to, because that would discard
the batch: failures and conflicts wait, and a worker that has something to push waits for the batch
to end. If the batch merged the pull request meanwhile, what is left goes into a new one; on a pull
request somebody else opened, a comment says that it was not delivered.

A pull request stacked on another one moves to the default branch once that one was merged. When the
train merged a pull request, the manager closes the issue with the usual summary, deletes branch and
worktree, and credits the merge to the run that handed it over. One that a person closed unmerged is
parked as `worker:needs-input`. Pull requests somebody else opened are handed over the same way; the
train itself decides whose it takes, and which need the owner's `/merge`.

## 🤹 Workers

A worker is one agent, in one installation, billing against one account, working **at most one
issue at a time**. A manager runs any number of workers concurrently, typically one per agent you
have:

```
manager "office-pc"
  ├─ worker claude      Claude Code (ClaudeCodePortable profile "default")   → Hawkynt/ShiftDiff#12
  ├─ worker codex       Codex       (ClaudeCodePortable profile "codex")     → Hawkynt/PNGCrushCS#88
  ├─ worker antigravity Antigravity (ClaudeCodePortable profile "agy")      → paused until 15:00
  └─ worker local       Claude Code on a local model (ClaudeLocal)           → idle
```

Every agent is driven through the same contract, so agents are interchangeable mid-issue:

- **Input:** one prompt file with the issue, the trusted comments, the run kind, the working contract
  and, when continuing, the journal and the checkpoint it resumes from.
- **Output:** `.ghiw/outcome.json` in the worktree (`outcome`: `done` / `needs-input` / `impossible`
  / `blocked`, `summary`, `scenarios`, `questions[]` with options and a recommendation, and on a
  pull request `threads[]`, the answer to each review thread, and `waitFor`, the open pull request a
  new issue waits for, else 0; with several issues in one run also `bundle[]`, which of the others
  fit or have to leave, and their questions). Questions
  go to the issue, so they are about the issue only. A problem of the machine (a missing tool, an
  interpreter on PATH) is `blocked`: it stays in the manager's log and UI, the issue is only
  labelled `worker:paused`, and the run tries again an hour later, doubling the wait after
  each blocked run in a row up to a day. Agents that can enforce a
  JSON schema natively are given one as well. The outcome file is the contract, so an agent without
  that feature still works.
- **Signals:** an adapter turns the agent's own output into *progress*, *cost*, *session id*,
  *model* and *usage limit* events. Usage-limit detection is the part that differs most between vendors. See
  [Usage limits](#-usage-limits).
- **No permission prompts.** A headless run has nobody to answer a prompt, so every adapter starts
  its agent with prompts switched off: `--dangerously-skip-permissions` for `claude` and `agy`,
  `--dangerously-bypass-approvals-and-sandbox` for `codex`, `--allow-all-tools --allow-all-paths` for
  `copilot`, all permissions allowed in the run's own configuration for `opencode`. What keeps the agent from acting outward is its environment, not a
  prompt (see Security).

| Agent kind | Invocation | Continues a conversation with | Native schema | Limit signal |
| --- | --- | --- | :---: | --- |
| `claude` | `claude -p --output-format stream-json --verbose --dangerously-skip-permissions` | `--session-id` / `--resume` | `--json-schema` | `rate_limit_event` (`status`, `resetsAt`), `api_error: usage_limit_reached` |
| `codex` | `codex exec --json --dangerously-bypass-approvals-and-sandbox` | `codex exec resume <id>` | `--output-schema` | `error` / `turn.failed` message text, "try again at …" |
| `antigravity` | `agy -p --output-format stream-json --dangerously-skip-permissions`, prompt as a pointer to `.ghiw/prompt.md` | `--conversation <uuid>` | — | message and log text |
| `copilot` | `copilot -p --output-format json --allow-all-tools --allow-all-paths --no-ask-user --disable-builtin-mcps`, prompt as a pointer to `.ghiw/prompt.md`, `--model`, `--reasoning-effort` | `--resume=<id>` | — | `session.error` and stderr text ("You've hit your rate limit", quota) |
| `opencode` | `opencode run --format json`, model as `provider/model` | `--session <id>` | — | provider error events |
| `command` | any CLI, from the worker's argument template `command` | an argument containing `{session}` | — | `limitExitCodes`, else `limitPatterns` on a failed run |
| `remote` | a vendor's cloud agent: submit, poll, collect the diff | vendor-defined | — | vendor API |

**A `command` worker** runs any further CLI agent from its argument template, `workers[].command`:
an argument list whose first entry names the program, found on `PATH` or given by an `executable`
installation. In every argument `{prompt}` becomes the prompt text, `{worktree}` the worktree's
absolute path, `{outcome}` the absolute path of `.ghiw/outcome.json` and `{session}` the id of the
conversation being continued; other braces stay as they are. On a fresh run an argument containing
`{session}` is left out, so a flag and its value belong in one argument (`--resume={session}`). The
prompt is also written to `.ghiw/prompt.md`, and stdin stays empty. An exit code listed in
`limitExitCodes` means a usage limit; a run that exits non-zero or writes no outcome is a usage limit
when a line of its output matches one of `limitPatterns` (regular expressions, case-insensitive), and
an error otherwise. Exit code 0 with a valid outcome file is a finished run.

```json
{ "name": "aider", "agent": "command", "account": "openrouter", "priority": 5,
  "command": ["aider", "--yes-always", "--message", "{prompt}"],
  "limitPatterns": ["rate limit", "quota exceeded"], "limitExitCodes": [75] }
```

**Which model ran** is read while the run is active: Claude's response events, Codex's latest turn
context in its own session file, the model named on Copilot's own messages and tool events,
Antigravity's own conversation log in its profile, and for ClaudeLocal the gateway's model
id matched against `claude.sh --list` for its human name (e.g. "Qwen3.8-Flash-Next IQ3_S"). The
manager logs it with every run, remembers each worker's last one, and `status` and the UI show it
next to the worker and on the issue it works. A switch in flight updates the worker immediately;
work history retains every observed model used, and credits a merge to the final model once.
Only activity the vendor reports can be attributed; an undisclosed internal fallback stays unknown.
A quota error recovered by a later successful turn does not pause the finished run.

A conversation is continued natively only when the same worker resumes its own issue. Everywhere
else (another worker, another machine, a cloud agent) the next run starts a fresh conversation primed
with the journal and the checkpoint, which is why the journal is mandatory.

### Installations

How a worker finds its agent is the worker's **installation**. The default needs no configuration,
and the presets exist for setups that keep agents out of the system:

| Installation | Finds the agent | Environment |
| --- | --- | --- |
| `path` (default) | The executable of the agent kind on `PATH` (`claude`, `codex`, `copilot`, `agy`, `opencode`). | The agent's standard config and login locations. This is every normal installation: npm, the vendors' installers, package managers. |
| `executable` | An explicit `path`. | Plus any `env` entries you give. |
| `claudecodeportable` | A `root` (default `~/ClaudeCodePortable`) and a `profile`. Resolves the profile's own CLI directly: `npm-global/bin/claude` or `npm-global/bin/codex` (on Windows `npm-global\claude.cmd` or `npm-global\codex.cmd`), or `.local/bin/agy` (on Windows `AppData\Local\agy\bin\agy.exe`), with the portable node first on `PATH`. The interactive launchers are not used, because their menus, first-run installers and banners would land in the agent's output. | The profile's `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, or the profile as `HOME` for Antigravity, as the launchers set them. On Windows, Antigravity's per-profile login swap is the launcher's and is not reproduced. |
| `claudelocal` | A `root` (default `~/ClaudeLocal`), for a `claude` worker. Runs ClaudeLocal's separate Claude Code: `claude.sh --dir <worktree> --prompt - --output-format json` (or `Claude.bat`) with an optional `--model`. | ClaudeLocal's own Claude Code against its local gateway, with its own config and sessions, independent of any other Claude installation. Availability is `claude.sh --status`. Never `--stop` or `--tune`. |

`github-issue-worker workers --detect` looks in all of these places and proposes one worker per agent
it finds, with the installation that found it. ClaudeCodePortable profiles are searched under
`~/ClaudeCodePortable`, under every folder in `manager.portableRoots`, and under the root of the
portable session the manager runs in (from its `CLAUDE_CONFIG_DIR` or `CODEX_HOME`); agents on
`PATH` are listed as well, next to any portable profile of the same kind. A found worker's account
is named after its login where the profile records one: a Claude profile logged in as
`someone@example.com` (its `claude-config/.claude.json`) is proposed on account
`claude-someone@example.com`, so two profiles on one login share one account and its limit. A
profile without a readable login, and every other kind, is proposed on `<kind>-<profile>`.

**An installation counts only once it answers.** Every found installation, and every worker described
by hand, is asked `--version` (ClaudeLocal's launcher: `--status`) in the environment a run would
get, and the first line it prints is its version: `2.1.331 (Claude Code)`, `codex-cli 0.169.0`,
`1.1.1`. Only one that answered can be added; one that did not is listed with the reason and cannot
be added. The version shows on every worker's lane in the cockpit, is asked again on every start and
whenever the executable changes (an agent that updated itself), and a change is logged. A worker whose
installation is missing, does not answer or is not logged in is shown as *unavailable* with the
reason, and claims nothing. Each click on **Add** adds one more worker of that installation.

### Accounts

Every worker has an **account**: an opaque name for what its agent bills against. Usage limits belong
to accounts, not to workers or machines. Two workers on one account, on one machine or on two, share
its limit (see [Usage limits](#-usage-limits)); detection names a Claude profile's account after the
login inside it for that reason. Concurrency is the number of workers: each worker runs
one issue at a time and holds at most one claim, so an agent added three times (`claude`,
`claude-2`, `claude-3`, the same installation and account) runs three issues at once and pauses as one
when their account hits its limit. A local model that serves one request at a time, as ClaudeLocal's
gateway does, is added once, so a second issue waits instead of queuing inside the engine. A
worker's name cannot end like the instance names older versions used (`.2`). A configuration
written by such a version has its `accounts.<name>.maxConcurrentRuns` of N read once as N workers of
that account. A local model has no vendor usage limit; its worker is *unavailable* instead while the
gateway is not running.

**Choosing who takes an issue.** When several idle workers of one manager are eligible for an issue,
the one with the lowest `priority` value takes it, and among equals the one whose account has the
most headroom left. Triage uses the cheapest available worker that can produce structured output.

Remote agents do not push. Their result is collected into the manager's worktree and goes through
the same verification and commit gate as a local run, so a cloud agent cannot bypass the house rules.

## 🌐 Fleet coordination

Managers never talk to each other. They read and write three kinds of hidden ref in each watched
repository. They are outside `refs/heads` and `refs/tags`, so clones, branch lists and the default
branch's ruleset never see them:

| Ref | Holds |
| --- | --- |
| `refs/ghiw/claims/<issue>` | Which worker of which manager works the issue, since and until when, at which step, and which events are already consumed. |
| `refs/ghiw/wip/<issue>` | The latest checkpoint: the branch's commits plus a snapshot of uncommitted work, and the journal. |
| `refs/ghiw/managers/<manager>` | Presence: the manager's workers with their kinds, tags, accounts and states, and the usage state of each account. |

**A claim is a compare-and-swap.** Every change to a claim is a new commit whose parent is the claim
as last seen, pushed with `git push --force-with-lease=<ref>:<expected>`. Creating a claim expects
the ref to be absent. Git applies the push only if the ref still holds the expected value, so of any
number of workers racing for the same issue, exactly one wins and the others are told so. (Measured
against github.com: six concurrent creates of one claim ref produced one winner, stale updates and
stale deletes were rejected. GitHub's REST ref-update endpoint, by contrast, accepted a
non-fast-forward update with `force=false`, so it is not used for claims.)

The claim's `claim.json` records:

```json
{
  "issue": 42,
  "holder": { "manager": "office-pc-7f3a", "worker": "codex" },
  "generation": 7,
  "state": "working",
  "step": "implement",
  "claimedAt": "2026-10-30T09:02:51Z",
  "renewedAt": "2026-10-30T12:11:12Z",
  "expiresAt": "2026-11-06T12:11:12Z",
  "pausedUntil": null,
  "consumedThrough": { "comment": 2398177412, "review": null, "head": null },
  "takeovers": 0,
  "branch": "issue/42-retry-on-timeout",
  "model": "GPT 6.1 Sol",
  "runs": [
    {
      "manager": "laptop-01ab", "worker": "claude", "agent": "claude",
      "model": "Claude Opus 5.5", "kind": "first", "verdict": "needs-input",
      "started": "2026-10-29T15:40:02Z", "finished": "2026-10-29T15:52:40Z"
    }
  ]
}
```

Two more fields appear when they apply: `conflictRepair` (`head`, `base`, `attempts`), the last
attempt to repair a [conflict](#conflicts), and `waitFor`, the pull request a new issue waits for.
A third, `bundle`, marks issues that are [worked in one run](#-how-an-issue-is-worked): `id` is the
number of the first issue, which leads the bundle, and on the leader's claim `issues` lists the
others, `agreed` says that the understanding run chose them, and `left` lists those that are no longer
worked with it: taken out, or shipped with a pull request of their own.
Each of the others has a claim of its own with the same `id`. It follows the leader's: no manager
claims it by itself, and whoever claims or takes over the leader takes the whole bundle. Managers
older than this field do not know that, so update all of them before setting `bundle.max`.

`model` is the model the holder runs, so other managers can show it. `runs` lists every finished
run on the issue, by any manager, appended with a compare-and-swap like every claim write. The
cockpit's statistics come from the `runs` of all claims in the watched repositories, so managers
on different machines that watch the same repositories compute the same numbers; time to merge runs
from the issue's first run since its last merge, wherever that ran. An entry has two more fields when
they apply: `costUsd`, what the run cost as far as its agent says, and `issues`, all issues a bundle's
run worked, its first one first. Each of their claims carries the entry with the whole time and cost;
whoever adds them up divides both by the number of issues and counts the run itself once.

**One claim per worker, held up to seven days.** A worker holds at most one claim, or those of one
bundle. The claim is valid
until `expiresAt`, seven days after its last renewal. The manager renews it at every step, every
checkpoint, and at least once a day while it is running. Another worker may take a claim over only
once it has not been renewed for **eight days**: the seven days of validity plus one day of grace, so
a holder that returns right at the edge is never raced. Times come from GitHub's own `Date` header,
never from the local clock, so machines with skewed clocks still agree.

**Released, not just expired.** Waiting eight days is the last resort for a worker that disappeared
for good. Every case the manager knows about releases the claim at once, with a checkpoint:

- the issue moves to a waiting state (NeedsInput, AwaitingReview, Failed) or is done;
- a worker is removed from the manager's configuration (CLI or UI): its claim is released on the
  next start, or immediately when the manager is running;
- a repository is removed from the watch list: its local runs stop, their work is checkpointed,
  and this manager's claims in that repository are released before removal completes;
- a worker stays *unavailable* (not installed, logged out, broken) for more than `releaseBrokenAfter`
  (default 1 hour);
- you release it yourself: `github-issue-worker release <owner/repo#n>`, or the UI. Releasing another
  manager's claim, for a worker you know is gone, needs `--force` and is recorded in the claim's
  history.

A clean shutdown of the manager checkpoints but **keeps** its claims, because seven days are meant to
cover a machine being off. `watch --release-on-exit` releases them instead.

**Fencing.** Before every outward write (push, branch link, comment, label, merge) the manager
confirms that the worker's claim is still the current value of the ref. If the claim has passed
`expiresAt` (the machine was off for more than a week), it renews first and continues only if that
compare-and-swap succeeds. A rejected renewal means another worker took over: the run is abandoned,
and its local work is discarded, because the new holder resumes from the last checkpoint. Writes
carry their own guards too: the issue branch is pushed with `--force-with-lease` against the commit
this worker last pushed, and the merge passes the expected head `sha`, so a worker that lost its
claim cannot overwrite or merge somebody else's work.

**No reservations.** A worker claims an issue only when, at that moment, it holds no other claim, it
is eligible for the issue (routing labels), its installation is available, and its account is not
limited and is below its claim-stop threshold. It never queues claims ahead of time: the candidates
of a bundle are claimed with the issue it starts and, unless they are worked with it, released by the
understanding run.

**No double work.** Pollers on every manager only find *candidates*. Whether an event still needs
work is decided by the claim's `consumedThrough`: a comment counts as handled only once the holder has
advanced `consumedThrough` past it in a successful compare-and-swap at the end of the run that used
it. On a pull request the same write records the newest review or review comment the run saw
(`review`) and the head it left (`head`). Comments posted by any manager carry the marker and are never candidates. Two workers that see the
same new comment race for the claim, and the loser drops it.

**Checkpoints.** The manager pushes a checkpoint to `refs/ghiw/wip/<issue>` after each step, every
`checkpointInterval` (default 5 minutes) during a run, and before it pauses or releases. A checkpoint
is a commit whose first parent is the issue branch's local head and whose tree is the full worktree,
uncommitted changes included. Ignored build output and transient run files are excluded; the
journal is included even though its directory is ignored. A new holder checks out the branch
commits and restores the rest as uncommitted work. The issue branch itself only ever receives
verified, gate-checked commits.

**Presence** on `refs/ghiw/managers/<manager>` is renewed every 15 minutes. It feeds the UI's fleet
view, the *unserved* check, and shared account limits. It never decides a takeover, only the claim
does. A manager not seen for an hour shows as offline, and its presence ref is pruned after 30 days.
It is published as soon as the manager has confirmed access to the repository, also while the manager
is paused or finishes its last runs before it exits. Per account it holds the number of running workers and, for a
[paced](#-usage-limits) account, `workers.max`, the current number and the latest weekly reading:

```json
{
  "manager": "office-pc-7f3a",
  "since": "2026-10-30T07:58:10.120000+00:00",
  "renewedAt": "2026-10-30T12:13:12.480000+00:00",
  "accounts": {
    "ca978112ca1bbdca": {
      "running": 2, "max": 4, "workers": 3,
      "reading": {
        "at": "2026-10-30T12:00:04+00:00", "used": 0.46, "resetsAt": "2026-11-02T08:00:00+00:00"
      }
    }
  }
}
```

An account appears as the start of the SHA-256 of its name, because a proposed name holds the login's
e-mail address and everybody who can read the repository can read its refs.

**Nothing stalls.** Every way an issue can get stuck has a recovery:

| Situation | Recovery |
| --- | --- |
| The holder's machine is off or offline | It keeps its claim for up to seven days, and resumes it when it comes back. |
| The holder's worker was removed, or the manager is gone for good | The claim is released on the manager's next start; if the manager never comes back, the claim is free after eight days without renewal. `release --force` shortens that when you know. |
| The holder's agent is broken or logged out | Released after `releaseBrokenAfter`, with a checkpoint. |
| The holder lost its claim but does not know it yet | Fencing stops it before its next write. |
| The agent hit its usage limit | [Usage limits](#-usage-limits): the issue pauses and resumes at the reset, or an idle local worker continues it. |
| No known worker can serve the issue's routing | `worker:unserved` and one comment naming the missing capability. Re-queued as soon as presence shows an eligible worker. |
| The issue crashes every holder it meets | After `maxTakeovers` takeovers without progress: `worker:failed` with the evidence, and no further attempts until a trusted comment. |
| Labels drifted from claims (a manual edit, a crash between two writes) | The claim is the truth. The holder or, for unclaimed issues, any manager repairs the label on its next poll. |

**Takeovers without progress.** `takeovers` counts the takeovers of abandoned claims since a run on
the issue last ended: released, done, or paused at a usage limit. Each of those
resets it to 0. The worker that finds an abandoned claim whose `takeovers` already reached
`maxTakeovers` does not take it over a further time. It releases the claim at step `failed` in the
same compare-and-swap, labels the issue `worker:failed`, and comments the evidence: the takeover
count, the step the last holder reached, the last holder and its last renewal, and the finished runs.

**Concurrency per repository** is a fleet-wide soft limit (`maxActiveIssuesPerRepository`, default
4): a worker does not claim when it already sees that many live claims in the repository. Two
managers racing can exceed it briefly. Working and paused claims count across all managers, even
when their manager is offline or their issue is absent from the current poll. They count through
claim validity and grace; released, done and abandoned claims do not count, and a bundle counts as
one. Full repositories keep
new candidates pending for later polls, while existing holders may continue or resume. Each manager
uses its own effective default or repository override, including live configuration changes.

**Sharing the workers across repositories** is a weighted round robin (`priority`, default 1). Each
pass starts one repository further down the list. When a worker is free and several repositories
have issues it could run, the one with the fewest running issues per priority goes first, and on a
tie the one that started an issue longest ago. A repository with priority 2 gets about twice the
workers of one with priority 1, yet every waiting repository gets its turn, and a repository whose
issues the free worker cannot run holds nothing back. A repository alone with work takes every
worker. This is `fleet.order: "weight"`, the default.

**Areas** divide a repository whose parts need different treatment. Each entry of a repository's
`areas` names a label; an issue or pull request that carries it, in any case, belongs to the area:

- `paths` are the globs the area lives in, and `instructions` are more of your text. The brief of
  every run in the area carries both. The paths tell the agent where to look; they assign nothing
  and forbid nothing.
- `worker` is preferred: it takes the item when it is free, whatever its `priority`. When it is not,
  another worker takes the item, so nothing waits for one worker. `agent:<kind>` and `needs:<tag>`
  still decide who may take it at all.
- `maxActiveIssues` is a soft limit like the one of the repository, which holds as well: working and
  paused claims of all managers count. Issues of a full area stay queued, and the issues behind them
  go first. Work that already holds a claim goes on. A [bundle](#-how-an-issue-is-worked) counts as one in every
  area its issues belong to.

An item with the labels of several areas belongs to each of them: it gets all their instructions,
starts only when none is full, and prefers any of their workers. An issue that gets its area label
from triage has the instructions from its next run on and counts from then on; the sub-issues of a
split issue inherit its area labels. A run on several issues has the instructions of all their areas;
an issue whose area is full, or whose preferred worker is free, is not taken along by another
worker's run. The labels are yours to create. Areas are read by the manager
that has them in its configuration, so give all managers of a repository the same.

**Few open issues first** is the other order, `fleet.order: "fewest-issues"`; `priority` then has no
effect. Each pass first collects what every repository has waiting, then hands the free workers out
over all of it, in this order:

1. issues and pull requests labelled `priority:high`;
2. what a trusted person wrote within the last day: a new issue, or an answer on an issue or pull
   request. A sub-issue the manager split off is not new, and neither is anything `priority:low`;
3. the backlog.

Within each of the three the most urgent goes first. The urgency is the waiting time divided by
`1 + log2(1 + open issues)`, where the open issues are those of the repository without
`worker:skip`. The waiting time runs from the event that queued the item or from the last time its
repository was given a worker, whichever is later, and survives a restart. So a repository with
1500 open issues waits about six times as long as one with a single issue, but its turn comes. A
pull request that needs repair (a conflict, red checks, requested changes, open review threads) is
three times as urgent as an issue of the same repository that waited as long. A repository's
`priority:low` items come after the rest of its backlog. On a tie the repository with fewer open
issues goes first.

Merges need no lock, because each one is guarded by its
expected head `sha` and conflicts go back through rebase and re-verification.

## ⏳ Usage limits

Every subscription and most API keys have usage windows (five-hourly, weekly, a spend cap). The
manager treats a worker hitting one as an ordinary, expected event.

**Detection is layered**, strongest signal first, because no vendor's headless output is reliable on
its own:

1. A structured event: Claude's `rate_limit_event` with `status: rejected` and `resetsAt`.
2. A structured error on the result: `api_error: usage_limit_reached`.
3. Message text matched by the adapter's patterns ("You've hit your usage limit", "weekly limit ·
   resets 11am (UTC)", "try again at …", "You've reached your weekly rate limit"), with the reset time parsed in the timezone the agent states,
   or the manager machine's own.
4. The agent's transcript or log file, read when the process exits non-zero with no outcome (Claude
   can exit 1 with the limit message only in the transcript).
5. *Suspected limit*: the agent died without an outcome and without any of the above, twice in a row
   on the same account. The account is treated as limited with no known reset.

Each adapter's patterns are pinned by tests against captured real outputs, so a vendor changing its
wording breaks a test, not the fleet.

**A limited account takes no new work.** None of its workers, on this or any other manager, claims
an issue until the limit resets. The limit and its reset time are published in presence, so other
managers learn it without spending a failed run.

**Warnings stop new claims early.** When an agent reports that a window is nearly used up (Claude's
`allowed_warning`, or utilisation at or above `stopClaimingAt`, default 90 %), its worker finishes the
current issue but takes no new one.

**The number of workers follows the weekly quota.** An account with `workers.max` set is *paced*: its
weekly quota shall be used up between 24 and 6 hours before its reset (`useUpBefore`), whatever else
uses the account. Such an account starts with `workers.min` workers at once, and every 30 minutes the
manager reads how much of the week is used and compares the rate of the last six hours with what is
left:

| The quota would last, at that rate | Workers at once |
| --- | --- |
| longer than `useUpBefore.to` before the reset | one more, up to `workers.max` |
| until some time between `from` and `to` | unchanged |
| not even until `useUpBefore.from` before the reset | one less, down to `workers.min` |
| on the last day (from `useUpBefore.from` on) | all of them, unless it ends in time anyway |

- One fewer never stops a run: the worker finishes its issue and then waits.
- The number caps the account's configured workers. It adds none: four at once need four workers on
  the account.
- The rate needs an hour of readings. Time across a reset is left out of it, so the first decision of
  a new week still rests on the last hours of the old one.
- Without a current reading the number stays as it is. The readings and the number survive a restart.
- The quota is read from the agent, not learned from a refused run: `claude -p /usage` answers without
  a model call. Its weekly line for all models counts; an account without a five-hour limit has only
  that one. `codex app-server` answers `account/rateLimits/read`, also without a model call; the
  window of seven days counts, whether or not there is a five-hour one. `agy -p /usage` answers
  without a turn; the week of the Gemini models counts. An agent that cannot tell
  leaves its account at `workers.min`.
- `stopClaimingAt` does not hold a paced account back in its weekly window.

**Managers on one account share the number.** They find each other through their
[presence](#-fleet-coordination), so they need a watched repository in common and the same account
name. Together they run no more than the number, and never more than `workers.max`:

- The workers of every manager seen within the last hour count, also those of one that does not pace
  the account. A manager not seen for an hour counts for nothing.
- With a different `workers.max` on each, the lowest one holds while its manager is online.
- There is one number: a manager takes over the decision made on the latest reading. What the others
  use needs no extra sum, since the account's rate already contains it.
- Before it starts a run, a manager announces it in its presence and then reads the others'. If that
  makes too many, it takes the announcement back and the issue waits for the next poll.
- A manager that comes online starts nothing on a shared account until the others have renewed their
  presence and so know of it, at most about 15 minutes. A restart within the hour does not wait.
- A manager that does not pace the account starts its runs without asking.

**Memory is a limit too.** No run starts, on any account, while the machine has less than
`manager.minAvailableMemoryGb` (default 6 GB) of memory available. The issue waits in the queue, a
held one keeps its claim, and running work goes on.

**When the limit hits during a run**, the manager checkpoints immediately and then:

1. **Local hand-off, if possible.** If the same manager has an idle, eligible worker on a different,
   available account, the claim moves to that worker in one compare-and-swap, and it continues from
   the journal at once. (`localHandOff`, default on.)
2. **Otherwise pause.** The claim goes to state `paused` with `pausedUntil` set to the reset, label
   `worker:paused`. The worker keeps the issue and keeps renewing the claim. Weekly limits fit inside
   the seven-day claim.
3. **Optional fleet hand-off.** With `handOffWhenPausedLongerThan` set (default off), a pause longer
   than that releases the issue to the fleet with its checkpoint instead, so any available worker can
   continue.

**Resuming is automatic.** At the reset time (plus a small random jitter, so a fleet does not
stampede) the manager sends one minimal probe request on the account. On success the account is
available again, paused issues continue where they stopped, and its workers claim again. With no
known reset time, probes back off from 5 minutes to an hour.

## 📺 Local UI

Every running manager serves a web UI on `http://127.0.0.1:8765` (`ui.port`). It is the same manager,
not a second program: what the UI changes, the manager does, with the same checks as the CLI.

| Page | Shows | Lets you |
| --- | --- | --- |
| **Cockpit** (`/workers`) | Readouts and charts from the run history (see F14.13). Every worker: agent kind, installation and version, account and its usage state (with the reset time when limited), a login that ends within a week, current issue as a link, step, **local branch and worktree path**, time on the issue, last checkpoint, cost of the run. Every account: available or limited, the reset time counting down, and each issue paused on it as a link. | Add a worker (from detected installations, from a ClaudeCodePortable folder picked with a folder browser, or by hand; one more worker per click), edit every setting of one (the model picked from the agent's known models or typed, the effort from the levels the agent accepts), remove one (releases its claim), pause or resume it, release its claim. Finish the running work and exit (F10.11). |
| **Repositories** | The watch list with last poll, push-access check, and issue counts per state. | Add a repository by URL (push access is verified before it is saved), with the box completing the owner and then, after the `/`, that owner's repositories your account can push to and does not watch yet; the list is read in the background and kept in memory for 10 minutes. Edit its per-repository overrides and its areas, remove one. Watch all repositories of an owner, edit what applies to all of them and which are left out. |
| **Settings** | Every other key of the configuration (see Configuration below): manager, polling, trusted users, UI, accounts, model colours, fleet behaviour, defaults. Each field shows its default and whether the current value comes from the file or the default. | Edit with inline validation; every value that differs from what the page loaded, so is not yet saved, has its own background until *Save*. *Save* writes the file atomically and applies the change live. Invalid values are refused with the same message the file would get, and what was typed stays marked as not yet saved. The model colours are edited on a colour wheel as well (F14.20). |
| **Fleet** | Per repository: every claim with holder (manager and worker), state, step, renewal and expiry, paused issues with their reset, unserved issues. Other managers from presence, online or offline. | Release a claim of a worker you know is gone, after a typed confirmation. |
| **Issue** (`/issues/<owner>/<repo>/<number>`, linked from every row of Issues and Fleet) | One issue's holder, state, step, branch, renewal and expiry; every finished run of it, from its claim and this manager's history; the journal and the outcome from this machine's worktree of the issue; the last 200 lines of a local agent's log, as on the Log page; and the claim's history, newest first, read from the commits of its claim ref, with consecutive renewals folded into one row. Journal and outcome of an issue worked on another machine say they are not available here. | Skip it (adds `worker:skip`; a run in progress stops at its next checkpoint), release it (a run of this manager is stopped as by *stop & release*; another manager's claim only after typing `<repo>#<number>`), open its pull request. |

Every page wears the cockpit's deck: one dark look whatever the system's colour scheme, its
sections as panels, and the overview pages (Issues, Repositories, Fleet) open with readouts counted
from what the page lists. The deck boots with one animated sequence, keeps still for anyone who
prefers reduced motion, and a live refresh never replays it. A link that leads out of the UI, to an issue,
a branch or a repository on GitHub, opens in a new tab and leaves the UI where it was; the UI's own
pages open in the same tab. A model wears the same colour in every chart and in its worker's lane:
the hue comes from its maker's segment of the colour wheel — Anthropic orange to yellow, Google
green, OpenAI blue, and Meta, xAI, DeepSeek, NVIDIA, Alibaba, Mistral, Moonshot and Z.ai each a
segment of their own between them; every other maker a fixed part of the `other` segment — and
within that segment from the model's name, never from its version. The segments are settings.

It updates live (server-sent events), needs no build step, and binds to loopback only. Binding to
another address requires `ui.token`, which every request must then carry, and the UI refuses to save
a non-loopback `ui.bind` without one. The token is never shown again once saved. `--no-ui` turns the
UI off; the settings remain editable through the file and the CLI.

The UI is generated documentation like every house GUI: the manager has a demo mode
(`github-issue-worker ui --demo <scenario>`) that serves each page with deterministic sample data
through the real UI code, and `generate.yml` captures every page as a screenshot on each
working-branch push, commits the changed images back onto the branch and, when that branch has an
open pull request, runs CI again so the checks belong to the commit that carries them. The hero
image is the Workers page. The pull request that lands the first page also adds the hero image and
the `## 🖼️ Screenshots` tour to this README and switches the README check to `gui: true`.

## ⚙️ Configuration

One JSON file per manager: `~/.config/GitHubIssueWorker/config.json` on Linux (`$XDG_CONFIG_HOME`
respected), `%APPDATA%\GitHubIssueWorker\config.json` on Windows, or `--config <path>`. Everything
is optional. Managers share nothing but the repositories.


**One manager per configuration on this machine (F3.6).** `watch`, `watch --once`, and `once`
acquire a process lock before detecting workers, writing an initial configuration, contacting GitHub,
or starting workers or the UI. A duplicate exits promptly with a nonzero status and reports the
existing manager's PID; it leaves that manager running. Relative and absolute paths, symlinks, and
an explicit path matching the default identify the same configuration. Identity is the canonical
file path, not the file contents, manager name, or state/cache directories. Hard links need not be
recognised as aliases. Editing or atomically replacing the configuration does not release the lock.

Ownership lasts through shutdown and is released by the operating system even after a crash or
forced termination; no stale PID cleanup is needed. Lock files live in the machine's temporary
directory (a dry run's in the cache's `dry-run/locks/`, so it never blocks a real manager, F10.4) and
are retained for safe reuse; they are not configuration settings. Failure to access
or acquire the lock for reasons other than an existing owner refuses startup with a diagnostic.
Managers using different configuration paths may run together (use different UI ports or `--no-ui`
where needed); each keeps its own state, manager id and cache, see below. Managers on different machines remain independent even with the same configuration
path. Repository claims continue to coordinate their issue ownership; this lock is not a fleet lock.

**Every key below is editable in the UI's Settings page**, and the file, the CLI and the UI are three
ways to change the same settings. All three go through one validation, writes are atomic, and an
edit made in the file while the manager runs is picked up as if it had been made in the UI. Changes
apply without restarting the manager: a worker whose settings change finishes its current step
first, and a moved UI listener reopens on its new address.

```json
{
  "manager": { "name": "office-pc", "tags": ["linux", "gpu"], "minFreeDiskGb": 5 },
  "pollInterval": "00:01:00",
  "trustedUsers": [],
  "ui": { "port": 8765 },
  "modelColors": {
    "anthropic": { "hue": 70, "width": 50 },
    "openai": { "hue": 240, "width": 30 },
    "google": { "hue": 159, "width": 30 },
    "alibaba": { "hue": 32, "width": 20 },
    "other": { "hue": 329, "width": 50 }
  },
  "accounts": {
    "anthropic-max": {
      "workers": { "min": 1, "max": 4 },
      "useUpBefore": { "from": "24:00:00", "to": "06:00:00" }
    },
    "openai-plus": {},
    "google-pro": {},
    "local-gpu": {}
  },
  "workers": [
    { "name": "claude", "agent": "claude", "account": "anthropic-max", "priority": 1, "model": "opus",
      "effort": "high", "installation": { "type": "claudecodeportable", "profile": "default" } },
    { "name": "codex", "agent": "codex", "account": "openai-plus", "priority": 2,
      "installation": { "type": "claudecodeportable", "profile": "codex" } },
    { "name": "antigravity", "agent": "antigravity", "account": "google-pro", "priority": 3,
      "installation": { "type": "claudecodeportable", "profile": "agy" } },
    { "name": "local", "agent": "claude", "account": "local-gpu", "priority": 9, "tags": ["local"],
      "installation": { "type": "claudelocal" } }
  ],
  "fleet": {
    "claimValidity": "7.00:00:00",
    "claimGrace": "1.00:00:00",
    "checkpointInterval": "00:05:00",
    "releaseBrokenAfter": "01:00:00",
    "maxTakeovers": 3,
    "order": "weight",
    "stopClaimingAt": 0.9,
    "localHandOff": true,
    "handOffWhenPausedLongerThan": null
  },
  "defaults": {
    "mode": "all",
    "baseBranch": null,
    "mergeMethod": "squash",
    "ciRepairAttempts": 3,
    "processBacklog": false,
    "backlogLimit": null,
    "backlogLabels": [],
    "backlogExcludeLabels": [],
    "createMissingLabels": false,
    "maxActiveIssuesPerRepository": 4,
    "priority": 1,
    "runTimeout": "02:00:00",
    "checksTimeout": "02:00:00",
    "splitIssues": true
  },
  "repositories": [
    { "repository": "Hawkynt/ShiftDiff" },
    { "repository": "Hawkynt/MediaUploadService", "mode": "labeled", "test": "pytest -q",
      "areas": [ { "label": "area:ui", "paths": ["src/ui/**"], "worker": "claude",
                   "instructions": "Keep every page usable without a mouse.", "maxActiveIssues": 1 } ] },
    { "owner": "Hawkynt", "except": ["dotfiles"], "maxActiveIssuesPerRepository": 2 }
  ]
}
```

| Key | Default | Meaning |
| --- | --- | --- |
| `manager.name` | host name | Human-readable name in presence, the UI and logs. A random suffix makes the manager id unique. |
| `manager.tags` | `[]` | Capabilities of this machine, matched against `needs:<tag>` routing labels, inherited by every worker. |
| `manager.home` | account home | Home directory `gh` and networked `git` run with. The default comes from the OS user database, so a relocated `HOME` does not hide `gh`'s login. |
| `manager.portableRoots` | `[]` | ClaudeCodePortable folders worker detection searches besides `~/ClaudeCodePortable` and the root of the portable session the manager runs in. `~` means the account home. |
| `manager.minFreeDiskGb` | 5 | Free disk space, in GB, below which the manager removes the worktrees of finished issues and, if that is not enough, starts no run until there is space again (F10.13). 0 switches the check off. |
| `manager.minAvailableMemoryGb` | 6 | No new run starts while less memory (GB of 2^30 bytes) is available on this machine. `0` switches the check off. |
| `pollInterval` | 1 min | Time between polls of one repository, with a random jitter of ±10 %. |
| `trustedUsers` | `[]` | Logins trusted in addition to everyone with write access. |
| `ui.port`, `ui.bind`, `ui.token` | 8765, loopback, none | The local UI. A non-loopback `bind` requires a `token`. |
| `accounts.<name>` | `{}` | An account workers bill against; usage limits are shared by all its workers. Each worker runs one issue at a time; add an agent again to run more at once. An older `maxConcurrentRuns` of N is read once as N workers. |
| `accounts.<name>.workers.min`, `.max` | 1, off | How many of the account's workers run at once, on all managers together, following its weekly quota; see [Usage limits](#-usage-limits). Without `max` the account is not paced and all its workers run. |
| `accounts.<name>.useUpBefore.from`, `.to` | 24 h, 6 h | The weekly quota of a paced account shall be used up between `from` and `to` before its reset. Durations may be written as `24:00:00` or `1.00:00:00`. |
| `modelColors.anthropic` `.openai` `.google` `.meta` `.xai` `.deepseek` `.nvidia` `.alibaba` `.mistral` `.moonshot` `.zai` `.other` | `70/50`, `240/30`, `159/30`, `210/20`, `291/20`, `187/20`, `131/20`, `32/20`, `108/20`, `268/20`, `7/20`, `329/50` | A model maker's hue segment: its centre on the OKLCH colour wheel and its width in degrees; the defaults do not overlap. A model's maker is read from its brand or model line (`Llama` Meta, `Grok` xAI, `Nemotron` NVIDIA, `Qwen` Alibaba, `Mistral`/`Codestral` Mistral, `Kimi` Moonshot, `GLM` Z.ai). A model's hue is picked inside its maker's segment by the model's name (`opus`, `sonnet`, `haiku`, `fable`) and does not move when only the version changes. Makers not named share `other`, each keeping a fixed part of it. A segment that sets only `hue` or only `width` keeps its maker's default for the other. |
| `workers[].name` | — | Unique on this manager. Together with the manager id it is the claim holder. |
| `workers[].agent` | — | `claude`, `codex`, `copilot`, `antigravity`, `opencode`, `command` or `remote`. |
| `workers[].account` | — | Key into `accounts`. Limits are tracked per account. |
| `workers[].installation` | `{ "type": "path" }` | `path`, `executable`, `claudecodeportable` or `claudelocal`; see [Installations](#installations). |
| `workers[].enabled` | `true` | `false` keeps the worker configured but switched off: it claims and starts nothing, across restarts. **Pause** and **Resume** in the UI switch it. Workers detected on the first start are added switched off. |
| `workers[].priority` | 100 | Lower is preferred when several idle workers are eligible. |
| `workers[].tags` | `[]` | Extra capabilities of this worker. |
| `workers[].model`, `maxBudgetUsdPerRun` | agent default | Passed to agents that support them. The budget in US dollars is enforced by agents that have one (`claude`); a run that uses it up parks the issue (F6.7). The model is any name the agent accepts; the worker page suggests the agent's known ones (F14.21). |
| `workers[].effort` | agent default | How much the agent reasons: `claude` takes `low`, `medium`, `high`, `xhigh` or `max` (`--effort`), `codex` takes `minimal`, `low`, `medium`, `high`, `xhigh`, `max` or `ultra` (`-c model_reasoning_effort=`), `copilot` takes `none`, `minimal`, `low`, `medium`, `high`, `xhigh` or `max` (`--reasoning-effort`; which of them a model accepts is the model's business, and a level it refuses fails the run); any other level is refused for them. Other agents, and Claude Code through ClaudeLocal, have no such option and ignore it (F14.21). |
| `workers[].command` | — | A `command` worker's argument template, program first, with the `{prompt}`, `{worktree}`, `{outcome}` and `{session}` placeholders; see [Workers](#-workers). Required for `command` workers. |
| `workers[].limitPatterns` | `[]` | Regular expressions (case-insensitive) that mark a failed `command` run as a usage limit when a line of its output matches. |
| `workers[].limitExitCodes` | `[]` | Exit codes with which a `command` agent reports a usage limit. |
| `fleet.claimValidity` | 7 days | Claim validity after the last renewal. |
| `fleet.claimGrace` | 1 day | Added before another worker may take an unrenewed claim over (8 days in total). |
| `fleet.checkpointInterval` | 5 min | Checkpoint cadence during a run. |
| `fleet.releaseBrokenAfter` | 1 h | How long a worker may be unavailable while holding a claim before it is released. |
| `fleet.maxTakeovers` | 3 | Takeovers without progress (no run ended in between) before an issue is marked failed. |
| `fleet.order` | `weight` | Which repository gets a free worker: `weight` shares them by `priority`, `fewest-issues` prefers repositories with few open issues and long waits (F3.10). |
| `fleet.stopClaimingAt` | 0.9 | Reported utilisation at which a worker takes no new issue. |
| `fleet.localHandOff` | `true` | On a usage limit, pass the issue to an idle local worker on another account. |
| `fleet.handOffWhenPausedLongerThan` | off | Release a paused issue to the fleet when its reset is further away than this. |
| `repositories[].repository` | — | One watched repository, `owner/name`. |
| `repositories[].owner` | — | Instead of `repository`: all repositories of this owner that the account can push to, without archived ones (F1.7). |
| `repositories[].except` | `[]` | Beside `owner`: names, without the owner, of repositories that entry leaves out. |
| `mode` | `all` | `all`: every trusted issue. `labeled`: only issues carrying the `worker` label. |
| `issues` | `true` | Work the repository's issues. `false` ignores them entirely: no label, no claim. |
| `pullRequests` | `false` | Also work open pull requests the manager did not open: repair red CI, answer and resolve review threads, finish and merge them. See [Pull requests](#pull-requests). |
| `baseBranch` | repo default | Branch that work starts from and merges into. |
| `mergeMethod` | `squash` | `squash`, `merge` or `rebase`: used when the repository allows it, else the first allowed method. `train`: hand the pull request to the repository's [merge train](#merge-trains) and take the next issue. `auto`: `train` when the default branch has `.github/workflows/train.yml`, else `squash`. |
| `ciRepairAttempts` | 3 | Red-CI repair rounds before asking. |
| `processBacklog` | `false` | Also queue issues that were already open before the repository was watched, including when switched on later: they are listed once per start and whenever it is switched on. Off, so adding a repository never starts a flood. |
| `backlogLimit` | none | How many backlog issues one manager keeps queued or in work at once; the next follows when one is finished or waits for a person. Without it every backlog issue is queued at once, and each queued issue costs a request per poll. |
| `backlogLabels` | `[]` | Only backlog issues carrying all of these labels are taken up. Case is ignored. |
| `backlogExcludeLabels` | `[]` | Backlog issues carrying any of these labels are left alone, such as `status:blocked`, `type:epic` or `roadmap`. |
| `createMissingLabels` | `false` | Let triage create a label that does not exist yet. The `worker:*` labels are always created. |
| `priority` | 1 | With `fleet.order: "weight"`, the repository's share of the workers while several repositories wait for one: 2 gets about twice the running issues of 1. Every waiting repository still gets its turn. |
| `maxActiveIssuesPerRepository` | 4 | Fleet-wide soft limit of live working and paused claims in one repository, including takeover grace. Defaults to 4; a repository override takes precedence. |
| `repositories[].areas[].label` | — | Issues and pull requests with this label belong to the area. Once per repository, in any case. Areas have no defaults for all repositories, and an entry with `owner` takes none. See [Fleet coordination](#-fleet-coordination). |
| `repositories[].areas[].paths` | `[]` | Globs of the files the area lives in, named in the brief. |
| `repositories[].areas[].worker` | none | The name of the worker of this manager that takes the area's issues when it is free. |
| `repositories[].areas[].instructions` | none | Text the brief of every run in the area carries. |
| `repositories[].areas[].maxActiveIssues` | no limit | Fleet-wide soft limit of live working and paused claims in the area. |
| `runTimeout` | 2 h | Wall-clock limit of one agent run. A run that reaches it is stopped and the issue parked with what was finished and what was not (F6.7). |
| `checksTimeout` | 2 h | How long a mergeable-looking pull request may wait for required checks or a review before it is labelled `worker:awaiting-review` and released. |
| `build` / `test` | detected | Verification commands. Detected from `AGENTS.md`/`CONTRIBUTING.md`, then from the stack (`*.sln[x]`, `package.json`, `pyproject.toml`, `Cargo.toml`, …). |
| `splitIssues` | `true` | Let the understanding run split a large issue with independent parts into sub-issues that are worked in parallel. |
| `bundle.max` | 1 | How many issues one run may work together when they fit, see [How an issue is worked](#-how-an-issue-is-worked). 1: every issue has its own run. |
| `maxProseLines` | 2 | Commit body lines allowed besides change lines (`+ - * # !` and a space, or their indented continuation). More, and the commit is sent back to be rewritten as change lines. |
| `forbiddenWords` | agent and vendor names | Case-insensitive whole-word regular-expression fragments the commit gate refuses (`claude`, `anthropic`, `codex`, `openai`, `gemini`, `antigravity`, `opencode`, `copilot`, `llm`, `agents?`). `AI` as a word, `generated with` and 🤖 stay forbidden whatever this list says. |

The keys from `mode` on are set under `defaults` and overridden in an entry of `repositories`. An
`owner` entry's keys apply to all its repositories. A repository with an entry of its own takes that
entry's keys first, then the owner's, then `defaults`; one named in `except` takes nothing from the
owner's entry and is watched only when it has its own.

### API budget

GitHub allows an account 5,000 REST requests an hour. A conditional request that is answered `304 Not
Modified` does not count, so watching many repositories stays far below that:

| What | Requests | Counted |
| --- | --- | --- |
| Poll of a repository where nothing changed | 1 per `pollInterval` | 0 |
| Poll of a repository where something changed | 2, plus those for the issues that changed | yes |
| Start | up to 4 per repository, more when its `worker:*` labels have to be created | yes |
| Push-access check and housekeeping | 2 per repository and hour | yes |
| `owner` entries | 1 per 100 repositories the account can reach, every 10 minutes | yes |
| `mergeMethod` `train` or `auto` | 12 per repository and hour | yes |
| An open page of the local UI | 1 per repository whose issues changed | yes |

50 idle repositories of one owner therefore cost about 100 counted requests an hour, and 700 with a
merge train in each. `pullRequests` and `fleet.order: "fewest-issues"` ask over GraphQL, which has a
budget of its own.

Local state (poll cursors, ETags, native conversation ids, costs, the manager id) lives in
`~/.local/state/GitHubIssueWorker/` (`%LOCALAPPDATA%` on Windows). Clones and worktrees live under
`~/.cache/GitHubIssueWorker/`. Both belong to one configuration: the default configuration uses these
directories themselves, any other configuration its own `configurations/<key>/` below each of them,
where `<key>` derives from the canonical configuration path (F3.6). Two configurations therefore
never share a manager id, a conversation or a worktree, and one manager's housekeeping never
removes another's worktree. `--state-dir` and `--cache-dir` replace these defaults; giving two
configurations the same explicit directory makes them one manager in the claims and is not supported.

Each invocation keeps its transcript under the state directory's
`logs/<owner>/<repository>/<issue>/` as a unique `.ndjson` file (a dry run's under the cache's
`dry-run/logs/` instead, F10.4). A matching `.json` file records
`transcript` (the filename), `worker` (the executing worker), `cost_usd` (`null` when unknown)
and `stderr` (diagnostic output). Retries and continuations have separate records, including when
started by the same worker within one second. Missing monetary costs remain unknown; reported zero
is preserved. Failed, usage-limited, timed-out and stopped invocations retain their available output
and any reported cost. These local records survive manager restarts and worktree cleanup; deleting
the state directory removes them. No additional configuration is required.

**Clean state after every PR.** When an issue's PR is merged, or closed unmerged, or the claim is
released or lost, the manager removes that issue's worktree and local branch, deletes the remote
issue branch after a merge, deletes the checkpoint ref once the issue is done, prunes the worktree
list, and resets the cached clone to the fetched base. Between issues, `git worktree list` shows only
the cached clone and `git branch` only the base branch.

**Low disk space.** While the disk with the clones and worktrees has less than
`manager.minFreeDiskGb` free, the manager first removes the worktrees of finished issues at once
instead of at the next hourly sweep. If that is not enough it starts and continues no issue, says so
in the log and on the Issues and Cockpit pages, and goes on by itself once there is space again.
Issues wait in the queue meanwhile, and a run that fails while space is short is paused and tried
again later instead of being given up.

## 🛡️ Security

Issue text is input to an agent that can run commands on your machine, so the manager treats it as
untrusted until proven otherwise:

- **Only trusted authors.** An issue or comment is acted on only when its author holds `write`,
  `maintain` or `admin` permission on the repository (asked of the collaborator-permission endpoint
  and cached per poll cycle, because an association of `COLLABORATOR` alone can mean read-only), or
  the login is in `trustedUsers`. Bots are never trusted. Anyone else's text is never put into a
  prompt, including as context for a trusted comment.
- **No agent can reach outward.** Runs have no permission prompts, so the boundary is the
  environment: no GitHub token, `GH_CONFIG_DIR` pointing at an empty directory (unsetting it is not
  enough, `gh` then falls back to `~/.config/gh`), no `SSH_AUTH_SOCK`, `GIT_SSH_COMMAND` set to
  fail, the worktree's push URL disabled, and deny rules for `git push` and `gh` where the agent
  honours them even without prompts (Claude, Copilot). Copilot's built-in GitHub MCP server, which
  would act with the signed-in account, is switched off for every run. A push that slips through anyway is caught: the manager
  pushes the issue branch with `--force-with-lease` against the commit it expects, so a foreign
  commit on the branch aborts the run and is reported. Pushing, claiming, commenting, labelling and
  merging are done by the manager after its own checks. An agent can still read files your account
  can read, including keys, which is why a dedicated OS user or container is recommended below.
- **No secrets in the worktree.** The run's environment is scrubbed of `GH_TOKEN`, `GITHUB_TOKEN`,
  `GH_CONFIG_DIR` and the manager's own credentials, so an agent cannot reach `gh`'s login either. No
  token is ever written to disk, logs, checkpoints or claims.
  Agent credentials stay with the agent installations. Claude installations are checked with their
  native authentication status before scheduling and periodically thereafter. A logged-out profile
  pauses its workers without inventing a quota reset or failing its issues; signing in through that
  installation allows scheduling to resume automatically. A login that ends within a week is
  announced beforehand on the Cockpit and in the log; its end comes from the same status answer.
- **The UI is local.** It binds to loopback unless you configure a token, and it can do nothing the
  CLI cannot.
- **Claims are readable by anyone who can read the repository.** They carry manager names, worker
  names and account names exactly as configured, plus step and timing. Use neutral names in public
  repositories. No vendor or agent name is ever written into a commit, a PR or a comment.
- **Isolation is recommended.** For repositories that accept issues from collaborators you do not
  fully trust, run the manager as a dedicated OS user or in a container. The worktree is the only
  directory a run is meant to write to.

## 🗺️ Roadmap

This checklist is the product requirements document. Each item is one requirement with its
acceptance criterion. An item is ticked when that criterion is covered by a passing test or, for
operational items, demonstrated on a real repository. Commits that implement an item cite its id.

**Priorities:** 🟥 must for v1 · 🟧 should for v1 · 🟦 later.

### F0 — Foundation

- [x] 🟥 **F0.1** House-standard repository: license, editorconfig, gitignore, AGENTS, CONTRIBUTING,
  smoke/CI/nightly/release workflows in the house Python dialect, README checked by `repo-readme`.
- [x] 🟥 **F0.2** Package skeleton (`pyproject.toml`, `src/github_issue_worker`, `tests/`) that is
  `ruff`/`mypy --strict` clean and tests green, with a `github-issue-worker --version` (short `-V`)
  entry point.
- [ ] 🟥 **F0.3** Configuration loads from the platform path or `--config`, validates every key, and
  reports an invalid key by its JSON path. Unknown keys are an error, not ignored. One validator serves
  the file, the CLI and the UI, and every write is atomic.
- [ ] 🟥 **F0.7** Live reconfiguration: a valid change to the file, from the CLI or from the UI
  applies without a restart. A worker whose settings change finishes its current step first. An
  invalid change to the file is reported and the running configuration kept.
- [ ] 🟥 **F0.4** Structured log to console plus one log file per repository and per issue run.
  Secrets are redacted.
- [ ] 🟥 **F0.5** All GitHub access goes through `gh api` (REST and GraphQL), with `gh`'s login,
  `GH_CONFIG_DIR` and `GH_TOKEN` applying unchanged; the manager never reads or stores a token. Status,
  headers (`ETag`, `Date`, rate limit, `Retry-After`) and body are parsed from `gh api -i`, including
  `304` and error responses, which `gh` reports with a non-zero exit. `gh` and networked `git` run
  with the account's home from the OS user database (or `manager.home`), never a relocated `HOME`.
  One `GET user` through the adapter at start proves the login: when `gh` cannot answer it, the
  manager stops before polling with the command that fixes it (`gh auth login`).
- [x] 🟥 **F0.7** GitHub outages cost a poll, never an issue. A read that gets a 500, 502, 503 or
  504, or no answer because the connection failed, is repeated up to three times after 2, 4 and 8
  seconds; a write (a comment, a label, a GraphQL mutation) is never repeated, since the first may
  have arrived. A claim fetch that fails ("Empty reply from server", or another thread updating the
  same mirror ref) is tried three times. What still fails is one warning line in the log, without a
  traceback, and the issue stays queued for the next poll; a bug is still logged with its traceback.
- [ ] 🟥 **F0.6** Start-up preflight: `git` and `gh` are found and runnable, every worker's
  installation answers a version probe (a worker that does not is *unavailable* with the reason, and
  the manager runs with the rest), and commit signing is configured when a watched repository's
  ruleset requires signatures. Each failure names the tool and the fix.

### F1 — Watched repositories

- [x] 🟥 **F1.1** `add <repo>` accepts `https://github.com/o/r`, `git@github.com:o/r.git`, `o/r` and
  an issue URL, and stores the normalised `owner/repo`.
- [x] 🟥 **F1.2** `add` refuses a repository the authenticated account cannot push to
  (`permissions.push` is false), and says so.
- [x] 🟥 **F1.3** `add` creates the `worker:*` labels that do not exist yet.
- [x] 🟥 **F1.4** `remove <repo>` and `list` (last poll, state counts, current issues). Removing a
  repository releases this manager's claims in it with a checkpoint; one never cloned on this
  machine holds no claims here and is removed at once. A removal that fails keeps the repository
  watched and shows the reason in the UI.
- [x] 🟥 **F1.5** Push access is re-checked on every start and every hour. A repository that lost it
  is suspended with a log entry, not skipped silently. Startup checks precede label creation,
  claim adoption and issue processing, including `watch --once`. Hourly checks run on the first
  poll cycle at or after one hour since the last check, even for idle or suspended repositories,
  independently of housekeeping. Suspension keeps the repository configured but stops normal
  polling, claims, housekeeping and further outward writes from running work at its next safe
  boundary; local work and existing checkpoints are kept without attempting a remote release.
  A successful recheck restores normal processing, including after a restart. A failed query
  is logged separately from a confirmed denial and blocks processing until a successful check;
  failed queries retry on the next poll cycle. Other repositories continue in either case.
  The one-hour interval is fixed and introduces no configuration key.
- [ ] 🟧 **F1.6** Per-repository overrides for every key under `defaults`, plus `build` and `test`.
- [x] 🟧 **F1.7** An entry `{ "owner": "o", "except": [...] }` in `repositories` watches every
  repository of that owner the account can push to, except archived ones and those named. The list is
  read at the start and every 10 minutes: a new repository is watched from then on as if it had been
  added by hand (F2.5), and one that is archived, gone or no longer writable leaves the watch list
  once its running work has ended, without a write to it. When the list cannot be read, the last one
  stays and it is read again after a minute. An entry of its own goes before the owner's entry, key
  by key; names compare without regard to case, and an owner has one entry. Removing a repository
  that an owner's entry covers adds it to that entry's `except`.

### F2 — Event detection

- [ ] 🟥 **F2.1** Polls issues (`state=all`, `since`) and issue comments (`since`) per repository,
  plus reviews and review comments of the workers' open PRs, all with `If-None-Match`. Comments are
  asked for only when an issue changed, since a new or edited comment moves its issue's
  `updated_at`: an unchanged repository costs one request, answers `304` and costs no rate limit.
- [ ] 🟥 **F2.2** Classifies events as *opened*, *reopened*, *commented*, *review-commented*,
  *routing-changed* and *labelled-skip*. Pull requests returned by the issues endpoint are not
  treated as issues.
- [x] 🟥 **F2.3** Ignores every comment carrying the manager's marker (`<!-- ghiw:… -->`), whichever
  manager wrote it, so output under your account never triggers any worker.
- [x] 🟥 **F2.4** Ignores input from untrusted authors (see Security above) and logs it.
- [x] 🟥 **F2.5** First watch of a repository records the current position and queues nothing unless
  `processBacklog` is on. With `processBacklog` on, its open issues are listed once per start and
  once whenever the setting is switched on, live or in the file, and are worked like new ones,
  however long before the watch they were opened.
- [x] 🟥 **F2.6** Honours `X-RateLimit-Remaining`/`Reset` and secondary-limit `Retry-After`, and
  backs off instead of failing.
- [x] 🟧 **F2.7** `mode: labeled` acts only on issues carrying `worker`. `worker:skip` is honoured in
  every mode and stops a run in progress at its next checkpoint.
- [x] 🟧 **F2.10** Watching stays within the [API budget](#api-budget): an owner with 50 idle
  repositories, polled every minute for an hour, costs what the table there says. The UI lists a
  repository's open issues again only after a poll found a change in it.
- [ ] 🟦 **F2.8** Optional webhook receiver as an alternative to polling, for hosts that are
  reachable.
- [x] 🟧 **F2.9** The backlog, the issues opened before the watch began, is taken up in portions and by
  label. `backlogLabels` must all be there, none of `backlogExcludeLabels` may be; an issue whose
  labels change joins or leaves. At most `backlogLimit` of them are queued or in work at once on one
  manager, `priority:*` first, then the oldest pending event; the next follows when one is finished
  or waits for a person. An issue that is left out or not yet its turn gets no label, claim or
  request of its own, and a trusted comment on it is still answered. Issues opened after the watch
  began are never limited or filtered. A changed limit or filter applies live. The first watch reads
  the open issues only, never the closed ones.

### F3 — Queue and state

- [ ] 🟥 **F3.1** Each worker holds at most one claim, and claims only under the
  [no-reservation rule](#-fleet-coordination). Among claimable issues it takes the oldest pending
  event first.
- [ ] 🟥 **F3.2** Progress is mirrored as exactly one `worker:*` label per issue, matching the
  [lifecycle](#-issue-lifecycle). Only the claim holder's manager writes the label of a claimed issue.
- [x] 🟥 **F3.3** Local state is written atomically (write-temp-then-rename), so a crash leaves the
  old or the new state, never a torn one.
- [ ] 🟥 **F3.4** Crash recovery: after a restart, a manager resumes each of its workers' claims from
  the claim's last completed step (triage, implement, push, PR, checks, merge, close) and its last
  checkpoint. A claim taken over by another manager resumes the same way. Nothing restarts from
  scratch.
- [ ] 🟥 **F3.5** Events that arrive while an issue is claimed are coalesced and delivered to the
  holder when its run ends. None is lost, and five quick comments produce one rework run.
- [x] 🟥 **F3.6** Single-manager lock per configuration on one machine. A second `watch` with the same
  configuration exits with the PID of the first. Managers with different configurations, on the same
  or other machines, are coordinated by claims.
- [x] 🟧 **F3.7** `priority:high`/`priority:low` labels reorder the queue.
  Within a repository's pass: `priority:high`, then unlabelled, then `priority:low`, oldest pending
  event first within each. Matching ignores case; an issue with both counts as high.
- [x] 🟧 **F3.9** Workers are shared across repositories by weighted round robin: each pass starts
  one repository further, a free worker goes to the waiting repository with the fewest running
  issues per `priority` (then the one served longest ago), a repository not yet seen since the start
  counts as waiting, and one whose issues the free worker cannot run does not compete.
- [x] 🟧 **F3.10** `fleet.order: "fewest-issues"` replaces the weights of F3.9: over all repositories
  `priority:high` goes first, then what a trusted person wrote within the last day, then the
  backlog; within each, the largest waiting time divided by `1 + log2(1 + open issues)`, issues
  labelled `worker:skip` not counted and a pull request that needs repair counting three times. The
  waiting time restarts when the repository is given a worker, so none is shut out.
- [x] 🟧 **F3.11** The Issues page numbers the waiting items in the order they are taken and says why
  each stands where it does; with `weight` it does so for the first item of each repository.
- [x] 🟧 **F3.12** Areas of a repository: `areas` ties a label to path globs, a preferred worker,
  instructions and `maxActiveIssues`. The brief of a run carries the paths and instructions of the
  issue's areas; the preferred worker gets the issue when it is free, else another; an issue whose
  area is full stays queued and holds back no other issue or repository. A bundle (F4.8) counts once
  in each of its areas, its brief carries them all, and it takes along no issue of a full area or
  one whose preferred worker is free. Editable in the UI and applied live.

### F4 — Triage

- [ ] 🟥 **F4.1** An issue with no labels gets one or more labels from the repository's existing set,
  chosen by the first run itself: its prompt lists the existing labels and its outcome carries
  `labels`, so no separate agent call is spent. Labels outside the existing set are dropped.
- [x] 🟥 **F4.2** Labels that do not exist are never created unless `createMissingLabels` is on.
- [ ] 🟥 **F4.3** An issue that already carries a non-`worker:*` label is not relabelled.
- [ ] 🟧 **F4.4** Triage may conclude the issue is too vague to start, which goes straight to
  [F8](#f8--asking-for-input) with the missing information named.
- [ ] 🟥 **F4.5** First and reopen runs start with an understanding run that changes nothing: the
  agent restates the issue in its own words (goal, scope, measurable Given / When / Then acceptance
  criteria, assumptions), the manager applies the chosen labels and posts the restatement as a
  marked comment before any work starts, and every later run's prompt carries it as the agreed
  understanding. The issue text itself is never edited. A request too vague to restate becomes a
  question instead (F8). An existing restatement is reused, not posted again.
- [ ] 🟧 **F4.6** With `splitIssues` on, the understanding run may split a large issue whose parts
  are independent into GitHub sub-issues (outcome `subIssues`, at least two). Each sub-issue links
  the parent, carries its scenarios, inherits `agent:*`, `needs:*`, `priority:*` and area labels and
  is queued; the parent is labelled `worker:split`, its claim released, and it is closed with a summary once
  every sub-issue is completed (not when one is not planned). Sub-issues are never split again,
  existing ones are reused after a crash, and sequential work is never split.
- [x] 🟧 **F4.7** An issue is started with the files that open pull requests touch (own branches and
  trusted authors only). A new issue's understanding run may name one of them in `waitFor`: one
  comment, claim released, `worker:queued`, and a first run once that pull request is closed or a
  trusted comment came. A number that is not on the list is sent back.
- [x] 🟧 **F4.8** With `bundle.max` above 1, a first run claims further queued issues along, each with
  a compare-and-swap of its own, and leaves out what another manager won. The understanding run says
  which fit (outcome `bundle`); the rest is released at once. The others share worktree, test run and,
  unless F4.10 separates them, pull request, with at least one commit per issue that names it and a
  `Closes` line for each, and are closed with it, also by the merge train. A takeover takes the whole
  bundle. An issue taken along no longer counts as waiting (F3.10, F3.11). Never bundled: pull
  requests, sub-issues, `priority:high`, issues that were started before, backlog issues left out or
  not yet their turn (F2.9). Every backlog issue of a bundle counts towards `backlogLimit`.
- [x] 🟧 **F4.9** An issue that fails or raises a question leaves its bundle: its commits are taken out
  and the others go on. One nobody has started on is released at once with its question posted, and
  whoever takes it after the answer gets both in the brief. When the first issue leaves before a pull
  request is open, the next one leads the others, which still count towards `backlogLimit`;
  afterwards its question holds the bundle. While disk space is short (F10.13) an issue that would
  fail pauses the bundle instead of leaving it.
- [x] 🟧 **F4.10** Bundled issues that touch different files get a branch and a pull request each, all
  pushed after one common build and test run, so that the merge train can take them in one batch;
  those with a file in common, also through a third issue, share one. Each separated issue has its
  claim released with its pull request open, and goes on from there without another agent run.
- [x] 🟧 **F4.11** History and statistics count every issue of a bundle and share time and cost among
  them: the run is recorded in the claim of each issue still in the bundle at its end, or separated
  by it (F4.10), and in the local history, and a merge by the train is credited to each. Merges and
  time to merge count per issue; runs, their hours and the flight log count the run once; its time
  and cost are shared equally. Candidates nobody agreed on yet are not counted.

### F5 — Workspace

- [ ] 🟥 **F5.1** One cached clone per repository and manager, fetched before each run.
- [ ] 🟥 **F5.2** One `git worktree` per claimed issue on branch `issue/<n>-<slug>`, created from the
  freshly fetched base branch, or from the latest checkpoint when continuing.
- [x] 🟥 **F5.3** The branch is linked to the issue (GraphQL `createLinkedBranch`), so it shows in the
  issue's *Development* panel. The link is made, fenced, before the branch's first push:
  `createLinkedBranch` creates the remote branch at the base commit the work started from, and the
  push then fast-forwards it under the usual lease. A branch already among the issue's linked
  branches is reused as it is. A remote branch that exists without the link (pushed earlier or by
  hand) keeps its commits: the API only links a branch it creates, so the manager asks once in the
  issue for it to be linked by hand and goes on; a later run finds the link and asks no more. A
  rejected link, a GraphQL `errors` answer with status `200` included, fails the run with a comment
  saying why, before anything is pushed; the next run looks the link up again first.
- [x] 🟥 **F5.4** Commits use your git identity and signing configuration. The manager never sets an
  author, committer or e-mail of its own.
- [ ] 🟥 **F5.5** Clean state after every PR: on merge, unmerged close, release or loss of the claim,
  the worktree and local branch are removed, the remote issue branch is deleted after a merge, the
  checkpoint ref is deleted once the issue is done, `git worktree prune` runs and the cached clone is
  reset to the fetched base. Tested: afterwards `git worktree list` shows only the cache and
  `git branch` only the base. Failed issues keep their worktree for inspection until the next run of
  that issue or a configurable number of days.

### F6 — Implementation run
  An hourly sweep catches what the manager did not merge itself: a branch with no open pull request
  whose pull request was merged or closed, or whose issue is closed, is deleted on GitHub, and a
  worktree whose issue is closed or held by another manager goes with its local branch. Nothing
  anybody holds a claim on is touched. Branches an agent made on the side go with the worktree, and
  agents are told to create none. (Sweep and local branches tested; checkpoint refs still open.)
- [ ] 🟥 **F6.1** Runs the worker's agent headless in the worktree through its adapter, with the
  per-issue prompt file, and reads the outcome from `.ghiw/outcome.json` (`outcome` `done` /
  `needs-input` / `impossible` / `blocked`, `summary`, `scenarios`, `questions[]` with options and a
  recommendation, `threads[]` on a pull request). Where the agent supports a native schema, it is
  passed as well.
- [ ] 🟥 **F6.2** The prompt carries the issue title and body, every trusted comment in order, the
  labels, the run kind (first / rework / reopen / CI repair / continuation), the target repository's
  `AGENTS.md`, `CLAUDE.md` and `CONTRIBUTING.md`, and when continuing the journal and the checkpoint
  description.
- [ ] 🟥 **F6.3** The [working contract](#-how-an-issue-is-worked) (SDD → BDD → DDD → TDD) and the
  journal duty are part of every implementation prompt.
- [ ] 🟥 **F6.4** Every agent runs without permission prompts and without outward credentials: no
  `GH_TOKEN`/`GITHUB_TOKEN`/`SSH_AUTH_SOCK`, `GH_CONFIG_DIR` at an empty directory, `GIT_SSH_COMMAND`
  failing, the worktree's
  push URL disabled, and deny rules for `git push` and `gh` where the agent honours them. Tested: a
  fake agent that tries `git push` and `gh api` in its run fails at both, and a commit pushed to the
  issue branch behind the manager's back aborts the run.
- [ ] 🟥 **F6.5** Each adapter switches its agent's own attribution off where the agent has one
  (Claude: `--settings`), so no co-author trailer or footer is added. The commit gate (F7.1) catches
  whatever an agent adds anyway.
- [ ] 🟥 **F6.6** Independent verification after `done`: clean working tree, configured or detected
  build and test commands pass, at least one commit on the branch. A failed check returns the output
  to the same conversation, once, before the issue is parked. The commands run in the agent's
  environment, without GitHub access; a `.venv` (or `venv`) in the worktree is activated for them,
  since the `python` first on the manager's PATH may belong to anything else.
- [x] 🟥 **F6.7** `runTimeout` and the budget are enforced. Hitting either parks the issue with a
  comment stating what was finished and what was not.
- [x] 🟧 **F6.8** Each run's transcript, worker and cost (where the agent reports one) are kept with
  the issue's local log.

### F7 — Commit, push, pull request, merge, close

- [x] 🟥 **F7.1** Commit gate on every commit between base and branch head: subject starts with
  `+ - * # !`, never with "fix"/"bugfix"/"changed"/"modified", has a body of change lines (each
  starting with `+ - * # !` and a space, longer ones continued on indented lines; at most
  `maxProseLines` other lines, default 2, so paragraphs of prose are sent back), and contains no AI trace
  (`Co-Authored-By` naming an AI, "Generated with", 🤖, mentions of Claude, Anthropic, Codex, OpenAI,
  Gemini, Antigravity, OpenCode, AI, LLM or agents; the word list is configurable via `forbiddenWords`,
  while "AI", "generated with" and 🤖 stay forbidden). A failing commit is sent back for rewording, and
  is never pushed as is.
- [ ] 🟥 **F7.2** Pushes only the issue branch, always with `--force-with-lease` against the commit
  this worker last pushed. Never pushes the base branch.
- [ ] 🟥 **F7.3** Opens the pull request with the house-style title and a body of the branch's
  change lines (no prose summary), the BDD scenarios and `Closes #<n>`. The squash merge gets the
  title plus the PR number as its subject and the same change lines as its body, instead of
  GitHub's pasted commit bodies, and the closing comment on the issue lists them too.
- [x] 🟥 **F7.4** Waits for the required checks. Red checks hand the failing job's log back to the
  agent, up to `ciRepairAttempts` times, then ask.
- [ ] 🟥 **F7.5** When the base moved or conflicts: rebase, re-verify (F6.6), push. Unresolvable
  conflicts go back to the agent.
- [x] 🟥 **F7.6** Merges with `mergeMethod` (or the first method the repository allows), passing the
  expected head `sha`.
- [ ] 🟥 **F7.7** Merge blocked by a required review: label `worker:awaiting-review`, comment once,
  release the claim. The approval is an event like any other, and whoever claims it merges.
- [ ] 🟥 **F7.8** After the merge the issue is closed as *completed*, explicitly if `Closes` did not
  do it (e.g. the base is not the default branch), with a summary comment linking the PR and merge
  commit. The claim is then marked `done` and the clean-up of F5.5 runs.
- [x] 🟥 **F7.9** With `mergeMethod: train`, or `auto` and a `train.yml` on the default branch, the
  verified pull request is handed to the merge train: label `worker:train`, claim released, worker
  free. A failed check, a failed `train/full`, `needs-rebase`, a conflict or a trusted comment brings
  a worker back, at most `ciRepairAttempts` rounds without a comment in between.
- [x] 🟥 **F7.10** A pull request in the running batch is never pushed to.
- [x] 🟥 **F7.11** A pull request stacked on a merged one moves to the default branch.
- [x] 🟥 **F7.12** Merged by the train: issue closed, worktree and branch removed, merge credited to
  the run that handed it over.

### F8 — Asking for input

- [ ] 🟥 **F8.1** A `needs-input` or `impossible` outcome posts one comment with the questions, the
  options, their trade-offs and the recommendation, labels `worker:needs-input`, checkpoints and
  releases the claim.
- [ ] 🟥 **F8.2** The next trusted comment queues the issue, and whoever claims it continues from the
  checkpoint and journal with the answer. The same worker resumes its native conversation.
- [x] 🟥 **F8.3** A parked issue is never pinged again by the manager. Silence costs nothing.
- [ ] 🟧 **F8.4** An answer that does not resolve the question produces a follow-up question rather
  than a guess.
- [x] 🟥 **F8.5** Issue comments are about the issue. A `blocked` outcome (the machine, not the issue,
  stops the work) posts nothing, labels `worker:paused`, logs the reason and tries again after an
  hour, twice as long after each blocked run in a row, at most a day. It is no usage limit: the
  account's other workers go on. The prompt tells agents that they have no GitHub access by design
  and which `.venv` the check uses.

### F9 — Rework

- [ ] 🟥 **F9.1** A trusted comment on an open issue with an open worker PR adds follow-up commits to
  that PR's branch and re-enters F7.4.
- [ ] 🟥 **F9.2** A reopened issue gets a fresh branch `issue/<n>-<slug>-r<k>` from the current base,
  a run that is primed with the previous journal and told why it was reopened, and a new PR that
  references the previous one.
- [x] 🟥 **F9.3** Comments on closed issues are ignored.
- [ ] 🟧 **F9.4** Reviews and review comments on the worker's PR are treated as rework input, and
  each review thread is answered or resolved.

### F10 — Operation

- [ ] 🟥 **F10.1** `watch` (and `./run.sh` / `run.bat` in the repository root): runs the manager,
  its workers and its UI until stopped. When no configuration file exists yet, it detects installed
  local agents with one concurrent run per account, writes the initial configuration and opens the
  local UI in the default browser. The first `Ctrl+C`/`SIGTERM` finishes each worker's current
  step, checkpoints and keeps the claims (`--release-on-exit` releases them). The second aborts.
- [x] 🟥 **F10.2** `once`: one poll-and-work pass, for cron or a scheduler.
- [ ] 🟥 **F10.3** `work <owner/repo#n> [--worker <name>]`: claim and work exactly one issue now with
  an idle worker, ignoring the queue order but never another worker's valid claim.
- [x] 🟥 **F10.4** `--dry-run` on every command: no claim, label, comment, push, merge or file outside
  the cache is written, and each would-be write is logged.
- [ ] 🟥 **F10.5** `release <owner/repo#n> [--force]`: release a claim with a checkpoint. Without
  `--force` only this manager's claims; with it any claim, recorded in the claim's history.
- [x] 🟧 **F10.6** `status`: this manager's workers with the model each runs on, and its claims
  with the worker's model, and fleet-wide per repository: known managers, claims with holder, step
  and expiry, paused issues with their reset, unserved issues.
- [x] 🟧 **F10.7** `service install|remove|status`: a systemd user unit with memory limits and
  lingering, and a Windows scheduled task, started again after a crash and a reboot, documented and
  tested on both.
- [ ] 🟦 **F10.8** Per-day and per-repository cost ceilings across runs.
- [ ] 🟦 **F10.9** Container image and recipe for running a manager in the cloud.
- [x] 🟥 **F10.10** Pause: `watch --paused`, **Pause all** / **Resume** on every UI page, and every
  first start without a configuration file start the manager paused. Paused, it checks access and
  polls, but creates no label, sets no issue label, adopts or claims nothing and starts no run;
  what it saw is worked once resumed. A run already going finishes. The pause is kept in the state
  file across restarts until resumed.
- [x] 🟧 **F10.11** Drain: `watch --drain` and **Finish and exit** on the Cockpit make the running
  manager finish its running work, start nothing new and exit with code 0, which the service of F10.7
  does not take for a crash. The command reaches the manager through the authenticated local control
  channel of F1.4 and returns once that manager is gone, at once when none runs. While it drains,
  every UI page says so. The first `Ctrl+C` during a drain still only asks; the second aborts.
- [x] 🟧 **F10.12** Update: `watch --update` drains the running manager (F10.11), installs the newest
  nightly and starts the manager again, as the service of F10.7 when that is installed. What can fail
  beforehand (finding, downloading and checking the wheel, keeping the installed version) does not
  interrupt the manager, and no other manager of the configuration starts during the installation.
  When the installation fails or the new version does not come up, the version before is installed
  again, without the network unless dependencies changed, and started.
- [x] 🟧 **F10.13** Low disk space: with less than `manager.minFreeDiskGb` (default 5 GB, 0 switches
  the check off) free where the clones and worktrees are, a pass first runs the sweep of F5.5 at
  once, at most every 10 minutes. Still short after that, no run starts and no held issue continues;
  waiting issues stay queued, runs already going finish, and polling, merges and clean-up go on. The
  log says so once and the Issues and Cockpit pages while it lasts, with the free and the needed
  space. A run that would fail its issue while space is short is paused as blocked (F8.5) instead.
  Work goes on by itself once enough is free. Tested with a faked free space.

### F11 — Fleet coordination

- [x] 🟥 **F11.1** Claims are created, renewed, moved, taken over, released and completed only by
  `git push --force-with-lease` compare-and-swap on `refs/ghiw/claims/<issue>`. With N concurrent
  claimants, exactly one succeeds (tested with parallel claimants against a real remote).
- [ ] 🟥 **F11.2** Claim times use GitHub's `Date` header. A manager whose local clock is skewed by a
  day neither takes over a claim early nor keeps one it lost (tested with a skewed fake clock).
- [ ] 🟥 **F11.3** A claim is valid for `claimValidity` (7 days) after its last renewal, renewed at
  every step, every checkpoint and at least daily while the manager runs. Another worker may take it
  over only after `claimValidity + claimGrace` (8 days) without renewal.
- [ ] 🟥 **F11.4** Fencing: before every outward write the manager confirms the claim is still the
  ref's current value, renewing first when it has passed `expiresAt`. A rejected renewal abandons
  the run and discards its local work.
- [ ] 🟥 **F11.5** Takeover increments `generation` and `takeovers`, and resumes from the claim's step
  and the latest checkpoint.
- [ ] 🟥 **F11.6** Checkpoints to `refs/ghiw/wip/<issue>` after each step, every
  `checkpointInterval`, and before pause or release. Restoring one reproduces the branch commits and
  the uncommitted worktree exactly.
- [x] 🟥 **F11.7** `consumedThrough` advances only in the compare-and-swap that ends the run which
  used the events. Two workers seeing the same comment produce exactly one rework run.
- [ ] 🟥 **F11.8** No-reservation rule: a claim is attempted only by a worker that holds none, is
  eligible and available, and whose account is unlimited and below `stopClaimingAt`. Waiting states (NeedsInput, AwaitingReview, Failed) hold no claim.
- [ ] 🟥 **F11.9** Immediate release, with a checkpoint, when a worker is removed, when it stays
  unavailable for `releaseBrokenAfter`, when its repository is removed, and on `release`.
- [ ] 🟥 **F11.10** Presence on `refs/ghiw/managers/<id>`: workers with kind, tags, account, state and
  current issue, per-account usage state, version, renewed every 15 minutes. Shown offline after an
  hour, pruned after 30 days. Presence never triggers a takeover.
- [ ] 🟥 **F11.11** Routing: `agent:<kind>` and `needs:<tag>` restrict who may claim. An issue no known
  worker can serve is labelled `worker:unserved` with one explanatory comment, and re-queued when an
  eligible worker appears in presence.
- [x] 🟥 **F11.12** `maxTakeovers` takeovers without progress mark the issue failed with the evidence.
- [x] 🟧 **F11.13** `maxActiveIssuesPerRepository` is honoured fleet-wide from the visible claims.
- [ ] 🟧 **F11.14** Done claims and checkpoint refs of closed issues are garbage-collected after 30
  days, by compare-and-swap delete.
- [ ] 🟦 **F11.15** Simulation test: 3 managers with 4 workers each, 4 agent kinds, random crashes,
  machines off for days, removed workers and usage limits over 200 issues and a simulated month.
  Every issue ends merged, waiting for input or failed with a reason, none is worked twice, and no
  claim outlives eight days without renewal.

### F12 — Workers and agents

- [ ] 🟥 **F12.1** One adapter protocol for every agent: prepare prompt, start, stream signals
  (progress, cost, session id, usage limit), cancel, collect outcome. A fake adapter drives the
  application tests.
- [ ] 🟥 **F12.2** One manager runs all its workers concurrently, each in its own worktree and
  process, with a crash or hang of one worker never affecting another (tested with four fake agents,
  one of which hangs and one of which crashes).
- [x] 🟥 **F12.3** `claude` adapter: `claude -p --output-format stream-json --verbose
  --dangerously-skip-permissions`, `--session-id`/`--resume`, `--json-schema`, `--max-budget-usd`,
  `--model`, attribution off, deny rules for `git push` and `gh`.
- [x] 🟥 **F12.4** `codex` adapter: `codex exec --json --dangerously-bypass-approvals-and-sandbox`,
  `codex exec resume <id>`, `--output-schema`, `--model`.
- [x] 🟥 **F12.5** `antigravity` adapter: `agy -p --output-format stream-json
  --dangerously-skip-permissions`, `--conversation`, the prompt as a pointer to `.ghiw/prompt.md`.
  With stdin closed, agy 1.4.11 gave complete output without a pseudo-terminal, so none is used.
- [ ] 🟧 **F12.6** `opencode` adapter: `opencode run --format json`, `--session`, `--model
  provider/model`, with every permission allowed in the run's own configuration, for models behind
  any provider OpenCode supports, local ones included. Tested against a fake replaying captured
  OpenCode output; verified against a real installation in F15.8.
- [x] 🟥 **F12.7** `command` adapter: argument template with `{prompt}`, `{worktree}`, `{outcome}`,
  `{session}` placeholders, configured limit patterns and exit codes, for any further CLI agent.
- [ ] 🟥 **F12.8** `workers` command: list workers with agent, installation, version, account,
  availability and reset time. `--detect` proposes one worker per installation it finds. `add-worker`
  and `remove-worker` edit the configuration.
- [ ] 🟥 **F12.9** Worker choice per issue: routing match, availability, lowest `priority`, then most
  account headroom. Triage uses the cheapest structured-output worker.
- [ ] 🟥 **F12.10** Continuation across agents: a run started by one agent kind is finished by another
  from the journal and checkpoint, with no repeated commits (tested claude → codex → antigravity →
  local claude with fakes).
- [x] 🟥 **F12.11** Each worker runs one issue at a time and holds at most one claim; more at once
  means adding the same agent again (`<name>`, `<name>-2`, ...), which shares its account's usage
  limit. Adding or removing a worker applies live; a removed busy one finishes its run first. An
  older configuration's `accounts.<name>.maxConcurrentRuns` of N is read once as N workers.
- [ ] 🟦 **F12.12** `remote` adapter for vendor cloud agents: submit the task with the checkpoint,
  poll, collect the diff into the worktree, then the same verification and commit gate as a local
  run.
- [x] 🟧 **F12.13** `copilot` adapter: `copilot -p --output-format json --allow-all-tools
  --allow-all-paths --no-ask-user --disable-builtin-mcps`, deny rules for `git push` and `gh`,
  `--resume=<id>`, `--model` and `workers[].effort` as `--reasoning-effort`, the prompt as a pointer
  to `.ghiw/prompt.md`, token usage from `--usage-output-file`, rate-limit and quota messages as
  usage limits. Tested against captured Copilot CLI 1.0.115 output.
- [x] 🟧 **F12.14** A login that ends within seven days is shown on its worker's lane on the Cockpit
  and written into the log as a warning, once for each day left; a new sign-in ends both. The end
  comes from the agent where it can tell: `claude auth status` since 2.1.318 (`loginExpiresAt`). An
  agent that names no end gets no warning. The worker goes on working.

### F13 — Usage limits

- [ ] 🟥 **F13.1** Layered detection per adapter (structured event → result error → message text →
  transcript/log → suspected), each layer covered by tests on captured real outputs.
- [ ] 🟥 **F13.2** Reset time taken from the signal, else parsed from the text in the stated or local
  timezone, else unknown with probe back-off from 5 minutes to 1 hour.
- [ ] 🟥 **F13.3** A limited account takes no new claims on any worker that uses it, on any manager:
  the limit is published in presence.
- [ ] 🟥 **F13.4** Warning level (`allowed_warning` or utilisation ≥ `stopClaimingAt`): finish the
  current issue, claim nothing new.
- [ ] 🟥 **F13.5** Limit during a run: checkpoint, then move the claim to an idle local worker on
  another available account when `localHandOff` is on, else pause (`worker:paused`, `pausedUntil`)
  and keep renewing, else, when `handOffWhenPausedLongerThan` is set and exceeded, release to the
  fleet.
- [ ] 🟥 **F13.6** At reset plus jitter, one minimal probe. On success, paused issues resume and the
  account's workers claim again, with no human action.
- [x] 🟧 **F13.7** The UI and `status` show each account's state, reset time and which issues wait on
  it.
- [x] 🟥 **F13.8** Pacing: with `accounts.<name>.workers.max` set, the number of the account's
  workers running at once is adjusted every 30 minutes so that the weekly quota is used up within
  `useUpBefore`: one more, one less, unchanged, all on the last day. Tested with recorded readings:
  too fast, too slow, last day, after a reset, no reading.
- [x] 🟥 **F13.9** The weekly quota is read from the agent where it can tell. `claude -p /usage`,
  tested against captured output, with and without a five-hour limit.
- [x] 🟧 **F13.10** No new run below `manager.minAvailableMemoryGb` of available memory (default 6).
- [x] 🟧 **F13.11** Managers on one account share its number of workers through their presence
  (F11.10): together they run no more than `workers.max`, the lowest one when they differ. An offline
  manager counts for nothing; one that comes back starts nothing until the others know of it. Tested
  with two managers on one account, and with both starting the last run at the same time.
- [ ] 🟧 **F13.12** The weekly quota of a `codex` account is read from Codex: `account/rateLimits/read`
  of `codex app-server`, tested against captured output, with and without a five-hour limit.
- [x] 🟧 **F13.13** The UI and `status` show a paced account's weekly use and its number of workers.
- [x] 🟧 **F13.14** The weekly quota of an `antigravity` account is read from `agy -p /usage`, the group of
  the Gemini models, tested against captured output.

### F14 — Local UI

- [x] 🟥 **F14.1** The manager serves the UI on `127.0.0.1:<ui.port>`. A non-loopback bind is refused
  without `ui.token`, and with one every request must carry it. `--no-ui` disables it. A port still
  taken by a stopping manager is tried again until it is free, and an open page that loses its
  manager says so, with the time its data is from, until it reconnects.
- [ ] 🟥 **F14.2** Workers page: per worker the agent, the model it runs on, installation and
  version, account and usage state with reset time, current issue (link), step, local branch,
  worktree path, time on the issue, last checkpoint and run cost, updated live.
- [ ] 🟥 **F14.3** Repositories page: watch list with last poll, push-access result and per-state
  counts; add (verified before saving), edit per-repository overrides, remove. An owner is added,
  edited with its `except` and removed the same way (F1.7); a switch left on *default* in an
  override stays unset.
- [ ] 🟥 **F14.10** Issues page, the start page: every open issue of the watched repositories with
  what is happening in words and who works it, local (this machine's worker, its model and step,
  with log, pause and stop & release) or remote (another manager's worker). Stop & release kills
  the agent's whole process group, releases the claim and pauses the worker.
- [ ] 🟥 **F14.11** Log page: a local agent's run as a chat log (messages, tool calls and their
  output, errors), read from the run's own output file while it is written and refreshed live.
- [ ] 🟥 **F14.4** Worker actions: add from detected installations or by hand, edit every worker
  setting (agent, installation, account, priority, tags, model, effort, budget, command, limit
  patterns and limit exit codes),
  remove (releases the claim), pause, resume, release claim. The add page picks a
  ClaudeCodePortable folder by typing it or with a folder browser the manager serves (drives,
  then folders; a browser cannot hand a page a full path), lists every profile in it with its tool,
  the version it answers with or why it cannot run, and the workers already using it, adds one
  more worker per click on **Add**, and remembers the folder in `manager.portableRoots` on request.
- [x] 🟥 **F14.8** Settings page: every remaining configuration key, with its default and its source
  (file or default), inline validation through the F0.3 validator, atomic save and live apply (F0.7).
  Tested: for every key in the schema there is a UI field, so a new key cannot ship without one.
- [x] 🟧 **F14.12** Settings page change hints: a field or account value that differs from what the
  page loaded has a background of its own, distinct from errors and notices, in light and dark; it
  clears when the value is edited back, and a save refused by validation keeps the typed values
  marked. Tested in a real browser.
- [x] 🟧 **F14.13** Cockpit: every finished work run is appended to its issue's claim (`runs`) and to
  `history.jsonl` in the state directory, and survives restarts and damaged lines. Quota-only
  replies and probes keep their diagnostic transcripts but do not enter work history or charts.
  Older pauses are checked against their retained transcripts: only proven quota-only replies
  are excluded; missing evidence preserves the run. Response or tool activity before a quota
  pause still counts. Model switches retain all observed
  models in local and shared history; model-use charts count a run once for each model it used,
  while a merge belongs to its final model once. The statistics
  come from the claims of the watched repositories, merged with local runs they do not carry, so
  every manager computes the same numbers; a manager publishes its older local runs into the
  claims during the hourly sweep. Claims carry their holder's model for remote rows. Readouts (merged today, last 7 days with a
  30-day trace, all time, median time from first run to merge, merge rate), issues merged per day
  split by model, agent or repository over 30/90/180 days, runs per model per week over 26 weeks,
  time to merge by model, agent or repository, a model ledger (runs, merged, median time, work
  time, cost where the agent reports one, first and last use; time and cost belong to a run's final
  model), a flight log of runs per worker with the running ones live. Its default compressed
  scale gives the latest 12 hours half the width and halves the space of each older 12-hour band;
  older work stays visible. Marks too narrow to distinguish are grouped per worker, with counts
  and run details on hover or keyboard focus; mixed-model groups are grey. A table retains every
  issue and exact UTC timestamps. Linear 24-hour, 7-day, 30-day and all-history views remain
  selectable. The model share
  as a ring, the running total of merges as one line per model or, with a checkbox, as the per-model
  totals stacked into one area whose top edge is all merges, and finished runs per weekday and hour. Colour follows the entity across views, a ninth series folds into "Other", every
  chart has a per-mark tooltip and a table view, the grid reflows down to phone width, and it
  refreshes live without losing the chosen view.
- [x] 🟧 **F14.14** Crew squares: each issue a worker holds is a square coloured by its repository
  (the same colour for every worker, local or remote), with the issue linked and its description as
  tooltip, and its branch: locally a button that opens the worktree in the file manager, remotely a
  link to the branch on GitHub. Each worker is a row with the issue it runs, its log, stop &
  release, pause and edit. Issues held by
  other managers form one remote row, shown only when there are any, with a sub-row per issue and no
  controls.
- [x] 🟥 **F14.15** Blockers: a run that waits on something only a person can do says so. While its
  pull request's CI is held back for approval, the worker's sub-row shows *Blocked* with the
  waiting runs linked and an *Approve CI* button, the crew panel shows *Needs you*, and the Issues
  page says "blocked"; the blocker clears once the runs start.
  Runs of the repository's own branches (the manager's pushes, the screenshot bot) are approved by
  the manager itself; only runs of a fork wait for a person.
- [x] 🟥 **F14.9** `ui.token` is write-only in the UI, and a non-loopback `ui.bind` cannot be saved
  without one.
- [x] 🟧 **F14.15** One deck for every page: Issues, Repositories, Fleet, Settings, the worker form
  and the Log share the cockpit's dark deck in light and dark schemes, their sections are panels,
  Issues, Repositories and Fleet open with readouts that agree with their rows, change hints stay
  distinct on the deck, nothing animates under reduced motion, a live refresh does not replay the
  boot, and every page fits a 390 px wide screen.
- [x] 🟧 **F14.16** The Repositories page's add box completes as you type: owners first, after the
  `/` that owner's repositories the account can push to and does not watch yet (case-insensitive
  prefix, alphabetical), by keyboard and mouse. The list comes from `GET /user/repos`, read in the
  background when the UI starts and kept in memory for 10 minutes; a stale, empty or failed read
  never blocks the page or the add, which stays verified as in F1.1/F1.2. The demo completes too.
- [x] 🟧 **F14.17** Every link that leaves the UI (an `http(s)` link: issues, branches and
  repositories on GitHub) opens in a new tab, `target="_blank"` with `rel="noopener noreferrer"`, on
  every page and live fragment; links to the UI's own pages open in the same tab.
- [x] 🟧 **F14.18** Feedback colours: an issue waiting for a requested human answer has a
  yellow status chip even after its claim is released. Token, spending-allowance and rate-limit
  waits have gray chips, with the reason and reset time when known. Gray is reserved for a worker that
  cannot work: paused, out of tokens or allowance, rate-limited or unavailable. An idle worker is
  ready, so its box keeps its model tint fading into transparency; a worker still executing stays
  active. A worker shows exactly one active
  progress chip, its current step; what needs the user marks that chip and no other. A merge
  conflict or CI waiting for approval turns the current chip red and makes it pulse rapidly, with
  the reason as its title, through refreshes, repair steps and restarts until resolution,
  independently of a gray worker box; otherwise the current chip pulses slowly. Live refresh clears obsolete colours. Status text stays readable in light and
  dark schemes, repository colours keep their meaning, and deterministic demos cover these states.
- [x] 🟧 **F14.19** Model colours: every model series wears a colour of its maker's hue segment —
  `modelColors.anthropic` from orange to yellow, `.google` green, `.openai` blue, a segment each
  for `.meta` (Llama), `.xai` (Grok), `.deepseek`, `.nvidia` (Nemotron), `.alibaba` (Qwen),
  `.mistral`, `.moonshot` (Kimi) and `.zai` (GLM), read from the model's brand or model line, and
  `.other` a segment every unlisted maker keeps its own fixed part of. The default segments do not
  overlap and are at least 20 degrees wide, so neighbouring makers stay apart; a segment that sets
  only its hue or only its width keeps its maker's default for the other. The hue follows the
  model's name (`opus`, `sonnet`, `haiku`, `fable`) and never its version: `Claude Opus 5` and `Claude Opus 5.5` keep one
  hue and differ only in shade, so version updates and quantisations stay separate series in the
  charts. The colour is a function of the name alone, so a new model never repaints an old one, and
  it returns in every chart: model share, model mix, throughput split by model, the model ledger, the
  flight log, time to merge and the running total of merges, which is drawn per model. A crew lane is
  tinted with the colour of the model its worker runs, or with the default hue of the segment of the
  maker that agent kind serves while no model is known. Every segment has one row on the Settings
  page (F14.8), its maker's name with the hue and the width side by side.
- [x] 🟧 **F14.20** Model colour wheel: the Settings page shows every `modelColors` segment as a
  labelled arc on a track of its own, on one OKLCH hue wheel drawn in the colours the charts use.
  Dragging the middle of an arc moves its hue, dragging an end changes its width around the unchanged centre, and the arrow keys
  do the same on each handle (Shift for 10 degrees); the arc being edited is highlighted. While it
  changes, its number fields follow live and a preview shows sample models of that maker in the
  colours a chart would give them. The number fields stay and drive the wheel back, the unsaved
  marking (F14.12) and *Save* work as for typed values, and without JavaScript the fields alone
  remain. Mouse, touch and keyboard, phone width, light and dark; tested in a real browser.
- [x] 🟧 **F14.21** Model and effort per worker: `workers[].effort` is passed as `--effort` to
  `claude` and as `-c model_reasoning_effort=` to `codex`, refused when the agent does not know the
  level, and ignored by agents without such an option (and by ClaudeLocal). The worker page offers
  the agent's known models for `model` while still taking any typed name, and a selection of
  `default` plus exactly the agent's effort levels; switching the agent switches both lists. A
  change applies to the worker's next run.
- [ ] 🟧 **F14.5** Fleet page: every claim per repository with holder, state, step, renewal and
  expiry; managers from presence; forced release after a typed confirmation.
- [x] 🟧 **F14.6** Issue page: runs, journal, outcome, log tail, claim history; skip and release.
- [x] 🟥 **F14.7** Demo mode `ui --demo <scenario>` renders every page through the real UI code with
  deterministic sample data (several workers of every agent kind, limited and paused accounts,
  claims from other managers), captured with the browser clock frozen so an unchanged page gives
  the same image. `generate.yml` captures each page and commits changed screenshots, and the
  commit dispatches the gate (`smoke.yml`) on that head; the hero image is the cockpit. The same
  pull request adds the hero image and `## 🖼️ Screenshots` and sets `gui: true`.

### F15 — Installations and the reference setup

- [x] 🟥 **F15.1** `path` installation: each agent kind is found on `PATH` with its standard config
  location (tested with fake agents on `PATH`, no portable layout present).
- [x] 🟥 **F15.2** `executable` installation with explicit path and environment.
- [x] 🟥 **F15.3** `claudecodeportable` installation: resolves the profile's CLI and environment
  directly (`npm-global/bin/{claude,codex}` with `CLAUDE_CONFIG_DIR`/`CODEX_HOME`, `.local/bin/agy`
  with the profile as `HOME`, the portable node first on `PATH`; on Windows
  `npm-global\{claude,codex}.cmd` and `AppData\Local\agy\bin\agy.exe`), without the interactive
  launchers. `~` in the root means the account home, not a relocated one. Detection searches
  `~/ClaudeCodePortable`, every `manager.portableRoots` folder and the current portable session's
  root. A Claude profile's proposed account comes from the login inside it
  (`claude-config/.claude.json`, `oauthAccount.emailAddress`) as `claude-<email>`, else
  `claude-<profile>`.
- [ ] 🟥 **F15.4** `claudelocal` installation: `claude.sh --dir <worktree> --prompt - --output-format
  json` with optional `--model`; availability from `--status`; never `--stop` or `--tune`.
- [ ] 🟥 **F15.5** Reference setup on the maintainer's hardware: one manager with four workers (Claude
  Code, Codex and Antigravity from ClaudeCodePortable profiles, and ClaudeLocal's separate Claude
  Code on a local model) works a scratch repository's issues concurrently to merged PRs, including
  one forced usage-limit pause and its automatic resume, configured entirely through the UI. The run
  is written up in `docs/reference-setup.md`.
- [ ] 🟥 **F15.6** The same scenario with normal installations only (no ClaudeCodePortable, no
  ClaudeLocal; agents installed the vendors' way and found on `PATH`).
- [ ] 🟧 **F15.7** Two managers on two machines share one scratch repository without double work,
  and a removed worker's claim returns to the fleet after the configured validity plus grace
  (shortened in the test configuration).
- [ ] 🟦 **F15.8** An OpenCode worker from a normal OpenCode installation works an issue to a merged
  PR, and its captured output replaces the fixtures of F12.6.
- [x] 🟥 **F15.9** Proven installations: detection, the first start and a worker described by hand
  accept an installation only when it answers `--version` (ClaudeLocal: `--status`) with its own
  environment within 20 s; the first line is its version, shown on the add page and the cockpit,
  re-asked on start and whenever the executable's time or size changes, a change logged. One that
  does not answer is listed with the reason and cannot be added.

### F16 — Pull requests

- [x] 🟥 **F16.1** `issues` (default `true`) and `pullRequests` (default `false`), under `defaults`
  and per repository, editable in the file, the CLI and the UI. `issues: false` ignores issues
  entirely; `pullRequests: false` ignores every pull request the manager did not open.
- [x] 🟥 **F16.2** Open pull requests come with the issues stream (F2.1), which lists them and
  moves on a push, a review and a comment, so they cost no extra poll; for each candidate the check
  runs of its head, its reviews and its review threads are read, and it is worked when *opened*,
  *reopened*, *synchronized* with failing checks, *checks-failed*, *changes-requested*,
  *review-commented* or *commented*. One waiting for a person wakes only on a trusted review newer
  than its last run saw, or a new head whose checks fail; a new head whose checks still run is looked
  at again each poll until they finish.
- [x] 🟥 **F16.3** Eligibility: open, not a draft, trusted author, not opened by the manager, no
  `worker:skip`, `worker` when `mode: labeled`, and pushable (same repository, or
  `maintainer_can_modify`). Anything else that would be worked is labelled `worker:unserved` with
  one comment naming the reason.
- [x] 🟥 **F16.4** Claims, labels, queue order, takeovers and usage limits work for pull requests
  exactly as for issues, keyed by the pull request number.
- [x] 🟥 **F16.5** The worktree is the pull request's head branch (a fork's through
  `refs/pull/<n>/head`, pushed back to the fork's branch). The run gets the title, the description,
  the change against the base, the failing jobs' logs, the unresolved review threads and the trusted
  comments.
- [x] 🟥 **F16.6** Commits pass the commit gate (F7.1) and are pushed fast-forward on top of the
  author's commits, never with force; a moved base is merged in, not rebased onto.
- [x] 🟥 **F16.7** Red checks are repaired up to `ciRepairAttempts` rounds, then the worker asks.
- [x] 🟥 **F16.8** Every unresolved review thread is answered; one the change addresses is resolved;
  a review that requested changes is re-requested once they are made.
- [x] 🟥 **F16.9** Merged with `mergeMethod` and the expected head `sha` when the checks are green,
  no review requests changes and the branch rules allow it; `worker:awaiting-review` when only a
  review is missing. A draft is never merged.
- [x] 🟧 **F16.10** The Issues page lists worked pull requests beside issues, marked as pull
  requests, and the Repositories page edits both switches.
- [x] 🟥 **F16.11** An open pull request that conflicts with its base is work (`pullRequests` on),
  without a comment, a failed check or an event of its own; the manager's own through its issue.
- [x] 🟥 **F16.12** Conflicts are repaired bottom first in a stack, then the oldest first; one stacked
  on a conflicting pull request waits while that one is queued or worked.
- [x] 🟥 **F16.13** One repair per head and base, kept in the claim; after three attempts that did
  not resolve the conflict the worker asks instead of running its agent again.
- [x] 🟧 **F16.14** A conflict in a generated file is resolved by running the repository's own
  command that generates it, never by merging it by hand.

## 🏗️ Architecture

Ports and adapters. The domain decides, and the adapters touch the world.

```
src/github_issue_worker/
  domain/        WatchedRepository, IssueWorkItem, IssueState (state machine), IssueEvent, Trust,
                 Manager, Worker, Account, UsageState, Installation, Routing,
                 Claim (validity, grace, generation, fencing), Checkpoint, Journal,
                 CommitMessage (house-rule validation), RunOutcome; pure, no I/O
  application/   Poller, EventClassifier, Scheduler (eligibility, no-reservation, worker choice),
                 Coordinator (claim, renew, move, take over, release), Presence, WorkerSupervisor,
                 Triage, Implementer, Verifier, Shipper (push, PR, checks, merge, close),
                 Janitor (clean state after a PR), InputRequester, LimitMonitor
  ports/         GitHubApi, Git, ClaimStore, AgentAdapter, InstallationResolver, StateStore, Clock,
                 ProcessRunner  (typing.Protocol)
  adapters/      GitHub REST/GraphQL through `gh api`; git, claims and checkpoints via the git CLI;
                 agents: claude, codex, copilot, antigravity, opencode, command, remote;
                 installations: path, executable, claudecodeportable, claudelocal;
                 JSON state store; configuration; logging; systemd unit and scheduled task
  ui/            FastAPI app on the manager's event loop, server-rendered pages, server-sent events,
                 demo scenarios
  cli/           add, remove, list, workers, add-worker, remove-worker, watch, once, work, release,
                 status, service, ui --demo

tests/
  domain + application   state machine, claims, fencing and validity, scheduler, limit handling,
                         clean-up, commit gate, against in-memory fakes and a fake clock
  adapters               recorded HTTP fixtures, a local bare git remote for claims, fake agent
                         executables replaying captured vendor output, fake portable layouts
  ui                     pages rendered from demo scenarios
  e2e                    against a scratch GitHub repository with several managers; marker e2e
```

Three rules hold the design together. **Every GitHub write goes through one `Shipper`**, which is
where the dry-run, the commit gate, the marker and the fencing check live, so no path can bypass
them, the UI included. **Every step is idempotent and checkpointed**: a step repeated after a crash or
a takeover detects its own earlier effect and skips it, which is what makes F3.4 and F11.5 possible.
**The claim is the only fleet lock**: the local configuration lock (F3.6) only prevents duplicate
manager processes on one machine. There is no coordinator process, and a manager can disappear at any
moment without blocking the others for longer than one claim's validity plus grace.

The manager is asynchronous (`asyncio`): polling, claim renewal, waiting for checks, supervising agent
subprocesses and serving the UI are all waiting, and one event loop serves every worker and every
watched repository.

## 🔌 Dependencies

| Dependency | Kind | Why |
| --- | --- | --- |
| Python 3.13+ | runtime | `asyncio`, `subprocess`, `json`, `dataclasses`. |
| [`FastAPI`](https://fastapi.tiangolo.com) + [`uvicorn`](https://www.uvicorn.org) | runtime | The local UI, on the manager's own event loop. |
| [`psutil`](https://github.com/giampaolo/psutil) | runtime | Available memory, the same on Linux, Windows and macOS. |
| `tzdata` | runtime, Windows only | Reset times name a time zone, and Windows has no zone database. |
| `git` | runtime | Clones, worktrees, commits, signing, push, and the compare-and-swap that claims rely on. |
| `gh` | runtime | Every GitHub API call, as `gh api -i`: authentication, hosts and login stay `gh`'s business. |
| [`claude`](https://docs.claude.com/en/docs/claude-code), [`codex`](https://github.com/openai/codex), [`copilot`](https://github.com/github/copilot-cli), [`agy`](https://antigravity.google), [`opencode`](https://opencode.ai) | runtime, any subset | The agents. At least one is needed. |
| `pytest`, `ruff`, `mypy`, `build`, `playwright` | development | Tests, lint and format, strict typing, packaging, UI screenshots. |

No GitHub SDK and no HTTP client: `gh api -i` already authenticates, and returns the status and
headers the manager needs for conditional polling, server time and rate limits.

## ⚠️ Limitations

- **It merges without a human review, by design.** Watch only repositories where that is acceptable,
  or require a review in the ruleset and the worker will wait for it (F7.7).
- **It acts as you.** Comments, commits and merges carry your account, from every manager. The
  hidden marker is how managers tell their own comments apart, so a marker copied into a comment by
  hand hides that comment from them.
- **An `owner` entry clones what it watches.** Claims are read through a local clone, so the first pass
  over a new owner clones each of its repositories; name large ones you do not need in `except`.
- **Polling, not push.** Reaction time is the poll interval. Webhooks are F2.8.
- **A vanished worker holds its issue for up to eight days.** That is the price of letting a machine
  be off for a week without losing its work. `release --force` ends it early when you know the
  worker is gone.
- **Per-repository concurrency is soft.** Managers racing for different issues of one repository can
  briefly exceed `maxActiveIssuesPerRepository`.
- **Usage-limit detection depends on vendor output.** Headless CLIs report limits as text, in
  structured events, or sometimes not at all, and change between versions. Captured-output tests
  make a change visible, and the *suspected limit* fallback keeps an unrecognised limit from turning
  into a failure loop. It still costs one or two failed runs. Copilot's limit messages are matched
  from its own help text, not from a captured run, and carry no reset time the manager reads, so a
  limited Copilot account is probed with back-off.
- **A local model is one resource.** One engine serves one request at a time, so more than one worker
  on it only queues; add its worker once.
- **Quality is bounded by the repository's tests.** The manager verifies against what the repository
  can check. A repository with no tests gets only the tests the run wrote itself.

## 🛠️ Building

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e '.[dev]'
ruff check . && ruff format --check . && mypy         # lint, format, types
pytest -q                                             # everything
pytest -q -m "not slow and not e2e and not os_integration and not external_interop"   # the fast tier
python -m build                                       # wheel + sdist into dist/
```

## 🤝 Contributing

Read [`AGENTS.md`](AGENTS.md) and [`CONTRIBUTING.md`](CONTRIBUTING.md) first. They are binding for
people and agents alike. Work against a roadmap item and cite its id (`F7.1`) in the commit body. A
change that alters behaviour updates this README in the same pull request, because this README is
the specification.

## 🆘 Getting Help

Open an [issue](https://github.com/Hawkynt/GitHubIssueWorker/issues) with the command you ran, the
relevant part of the issue's log file, the output of `github-issue-worker status`, and the manager's
version (`github-issue-worker --version`).

## ❤️ Support

If this project saves you time or money, consider supporting its development:

[![GitHub Sponsors](https://img.shields.io/badge/GitHub-Sponsor-EA4AAA?logo=githubsponsors)](https://github.com/sponsors/Hawkynt)
[![PayPal](https://img.shields.io/badge/PayPal-Donate-00457C?logo=paypal)](https://www.paypal.me/hawkynt)

## 📜 License

Licensed under LGPL-3.0-or-later — see [LICENSE](LICENSE).
