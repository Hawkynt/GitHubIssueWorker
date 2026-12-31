"""The command line (F1, F10, F12.8): add, remove, list, workers, watch, once, work, release,
status, service."""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import re
import signal
import sys
import threading
import time
import webbrowser
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from github_issue_worker.adapters.control import (
    ControlError,
    ControlLease,
    ControlServer,
    request_drain,
)
from github_issue_worker.adapters.detection import (
    detect_workers,
    proposal,
)
from github_issue_worker.adapters.home import account_home
from github_issue_worker.adapters.manager_lock import (
    ManagerLockError,
    configuration_identity,
    manager_lock,
    manager_pid,
)
from github_issue_worker.adapters.service import (
    DEFAULT_MEMORY_HIGH,
    DEFAULT_MEMORY_MAX,
    SERVICE,
    Service,
    ServiceDefinition,
    ServiceError,
    host_service,
    memory_limit,
    windows_user,
)
from github_issue_worker.adapters.workspace import WorkspaceError
from github_issue_worker.application.coordinator import ClaimLost
from github_issue_worker.configuration import (
    AccountSettings,
    Configuration,
    ConfigurationError,
    RepositorySettings,
    WorkerSettings,
    default_path,
    load,
    save,
)
from github_issue_worker.ports.claims import ClaimStoreError
from github_issue_worker.ports.github import GhUnavailable, GitHubError
from github_issue_worker.product import NAME, REPOSITORY, version
from github_issue_worker.watch_list import settings_for, watch_list

if TYPE_CHECKING:
    from github_issue_worker.wiring import Runtime

_REPOSITORY = re.compile(
    r"^(?:https?://github\.com/|git@github\.com:)?(?P<owner>[A-Za-z0-9-]+)/(?P<name>[A-Za-z0-9._-]+?)"
    r"(?:\.git)?(?:/issues/(?P<issue>\d+))?/?$"
)
_DRAIN_WAIT_SECONDS = 5.0
_DRY_RUN_HELP = "write nothing outside the cache; log every write left out"


class _Host(Protocol):
    def info(self) -> Any: ...
    def ensure_worker_labels(self) -> None: ...


HostFactory = Callable[[str], _Host]
RuntimeFactory = Callable[[Configuration, Path, Path | None, Path | None], "Runtime"]


def normalize_repository(text: str) -> str:
    match = _REPOSITORY.match(text.strip())
    if not match:
        raise ValueError(f"not a GitHub repository: {text!r}")
    return f"{match['owner']}/{match['name']}"


def normalize_issue(text: str) -> tuple[str, int]:
    text = text.strip()
    if "#" in text:
        repository, _, number = text.rpartition("#")
        if number.isdigit():
            return normalize_repository(repository), int(number)
    match = _REPOSITORY.match(text)
    if match and match["issue"]:
        return f"{match['owner']}/{match['name']}", int(match["issue"])
    raise ValueError(f"not an issue reference (owner/repo#n or an issue URL): {text!r}")


# --- worker detection ----------------------------------------------------------------------------


def _add_detected_workers(
    config: Configuration, proposed: Sequence[dict[str, Any]], enabled: bool = True
) -> None:
    """Adds what was found and is not configured yet; found on its own, it starts switched off."""
    existing = {worker.name for worker in config.workers}
    workers, accounts = list(config.workers), dict(config.accounts)
    for raw in proposed:
        if raw["name"] in existing or "problem" in raw:
            continue  # configured already, or not proven to exist (F15.9)
        if raw["account"] not in accounts:
            accounts[raw["account"]] = AccountSettings()
        workers.append(WorkerSettings.model_validate({**proposal(raw), "enabled": enabled}))
    config.workers, config.accounts = workers, accounts


# --- commands ------------------------------------------------------------------------------------


def _add(config: Configuration, path: Path, args: argparse.Namespace, hosts: HostFactory) -> int:
    repository = normalize_repository(args.repository)
    host = hosts(repository)
    if not host.info().can_push:
        print(
            f"{repository}: your account cannot push there, so it cannot be watched",
            file=sys.stderr,
        )
        return 1
    host.ensure_worker_labels()
    if repository not in {r.repository for r in config.named}:
        # Assigned, not appended: only assignment marks the key as set, and save writes set keys.
        config.repositories = [*config.repositories, RepositorySettings(repository=repository)]
        save(config, path, dry_run=args.dry_run)
    print(f"watching {repository}")
    return 0


def _control_directory(args: argparse.Namespace, home: Path) -> Path:
    """The state directory; a dry run's own below the cache, apart from any real manager's."""
    from github_issue_worker.wiring import state_dir

    if args.dry_run:
        return _dry_run_directory(args, home)
    state, _ = _dirs(args)
    return state.parent if state is not None else state_dir(home)


def _dry_run_directory(args: argparse.Namespace, home: Path) -> Path:
    from github_issue_worker.wiring import cache_dir, dry_run_dir

    _, cache = _dirs(args)
    return dry_run_dir(cache or cache_dir(home))


def _remove(
    path: Path, args: argparse.Namespace, home: Path, runtime_factory: RuntimeFactory
) -> int:
    from github_issue_worker.adapters.control import remove_or_request

    repository = normalize_repository(args.repository)

    def offline() -> None:
        config = load(path)
        runtime = runtime_factory(config, home, *_dirs(args))
        runtime.remove_repository(repository, path)

    remove_or_request(_control_directory(args, home), path, repository, offline)
    print(f"no longer watching {repository}")
    return 0


def _workers(config: Configuration, path: Path, args: argparse.Namespace, home: Path) -> int:
    if args.detect:
        proposed = detect_workers(home, config.manager.portable_roots)
        print(json.dumps(proposed, indent=2))
        if args.save:
            _add_detected_workers(config, proposed)
            save(config, path, dry_run=args.dry_run)
        return 0

    from github_issue_worker.adapters.installations import Unavailable, resolve

    for worker in config.workers:
        try:
            resolved = resolve(worker, home)
            state = f"ok ({resolved.executable})"
        except Unavailable as unavailable:
            state = f"unavailable: {unavailable}"
        print(f"{worker.name:14} {worker.agent:12} {worker.account:24} {state}")
    return 0


def _drain(path: Path, args: argparse.Namespace, home: Path) -> int:
    """Have the running manager finish its work and exit, and wait until it is gone (F10.11).

    A manager with another PID is a new one, started by the service or by hand: not waited for.
    """
    locks = _dry_run_directory(args, home) / "locks" if args.dry_run else None
    running = manager_pid(path, locks)
    if running is None:
        print(f"no manager is running for {path}")
        return 0
    try:
        request_drain(_control_directory(args, home), path)
    except ControlError:
        if manager_pid(path, locks) == running:
            raise
        print("the manager has exited")  # it was on its way out already
        return 0
    print(
        f"the manager with PID {running} finishes its running work, starts nothing new and exits; "
        "waiting for it (Ctrl+C ends only the waiting)",
        flush=True,
    )
    try:
        while manager_pid(path, locks) == running:
            time.sleep(_DRAIN_WAIT_SECONDS)
    except KeyboardInterrupt:
        print("no longer waiting; the manager still exits when its work is done", file=sys.stderr)
        return 130
    print("the manager has exited")
    return 0


def _update(path: Path, args: argparse.Namespace, home: Path) -> int:
    """Install the newest nightly and start the manager again, or the version before (F10.12).

    Everything this needs is imported before the installation: a later import would load the new
    version's module into this process.
    """
    from github_issue_worker.adapters.gh_api import GhApi
    from github_issue_worker.adapters.manager_process import DrainInterrupted, ManagerProcess
    from github_issue_worker.adapters.package_install import PackageInstaller
    from github_issue_worker.application.dry_run import would
    from github_issue_worker.application.update import Outcome, Update, UpdateError
    from github_issue_worker.domain.nightly import newest_nightly
    from github_issue_worker.wiring import cache_dir

    def say(text: str) -> None:
        print(text, flush=True)

    try:
        config = load(path)  # a manager with a broken one would not come up again
        tool_home = account_home(config.manager.home) if config.manager.home else home
        releases = GhApi(home=tool_home).request("GET", f"repos/{REPOSITORY}/releases").body
        nightly = newest_nightly(releases)
        if nightly is None:
            raise UpdateError(f"{REPOSITORY} has no nightly to install")
        cache = _dry_run_directory(args, home) if args.dry_run else _dirs(args)[1]
        installer = PackageInstaller((cache or cache_dir(home)) / "update", tool_home)
        if args.dry_run:
            installer.check()
            if installer.is_installed(installer.fetch(nightly)):
                say(f"{nightly.tag} is installed already")
            else:
                would(f"drain the manager, install {nightly.tag}, start the manager again")
            return 0

        service: Service | None = None
        with contextlib.suppress(ServiceError):  # no service support on this system
            service = host_service(_service_name(path, home), home, dry_run=False)
        if service is not None and not service.status().installed:
            service = None
        command = [*_manager_command(args, path), *(["--no-ui"] if args.no_ui else [])]
        manager = ManagerProcess(
            path,
            _control_directory(args, home),
            lambda: _drain(path, args, home),
            command,
            service,
            say,
        )
        outcome = Update(installer, manager, say).run(nightly)
        if outcome is Outcome.UPDATED:
            say(f"{nightly.tag} is installed and the manager is running")
        elif outcome is Outcome.WENT_BACK:
            print(f"not updated to {nightly.tag}: the version before runs again", file=sys.stderr)
        return manager.wait() or (1 if outcome is Outcome.WENT_BACK else 0)
    except DrainInterrupted:
        print("not updated", file=sys.stderr)
        return 130
    except ConfigurationError as error:
        for problem in error.problems:
            print(f"{path}: {problem.path}: {problem.message}", file=sys.stderr)
    except (UpdateError, ServiceError, GitHubError, GhUnavailable, OSError) as error:
        print(str(error), file=sys.stderr)
    return 2


def _watch(
    config: Configuration,
    args: argparse.Namespace,
    home: Path,
    runtime_factory: RuntimeFactory,
    path: Path | None = None,
    *,
    once: bool = False,
    no_ui: bool = False,
) -> int:
    from github_issue_worker.adapters.process import terminate_all

    first_run = path is not None and not path.exists()
    if first_run and path is not None:
        # Found on the first start, not chosen: nothing runs until the user switches it on.
        _add_detected_workers(
            config, detect_workers(home, config.manager.portable_roots), enabled=False
        )
        save(config, path, dry_run=args.dry_run)

    runtime = runtime_factory(config, home, *_dirs(args))
    if first_run or getattr(args, "paused", False):
        # A first start waits for its configuration; a paused one stays paused until resumed.
        runtime.state.set_paused(True)
    # The login is proven by the adapter the manager polls through, not by a second `gh` (F0.5).
    try:
        runtime.api.request("GET", "user")
    except GhUnavailable:
        print(
            "gh cannot reach GitHub as your account: run 'gh auth login' and start again",
            file=sys.stderr,
        )
        return 2
    try:
        manager = runtime.manager()
    except WorkspaceError as error:
        print(f"cannot start: {error}", file=sys.stderr)
        return 2
    manager.start()
    stop = threading.Event()
    manager.stopping = stop.is_set
    manager.drain = stop.set
    # Apart from `stop`: after a drain the first signal still only asks, as without one.
    interrupted = threading.Event()

    def interrupt(signum: int, frame: object) -> None:
        if interrupted.is_set():
            terminate_all()
            raise SystemExit(130)
        interrupted.set()
        print(
            "stopping: no new work is claimed; Ctrl+C again to stop running agents", file=sys.stderr
        )
        stop.set()

    prev_int = signal.signal(signal.SIGINT, interrupt)
    prev_term = signal.signal(signal.SIGTERM, interrupt)
    try:
        control = (
            ControlServer(
                _control_directory(args, home),
                path,
                lambda repository: runtime.remove_repository(repository, path, manager),
                stop.set,
            )
            if path is not None
            else contextlib.nullcontext()
        )
        with control:
            count = len(manager.repositories)
            print(f"{NAME} {version()} as {runtime.manager_id}, watching {count} repositories")
            for row in manager.snapshot():
                print(f"  worker {row['worker']}: {'ok' if row['available'] else row['reason']}")
            if runtime.state.paused():
                print("  paused: nothing is claimed, labelled or started until you resume it")
            server = None
            if path is not None and not once and not no_ui:
                server = _start_ui(runtime, manager, path, open_browser=first_run)
            seen = _mtime(path)
            while not stop.is_set():
                try:
                    with getattr(runtime, "configuration_lock", contextlib.nullcontext()):
                        manager.tick()
                    if once or stop.is_set():
                        break
                    stop.wait(runtime.config.poll_interval.total_seconds())
                    seen = _reload_if_changed(runtime, manager, path, seen)
                except KeyboardInterrupt:
                    stop.set()
                    break
            while any(slot.busy for slot in manager.workers):
                # `stop` is already set: waiting on it would spin until the jobs finish.
                threading.Event().wait(_DRAIN_WAIT_SECONDS)
                manager.show_presence()
            if server is not None:
                server.stop()
            return 0
    finally:
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)


def _mtime(path: Path | None) -> float | None:
    try:
        return path.stat().st_mtime if path is not None else None
    except OSError:
        return None


def _reload_if_changed(
    runtime: Any, manager: Any, path: Path | None, seen: float | None
) -> float | None:
    """A change made in the file while the manager runs is applied like one from the UI (F0.7)."""
    current = _mtime(path)
    if path is None or current == seen:
        return seen
    try:
        runtime.apply(load(path), manager)
        logging.getLogger(__name__).info("configuration reloaded from %s", path)
    except (
        ConfigurationError,
        WorkspaceError,
        ClaimLost,
        ClaimStoreError,
        GitHubError,
        GhUnavailable,
        OSError,
    ) as error:
        logging.getLogger(__name__).error(
            "%s could not be applied, keeping the running configuration: %s", path, error
        )
        return seen
    return current


def _start_ui(runtime: Any, manager: Any, path: Path, open_browser: bool = False) -> Any:
    from github_issue_worker.ui.live import RuntimeBackend
    from github_issue_worker.ui.server import UiServer

    ui = runtime.config.ui
    server = UiServer(RuntimeBackend(runtime, manager, path, detect_workers), ui.bind, ui.port)
    if server.start(wait_for_port=60):
        print(f"  ui: {server.url}")
        if open_browser:
            with contextlib.suppress(Exception):
                webbrowser.open(server.url)
        return server
    print(
        f"  ui: {ui.bind}:{ui.port} is still taken; trying again every 15 s in the background",
        file=sys.stderr,
    )
    server.keep_trying(
        on_listening=lambda: logging.getLogger(__name__).info("ui: listening on %s", server.url)
    )
    return server


def _ui(args: argparse.Namespace) -> int:
    from github_issue_worker.ui.demo import DemoBackend
    from github_issue_worker.ui.server import UiServer, capture_screenshots

    if not args.demo:
        print("the UI is part of `watch`; `ui --demo` serves the demo fleet", file=sys.stderr)
        return 2
    if args.screenshots and args.dry_run:
        from github_issue_worker.application.dry_run import would
        from github_issue_worker.ui.server import SCREENSHOTS

        for name, _, _ in SCREENSHOTS:
            would(str(args.screenshots / name))
            print(args.screenshots / name)
        return 0
    if args.screenshots:
        for written in capture_screenshots(DemoBackend(), args.screenshots):
            print(written)
        return 0
    server = UiServer(DemoBackend(), "127.0.0.1", args.port)
    if not server.start():
        print(f"could not listen on port {args.port}", file=sys.stderr)
        return 2
    print(f"demo fleet at {server.url}; Ctrl+C to stop")
    with contextlib.suppress(KeyboardInterrupt):
        threading.Event().wait()
    server.stop()
    return 0


def _watched(config: Configuration, runtime: Runtime) -> list[RepositorySettings]:
    return watch_list(config, runtime.owned_repositories() if config.owners else ())


def _list(
    config: Configuration, args: argparse.Namespace, home: Path, runtime_factory: RuntimeFactory
) -> int:
    from github_issue_worker.application.repository_listing import RepositoryListing, render_list
    from github_issue_worker.domain.claim import ClaimPolicy

    if not config.repositories:
        print("no repositories watched")
        return 0
    runtime = runtime_factory(config, home, *_dirs(args))
    repositories = []
    for settings in _watched(config, runtime):
        watch = runtime.watch(settings)
        issues = tuple(watch.host.open_issues())
        stored = (watch.store.read(number) for number in watch.store.issues())
        repositories.append(
            RepositoryListing(
                settings.repository,
                runtime.state.poll_state(settings.repository).last_polled_at,
                issues,
                tuple(entry.claim for entry in stored if entry),
            )
        )
    fleet = config.fleet
    print(
        render_list(
            repositories,
            ClaimPolicy(fleet.claim_validity, fleet.claim_grace),
            runtime.api.clock.now(),
        ),
        end="",
    )
    return 0


def _status(
    config: Configuration, args: argparse.Namespace, home: Path, runtime_factory: RuntimeFactory
) -> int:
    from github_issue_worker.application.status import (
        RepositoryClaims,
        known_managers,
        render_status,
    )
    from github_issue_worker.domain.claim import ClaimPolicy
    from github_issue_worker.domain.issue import Issue
    from github_issue_worker.ports.github import GhUnavailable, GitHubError

    runtime = runtime_factory(config, home, *_dirs(args))
    repositories = []
    for settings in _watched(config, runtime):
        watch = runtime.watch(settings)
        store = watch.store
        stored = (store.read(number) for number in store.issues())
        claims = tuple(entry.claim for entry in stored if entry)
        unserved: tuple[Issue, ...] = ()
        try:
            unserved = tuple(
                issue for issue in watch.host.open_issues() if "worker:unserved" in issue.labels
            )
        except (GitHubError, GhUnavailable) as error:
            print(f"{settings.repository}: unserved issues unknown: {error}", file=sys.stderr)
        managers = known_managers(claims, runtime.manager_id)
        repositories.append(
            RepositoryClaims(settings.repository, claims, managers=managers, unserved=unserved)
        )
    fleet = config.fleet
    print(
        render_status(
            runtime.manager_id,
            runtime.slots,
            runtime.state.limited_until,
            repositories,
            ClaimPolicy(fleet.claim_validity, fleet.claim_grace),
            runtime.api.clock.now(),
            tuple(config.accounts),
            runtime.pacer.view,
        ),
        end="",
    )
    return 0


def _release(config: Configuration, args: argparse.Namespace, home: Path) -> int:
    from github_issue_worker.application.coordinator import ClaimHandle
    from github_issue_worker.wiring import build_runtime

    repository, number = normalize_issue(args.issue)
    runtime = build_runtime(config, home, *_dirs(args), dry_run=args.dry_run)
    watch = runtime.watch(settings_for(config, repository))
    stored = watch.store.read(number)
    if stored is None or not stored.claim.state.holds:
        print(f"{repository}#{number} holds no claim")
        return 0
    if stored.claim.leader is not None:
        print(f"worked with {repository}#{stored.claim.leader}; release that one", file=sys.stderr)
        return 1
    if stored.claim.holder.manager != runtime.manager_id and not args.force:
        print(
            f"claimed by {stored.claim.holder}; use --force to release another manager's claim",
            file=sys.stderr,
        )
        return 1
    watch.coordinator.release(ClaimHandle(stored.version, stored.claim), step="released")
    print(f"released {repository}#{number}")
    return 0


def _work(config: Configuration, args: argparse.Namespace, home: Path) -> int:
    from github_issue_worker.domain.claim import Holder
    from github_issue_worker.domain.issue import branch_name
    from github_issue_worker.domain.work import RunKind
    from github_issue_worker.wiring import build_runtime

    repository, number = normalize_issue(args.issue)
    runtime = build_runtime(config, home, *_dirs(args), dry_run=args.dry_run)
    watch = runtime.watch(settings_for(config, repository))
    slots = [s for s in runtime.slots if s.available and (args.worker in (None, s.name))]
    if not slots:
        print("no available worker", file=sys.stderr)
        return 1
    slot = min(slots, key=lambda s: s.priority)
    issue = watch.host.issue(number)
    stored = watch.store.read(number)
    if stored is not None and stored.claim.leader is not None:
        print(f"worked with {repository}#{stored.claim.leader}; work that one", file=sys.stderr)
        return 1
    branch = stored.claim.branch if stored else branch_name(issue)
    handle = watch.coordinator.claim(number, Holder(runtime.manager_id, slot.name), branch)
    if handle is None:
        print(f"{repository}#{number} is claimed by someone else", file=sys.stderr)
        return 1
    kind = RunKind.CONTINUATION if stored else RunKind.FIRST
    comments = tuple(watch.host.comments(number))
    verdict = runtime.run_issue(watch, slot, handle, issue, comments, kind)
    print(f"{repository}#{number}: {verdict.kind} {verdict.detail}")
    return (
        0
        if verdict.kind
        in ("merged", "needs-input", "awaiting-review", "handed-over", "paused", "waiting")
        else 1
    )


def _service_name(path: Path, home: Path) -> str:
    """Each configuration has its own manager."""
    if configuration_identity(path) == configuration_identity(default_path(home=home)):
        return SERVICE
    return f"{SERVICE}-{configuration_identity(path)[:8]}"


def _manager_command(args: argparse.Namespace, path: Path) -> list[str]:
    """`watch` as another process, with the options given to this one.

    It names the interpreter, so an update in place is picked up by a restart. -P: never import
    from the working directory, which is the account's home for the service.
    """
    command = [sys.executable, "-P", "-m", "github_issue_worker", "--config", str(path)]
    for option, directory in (("--state-dir", args.state_dir), ("--cache-dir", args.cache_dir)):
        if directory:
            command += [option, str(directory.absolute())]
    if args.verbose:
        command.append("--verbose")
    return [*command, "watch"]


def _service(args: argparse.Namespace, path: Path, home: Path) -> int:
    path = path.absolute()
    name = _service_name(path, home)
    service = host_service(name, home, dry_run=args.dry_run)
    if args.action == "install":
        notes = service.install(
            ServiceDefinition(
                name,
                tuple(_manager_command(args, path)),
                str(path),
                str(home),
                os.environ.get("PATH", ""),
                windows_user(os.environ),
                memory_limit(args.memory_high),
                memory_limit(args.memory_max),
            )
        )
        print("\n".join((f"installed {name}", *(f"  {note}" for note in notes))))
        return 0
    if args.action == "remove":
        print(f"removed {name}" if service.remove() else f"{name} is not installed")
        return 0
    status = service.status()
    print(f"{name}: {'installed' if status.installed else 'not installed'}")
    for detail in status.details:
        print(f"  {detail}")
    return 0 if status.running else 1


def _run_service(args: argparse.Namespace, path: Path, home: Path) -> int:
    try:
        return _service(args, path, home)
    except (ServiceError, ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2


def _build_runtime(dry_run: bool) -> RuntimeFactory:
    from github_issue_worker.wiring import build_runtime

    def build(config: Configuration, home: Path, state: Path | None, cache: Path | None) -> Runtime:
        return build_runtime(config, home, state, cache, dry_run=dry_run)

    return build


def _dirs(args: argparse.Namespace) -> tuple[Path | None, Path | None]:
    """Explicit directories, else the configuration's own; the default one keeps the base dirs."""
    from github_issue_worker.wiring import cache_dir, state_dir

    path, home = args.config_path, args.home
    scope = None
    if configuration_identity(path) != configuration_identity(default_path(home=home)):
        scope = Path("configurations") / configuration_identity(path)[:16]
    state = args.state_dir / "state.json" if args.state_dir else None
    if state is None and scope is not None:
        state = state_dir(home) / scope / "state.json"
    cache = args.cache_dir or (cache_dir(home) / scope if scope is not None else None)
    return state, cache


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="github-issue-worker", description=f"{NAME} {version()}")
    parser.add_argument("-V", "--version", action="version", version=f"{NAME} {version()}")
    parser.add_argument("--config", type=Path, help="configuration file (default: platform path)")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    parser.add_argument("--state-dir", type=Path, help="local state (default: ~/.local/state/...)")
    parser.add_argument(
        "--cache-dir", type=Path, help="clones and worktrees (default: ~/.cache/...)"
    )
    parser.add_argument("--dry-run", action="store_true", help=_DRY_RUN_HELP)
    commands = parser.add_subparsers(dest="command", required=True)

    add = commands.add_parser("add", help="watch a repository you can push to")
    add.add_argument("repository")
    remove = commands.add_parser(
        "remove", help="checkpoint local work, release claims and stop watching"
    )
    remove.add_argument("repository")
    commands.add_parser(
        "list", help="watched repositories: last poll, state counts and current issues"
    )

    workers = commands.add_parser("workers", help="list workers, or detect agent installations")
    workers.add_argument(
        "--detect", action="store_true", help="propose one worker per installation"
    )
    workers.add_argument(
        "--save", action="store_true", help="with --detect: add them to the config"
    )

    ownership_help = (
        "Only one manager may run per configuration on this machine. "
        "A duplicate exits with a diagnostic containing the existing manager PID."
    )
    watch = commands.add_parser(
        "watch", help="run the manager until stopped", description=ownership_help
    )
    watch.add_argument("--once", action="store_true", help="one poll-and-work pass, then exit")
    watch.add_argument("--no-ui", action="store_true", help="do not serve the local UI")
    watch.add_argument(
        "--paused",
        action="store_true",
        help="start paused: poll and show, but claim, label and start nothing until resumed",
    )
    watch.add_argument(
        "--drain",
        action="store_true",
        help="have the running manager finish its work, start nothing new and exit; wait for it",
    )
    watch.add_argument(
        "--update",
        action="store_true",
        help="drain the running manager, install the newest nightly and start it again; "
        "back to the version before when the new one does not come up",
    )
    watch.add_argument("--config", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    watch.add_argument(
        "-v", "--verbose", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS
    )
    watch.add_argument("--state-dir", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    watch.add_argument("--cache-dir", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    once = commands.add_parser(
        "once", help="one poll-and-work pass, then exit (for cron)", description=ownership_help
    )
    once.add_argument("--config", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    once.add_argument(
        "-v", "--verbose", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS
    )
    once.add_argument("--state-dir", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    once.add_argument("--cache-dir", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    ui = commands.add_parser("ui", help="serve the demo fleet, or capture its screenshots")
    ui.add_argument("--demo", action="store_true", help="serve fixed, believable sample data")
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument("--screenshots", type=Path, help="write a PNG of every page to this directory")

    work = commands.add_parser("work", help="work one issue now")
    work.add_argument("issue", help="owner/repo#n or an issue URL")
    work.add_argument("--worker", help="the worker to use (default: the preferred available one)")

    release = commands.add_parser("release", help="release a claim with a checkpoint")
    release.add_argument("issue")
    release.add_argument("--force", action="store_true", help="also another manager's claim")

    commands.add_parser("status", help="workers, accounts and claims")

    service = commands.add_parser(
        "service", help="run the manager as a systemd user unit or a Windows scheduled task"
    )
    service.add_argument("action", choices=("install", "remove", "status"))
    service.add_argument(
        "--memory-high",
        default=DEFAULT_MEMORY_HIGH,
        help="Linux: slow the manager and its agents down above this (default: 70%% of the memory)",
    )
    service.add_argument(
        "--memory-max",
        default=DEFAULT_MEMORY_MAX,
        help="Linux: kill the process using the most above this (default: 80%% of the memory)",
    )
    for command in commands.choices.values():
        # After the command's name too, without overriding one given before it.
        command.add_argument(
            "--dry-run", action="store_true", default=argparse.SUPPRESS, help=_DRY_RUN_HELP
        )
    return parser


def main(
    argv: Sequence[str] | None = None,
    host_factory: HostFactory | None = None,
    home: Path | None = None,
    runtime_factory: RuntimeFactory | None = None,
) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    home = home or account_home()
    path = args.config or default_path(home=home)
    args.config_path, args.home = path, home
    draining = args.command == "watch" and args.drain
    if draining and (args.once or args.paused or args.no_ui):
        parser.error("--drain ends the running manager; it takes no option of a starting one")
    updating = args.command == "watch" and args.update
    if updating and (args.once or args.paused or args.drain):
        parser.error("--update takes no other option of watch than --no-ui")
    try:
        if updating:
            return _update(path.resolve(), args, home)
        if draining:
            return _drain(path.resolve(), args, home)  # also with a broken configuration
        if args.command in {"watch", "once"}:
            locks = _dry_run_directory(args, home) / "locks" if args.dry_run else None
            with manager_lock(path, locks) as target:
                # Use the exact target locked, even if a symlink is retargeted during startup.
                return _run_command(args, parser, target, home, host_factory, runtime_factory)
        return _run_command(args, parser, path, home, host_factory, runtime_factory)
    except (ManagerLockError, ControlError) as error:
        print(str(error), file=sys.stderr)
        return 2


def _run_command(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
    path: Path,
    home: Path,
    host_factory: HostFactory | None,
    runtime_factory: RuntimeFactory | None,
) -> int:
    if args.command == "service" and args.action != "install":
        return _run_service(args, path, home)  # also with a configuration that is broken
    try:
        config = load(path)
    except ConfigurationError as error:
        for problem in error.problems:
            print(f"{path}: {problem.path}: {problem.message}", file=sys.stderr)
        return 2

    if args.command == "service":
        return _run_service(args, path, home)

    def hosts(repository: str) -> _Host:
        from github_issue_worker.adapters.gh_api import GhApi
        from github_issue_worker.application.github_host import GitHubHost

        return GitHubHost(GhApi(home=home), repository, dry_run=args.dry_run)

    try:
        if args.command == "add":
            return _add(config, path, args, host_factory or hosts)
        if args.command == "remove":
            return _remove(path, args, home, runtime_factory or _build_runtime(args.dry_run))
        if args.command == "list":
            return _list(config, args, home, runtime_factory or _build_runtime(args.dry_run))
        if args.command == "workers":
            return _workers(config, path, args, home)
        if args.command == "watch":
            with ControlLease(_control_directory(args, home)):
                return _watch(
                    config,
                    args,
                    home,
                    runtime_factory or _build_runtime(args.dry_run),
                    path,
                    once=args.once,
                    no_ui=args.no_ui,
                )
        if args.command == "once":
            with ControlLease(_control_directory(args, home)):
                return _watch(
                    config,
                    args,
                    home,
                    runtime_factory or _build_runtime(args.dry_run),
                    path,
                    once=True,
                    no_ui=True,
                )
        if args.command == "ui":
            return _ui(args)
        if args.command == "status":
            return _status(config, args, home, runtime_factory or _build_runtime(args.dry_run))
        if args.command == "release":
            return _release(config, args, home)
        if args.command == "work":
            with ControlLease(_control_directory(args, home)):
                return _work(config, args, home)
    except (
        ValueError,
        ConfigurationError,
        ControlError,
        WorkspaceError,
        ClaimLost,
        ClaimStoreError,
        GitHubError,
        GhUnavailable,
        OSError,
    ) as error:
        print(str(error), file=sys.stderr)
        return 2
    parser.error(f"unknown command {args.command}")
    return 2
