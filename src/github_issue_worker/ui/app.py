"""The UI's routes (F14.1 to F14.9). Pages read a `Backend`; every change goes through it."""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import asdict
from itertools import islice
from typing import Annotated, Any
from urllib.parse import parse_qsl, quote

from fastapi import FastAPI, Query, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from pydantic import BaseModel

from github_issue_worker.application.history import SplitBy
from github_issue_worker.application.repository_suggestions import suggest
from github_issue_worker.cli import normalize_repository
from github_issue_worker.configuration import (
    AccountSettings,
    Configuration,
    ConfigurationError,
    ExecutableInstallation,
    OwnerSettings,
    RepositorySettings,
    WorkerSettings,
    validate,
)
from github_issue_worker.ui import pages
from github_issue_worker.ui.forms import (
    REPOSITORY_FIELDS,
    FormField,
    apply_form,
    areas_from,
    fields_of,
)
from github_issue_worker.ui.model import ActionError, Backend
from github_issue_worker.watch_list import is_covered, without

COOKIE = "ghiw_token"


def _account(config: Configuration, index: int, submitted: Mapping[str, str]) -> dict[str, Any]:
    """Row ``index`` of the accounts table; a renamed account keeps its settings."""
    prefix = f"accounts[{index}]."
    current = next(islice(config.accounts.values(), index, None), AccountSettings())
    form = {key[len(prefix) :]: v for key, v in submitted.items() if key.startswith(prefix)}
    fields = [f for f in fields_of(AccountSettings) if f.path in form]
    return apply_form(_dump(current), fields, form, AccountSettings(), current)


def _settings_fields() -> list[Any]:
    return fields_of(Configuration, skip=frozenset({"workers", "repositories", "accounts"}))


def _problems(error: ConfigurationError) -> tuple[list[str], frozenset[str]]:
    return (
        [f"{problem.path}: {problem.message}" for problem in error.problems],
        frozenset(problem.path for problem in error.problems),
    )


def _dump(config: BaseModel) -> dict[str, Any]:
    return config.model_dump(mode="json", by_alias=True, exclude_unset=True)


def _prefer(data: dict[str, Any], old: str, new: str | None) -> None:
    """The areas that prefer a worker follow it to its new name, or prefer none (F3.12)."""
    for repository in data.get("repositories", []):
        for area in repository.get("areas", []):
            if area.get("worker") == old:
                area["worker"] = new


def create_app(backend: Backend) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def require_token(request: Request, call_next: Any) -> Any:
        token = backend.config().ui.token
        if token:
            given = request.query_params.get("token") or request.cookies.get(COOKIE) or ""
            if not secrets.compare_digest(given, token):
                return PlainTextResponse("A token is required: open this page with ?token=...", 401)
            response = await call_next(request)
            if request.query_params.get("token"):
                response.set_cookie(COOKIE, token, httponly=True, samesite="strict")
            return response
        return await call_next(request)

    async def form(request: Request) -> dict[str, str]:
        raw = (await request.body()).decode("utf-8")
        return dict(parse_qsl(raw, keep_blank_values=True))

    def back(path: str, notice: str = "") -> RedirectResponse:
        joint = "&" if "?" in path else "?"
        target = f"{path}{joint}notice={quote(notice)}" if notice else path
        return RedirectResponse(target, status_code=303)

    def referred(request: Request) -> str:
        """The page a request came from, so an action returns there."""
        referer = request.headers.get("referer", "")
        return "/" + referer.split("://", 1)[-1].partition("/")[2].split("?", 1)[0]

    @app.exception_handler(ActionError)
    async def refused(request: Request, error: ActionError) -> RedirectResponse:
        """A refused action returns to the page it came from with the reason, never a 500."""
        return back(referred(request), str(error))

    def proven(config: Configuration, name: str) -> None:
        """Only a worker whose installation answers ``--version`` is saved (F15.9)."""
        worker = next((w for w in config.workers if w.name == name), None)
        if worker is not None:
            backend.check_worker(worker)

    def save(data: dict[str, Any]) -> Configuration:
        config = validate(data)
        backend.save_config(config)
        return config

    # --- pages -----------------------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def issues(fragment: int = 0, notice: str = "") -> str:
        snapshot = backend.snapshot()
        if fragment:
            return pages.issues_fragment(snapshot)
        return pages.issues_page(snapshot, notice)

    @app.get("/workers", response_class=HTMLResponse)
    def workers(
        fragment: int = 0,
        notice: str = "",
        by: SplitBy = "model",
        days: Annotated[int, Query(ge=7, le=366)] = 30,
        time: SplitBy = "model",
        total: pages.TotalView = "lines",
        flight: pages.FlightView = "compressed",
    ) -> str:
        snapshot = backend.snapshot()
        view = pages.CockpitView(by=by, days=days, time=time, total=total, flight=flight)
        colors = backend.config().model_colors
        if fragment:
            return pages.cockpit_fragment(snapshot, backend.history(), view, colors)
        return pages.cockpit_page(snapshot, backend.history(), view, notice, colors)

    @app.get("/repositories", response_class=HTMLResponse)
    def repositories(notice: str = "") -> str:
        return pages.repositories_page(backend.snapshot(), backend.config(), notice)

    @app.get("/fleet", response_class=HTMLResponse)
    def fleet(fragment: int = 0, notice: str = "") -> str:
        snapshot = backend.snapshot()
        return pages.fleet_fragment(snapshot) if fragment else pages.fleet_page(snapshot, notice)

    @app.get("/settings", response_class=HTMLResponse)
    def settings(notice: str = "") -> str:
        return pages.settings_page(
            backend.snapshot().manager_id,
            backend.config(),
            notice,
            paused=backend.paused(),
            draining=backend.draining(),
        )

    @app.get("/events", response_class=PlainTextResponse)
    def events() -> str:
        """A digest of what the live pages show; it changes when they should refresh.

        A short request the page polls, not a stream: a stream per open tab used up the
        browser's few connections per host, so a click on any button waited forever. A plain
        ``def`` runs in the thread pool, so a slow snapshot never stalls the server's loop.
        """
        snapshot = backend.snapshot()
        return hashlib.sha1(
            repr((snapshot.workers, snapshot.claims, snapshot.repositories)).encode()
        ).hexdigest()

    # --- settings --------------------------------------------------------------------------------

    @app.post("/settings", response_class=HTMLResponse, response_model=None)
    async def save_settings(request: Request) -> Any:
        submitted = await form(request)
        config = backend.config()
        data = apply_form(_dump(config), _settings_fields(), submitted, Configuration(), config)
        accounts: dict[str, Any] = {}
        index = 0
        while f"accounts[{index}].name" in submitted:
            name = submitted[f"accounts[{index}].name"].strip()
            if name and submitted.get(f"accounts[{index}].remove") != "true":
                accounts[name] = _account(config, index, submitted)
            index += 1
        if accounts or config.accounts:
            data["accounts"] = accounts
        try:
            save(data)
        except ConfigurationError as error:
            problems, paths = _problems(error)
            return HTMLResponse(
                pages.settings_page(
                    backend.snapshot().manager_id,
                    config,
                    problems=problems,
                    error_paths=paths,
                    submitted=submitted,
                    paused=backend.paused(),
                    draining=backend.draining(),
                ),
                status_code=422,
            )
        return back("/settings", "Settings saved and applied.")

    # --- repositories ----------------------------------------------------------------------------

    @app.get("/repositories/suggest")
    def suggest_repositories(q: str = "") -> JSONResponse:
        watched = [r.repository for r in backend.config().named]
        found = suggest(backend.pushable_repositories(), watched, q.strip())
        return JSONResponse({"kind": found.kind, "items": list(found.items)})

    @app.post("/repositories/add", response_class=HTMLResponse, response_model=None)
    async def add_repository(request: Request) -> Any:
        submitted = await form(request)
        config = backend.config()
        try:
            name = normalize_repository(submitted.get("repository", ""))
            backend.check_repository(name)
        except (ValueError, ActionError) as error:
            return HTMLResponse(
                pages.repositories_page(backend.snapshot(), config, problems=[str(error)]), 422
            )
        if name not in {r.repository for r in config.named}:
            data = _dump(config)
            data["repositories"] = [*data.get("repositories", []), {"repository": name}]
            save(data)
        return back("/repositories", f"Watching {name}.")

    @app.post("/repositories/remove")
    async def remove_repository(request: Request) -> RedirectResponse:
        name = (await form(request)).get("repository", "")
        save(_dump(without(backend.config(), name)))
        return back("/repositories", f"No longer watching {name}.")

    @app.post("/repositories/save", response_class=HTMLResponse, response_model=None)
    async def save_repository(request: Request) -> Any:
        submitted = await form(request)
        name = submitted.get("repository", "")
        config = backend.config()
        data = _dump(config)
        repositories = data.setdefault("repositories", [])
        blank = RepositorySettings(repository=name)
        own = next((r for r in config.named if r.repository == name), None)
        if own is None:  # watched through its owner so far (F1.7)
            if not is_covered(config, name):
                return back("/repositories")
            repositories.append({"repository": name})
        position = config.repositories.index(own) if own else -1
        repositories[position] = apply_form(
            repositories[position], REPOSITORY_FIELDS, submitted, blank, own or blank
        )
        areas = areas_from(submitted)
        if areas is not None:
            repositories[position].pop("areas", None)
            if areas:
                repositories[position]["areas"] = areas
        if own is None and repositories[-1] == {"repository": name}:
            repositories.pop()  # nothing overridden: the owner's entry goes on standing for it
        try:
            save(data)
        except ConfigurationError as error:
            problems, _ = _problems(error)
            return HTMLResponse(
                pages.repositories_page(backend.snapshot(), config, problems=problems), 422
            )
        return back("/repositories", f"Overrides of {name} saved.")

    @app.post("/repositories/owner/add", response_class=HTMLResponse, response_model=None)
    async def add_owner(request: Request) -> Any:
        name = (await form(request)).get("owner", "").strip()
        config = backend.config()
        problems: list[str] = []
        if name.casefold() not in {entry.owner.casefold() for entry in config.owners}:
            data = _dump(config)
            data["repositories"] = [*data.get("repositories", []), {"owner": name}]
            try:
                validate(data)
                backend.check_owner(name)
                save(data)
            except ConfigurationError as error:
                problems, _ = _problems(error)
            except ActionError as error:
                problems = [str(error)]
        if problems:
            return HTMLResponse(
                pages.repositories_page(backend.snapshot(), config, problems=problems), 422
            )
        return back("/repositories", f"Watching the repositories of {name}.")

    @app.post("/repositories/owner/save", response_class=HTMLResponse, response_model=None)
    async def save_owner(request: Request) -> Any:
        submitted = await form(request)
        config = backend.config()
        entry = next((o for o in config.owners if o.owner == submitted.get("owner")), None)
        if entry is None:
            return back("/repositories")
        data = _dump(config)
        position = config.repositories.index(entry)
        data["repositories"][position] = apply_form(
            data["repositories"][position],
            pages.OWNER_FIELDS,
            submitted,
            OwnerSettings(owner=entry.owner),
            entry,
        )
        try:
            save(data)
        except ConfigurationError as error:
            problems, _ = _problems(error)
            return HTMLResponse(
                pages.repositories_page(backend.snapshot(), config, problems=problems), 422
            )
        return back("/repositories", f"Settings of {entry.owner} saved.")

    @app.post("/repositories/owner/remove")
    async def remove_owner(request: Request) -> RedirectResponse:
        name = (await form(request)).get("owner", "")
        data = _dump(backend.config())
        data["repositories"] = [r for r in data.get("repositories", []) if r.get("owner") != name]
        save(data)
        return back("/repositories", f"No longer watching all repositories of {name}.")

    # --- workers ---------------------------------------------------------------------------------

    def worker_data(submitted: dict[str, str]) -> dict[str, Any]:
        data: dict[str, Any] = apply_form(
            {}, pages.WORKER_FIELDS, submitted, _blank_worker(), _blank_worker()
        )
        data["name"] = submitted.get("name", "").strip()
        data["agent"] = submitted.get("agent", "")
        data["account"] = submitted.get("account", "")
        kind = submitted.get("installation.type", "path")
        installation: dict[str, Any] = {"type": kind}
        if kind == "executable":
            installation["path"] = submitted.get("installation.path", "")
            blank = ExecutableInstallation(type="executable", path="")
            env = apply_form(
                {},
                [FormField("env", "", "env")],
                {"env": submitted.get("installation.env", "")},
                blank,
                blank,
            )
            installation["env"] = env.get("env", {})
        if (
            kind in ("claudecodeportable", "claudelocal")
            and submitted.get("installation.root", "").strip()
        ):
            installation["root"] = submitted["installation.root"].strip()
        if kind == "claudecodeportable" and submitted.get("installation.profile", "").strip():
            installation["profile"] = submitted["installation.profile"].strip()
        data["installation"] = installation
        return data

    @app.get("/workers/new", response_class=HTMLResponse)
    def new_worker(root: str = "", notice: str = "") -> str:
        config = backend.config()
        return pages.worker_page(
            backend.snapshot().manager_id,
            config,
            None,
            backend.detect_workers(),
            paused=backend.paused(),
            draining=backend.draining(),
            root=root.strip(),
            profiles=backend.portable_profiles(root.strip()) if root.strip() else None,
            notice=notice,
        )

    def add_found(found: Mapping[str, Any]) -> str:
        """Add one more worker of a found installation; refused unless it was proven (F15.9)."""
        if "problem" in found:
            raise ActionError(f"Not added: {found['problem']}")
        worker = {k: v for k, v in found.items() if k not in ("version", "problem")}
        data = _dump(backend.config())
        names = {w["name"] for w in data.get("workers", [])}
        base, suffix = str(worker["name"]), 2
        while worker["name"] in names:
            worker["name"] = f"{base}-{suffix}"
            suffix += 1
        data.setdefault("accounts", {}).setdefault(worker["account"], {})
        data["workers"] = [*data.get("workers", []), worker]
        save(data)
        return str(worker["name"])

    @app.post("/workers/add-portable")
    async def add_portable(request: Request) -> RedirectResponse:
        submitted = await form(request)
        root, profile = submitted.get("root", "").strip(), submitted.get("profile", "")
        found = next(
            (p for p in backend.portable_profiles(root) if _profile_of(p) == profile), None
        )
        if found is None:
            raise ActionError(f"Not added: {root} has no profile {profile}")
        name = add_found(found)
        return back(
            f"/workers/new?root={quote(root)}",
            f"Worker {name} added; it runs one issue at a time. Add again for one more.",
        )

    @app.post("/workers/remember-root")
    async def remember_root(request: Request) -> RedirectResponse:
        root = (await form(request)).get("root", "").strip()
        data = _dump(backend.config())
        roots = data.setdefault("manager", {}).setdefault("portableRoots", [])
        if root and root not in roots:
            roots.append(root)
            save(data)
        return back(f"/workers/new?root={quote(root)}", f"Agents in {root} are found from now on.")

    @app.get("/browse")
    def browse(path: str = "", drives: bool = False) -> JSONResponse:
        """The folders below ``path``, for the add page's folder browser (F14.4)."""
        return JSONResponse(asdict(backend.browse(path, drives)))

    @app.post("/workers/add-detected")
    async def add_detected(request: Request) -> RedirectResponse:
        index = int((await form(request)).get("index", "-1"))
        detected = backend.detect_workers()
        if not 0 <= index < len(detected):
            return back("/workers/new")
        name = add_found(detected[index])
        return back("/", f"Worker {name} added.")

    @app.post("/workers/new", response_class=HTMLResponse, response_model=None)
    async def create_worker(request: Request) -> Any:
        submitted = await form(request)
        data = _dump(backend.config())
        data["workers"] = [*data.get("workers", []), worker_data(submitted)]
        try:
            proven(validate(data), submitted.get("name", ""))
            save(data)
        except (ConfigurationError, ActionError) as error:
            problems = (
                _problems(error)[0] if isinstance(error, ConfigurationError) else [str(error)]
            )
            return HTMLResponse(
                pages.worker_page(
                    backend.snapshot().manager_id,
                    backend.config(),
                    None,
                    backend.detect_workers(),
                    problems,
                    paused=backend.paused(),
                    draining=backend.draining(),
                ),
                422,
            )
        return back("/", f"Worker {submitted.get('name', '')} added.")

    @app.get("/workers/{name}", response_class=HTMLResponse)
    def edit_worker(name: str) -> Any:
        config = backend.config()
        worker = next((w for w in config.workers if w.name == name), None)
        if worker is None:
            return back("/")
        return pages.worker_page(
            backend.snapshot().manager_id,
            config,
            worker,
            paused=backend.paused(),
            draining=backend.draining(),
        )

    @app.post("/workers/{name}", response_class=HTMLResponse, response_model=None)
    async def update_worker(name: str, request: Request) -> Any:
        submitted = await form(request)
        config = backend.config()
        data = _dump(config)
        data["workers"] = [
            worker_data(submitted) if w["name"] == name else w for w in data.get("workers", [])
        ]
        _prefer(data, name, submitted.get("name", "").strip())
        try:
            proven(validate(data), submitted.get("name", name))
            save(data)
        except (ConfigurationError, ActionError) as error:
            problems = (
                _problems(error)[0] if isinstance(error, ConfigurationError) else [str(error)]
            )
            worker = next(w for w in config.workers if w.name == name)
            return HTMLResponse(
                pages.worker_page(
                    backend.snapshot().manager_id,
                    config,
                    worker,
                    None,
                    problems,
                    paused=backend.paused(),
                    draining=backend.draining(),
                ),
                422,
            )
        return back("/", f"Worker {submitted.get('name', name)} saved.")

    @app.post("/workers/{name}/remove")
    def remove_worker(name: str) -> RedirectResponse:
        data = _dump(backend.config())
        data["workers"] = [w for w in data.get("workers", []) if w["name"] != name]
        _prefer(data, name, None)
        save(data)
        return back("/", f"Worker {name} removed; its issue goes back to the queue.")

    def came_from(request: Request) -> str:
        """Back to the page the action was taken on: Issues, Workers or a log."""
        referer = request.headers.get("referer", "")
        path = "/" + referer.split("://", 1)[-1].split("/", 1)[-1] if "://" in referer else ""
        path = path.split("?", 1)[0]
        return path if path in ("/", "/workers") or path.endswith("/log") else "/workers"

    @app.post("/pause")
    def pause_all(request: Request) -> RedirectResponse:
        backend.set_paused(True)
        return back(referred(request), "Paused: nothing new is claimed, labelled or started.")

    @app.post("/resume")
    def resume_all(request: Request) -> RedirectResponse:
        backend.set_paused(False)
        return back(referred(request), "Resumed: issues are claimed and worked again.")

    @app.post("/drain", response_class=HTMLResponse)
    def drain() -> str:
        # The answer itself, no redirect: a manager with nothing to finish is gone before the
        # browser could follow one.
        backend.drain()
        return pages.draining_page(backend.snapshot())

    @app.post("/workers/{name}/pause")
    def pause_worker(name: str, request: Request) -> RedirectResponse:
        backend.set_worker_enabled(name, False)
        return back(came_from(request), f"{name} takes no new issue until resumed.")

    @app.post("/workers/{name}/resume")
    def resume_worker(name: str, request: Request) -> RedirectResponse:
        backend.set_worker_enabled(name, True)
        return back(came_from(request), f"{name} takes issues again.")

    @app.post("/workers/{name}/approve-ci")
    def approve_ci(name: str, request: Request) -> RedirectResponse:
        try:
            backend.approve_ci(name)
        except ActionError as error:
            return back(came_from(request), str(error))
        return back(came_from(request), f"CI of {name}'s pull request was approved and starts now.")

    @app.post("/workers/{name}/stop", response_class=HTMLResponse, response_model=None)
    def stop_worker(name: str, request: Request) -> Any:
        try:
            backend.stop_worker(name)
        except ActionError as error:
            return HTMLResponse(pages.issues_page(backend.snapshot(), problems=[str(error)]), 422)
        return back(
            came_from(request),
            f"{name} was stopped and is paused; its issue is free for other workers.",
        )

    @app.post("/workers/{name}/open", response_class=HTMLResponse, response_model=None)
    def open_worktree(name: str, request: Request) -> Any:
        try:
            backend.open_worktree(name)
        except ActionError as error:
            return back(came_from(request), str(error))
        return back(came_from(request), f"The worktree of {name} is open in the file manager.")

    @app.get("/workers/{name}/log", response_class=HTMLResponse, response_model=None)
    def worker_log(name: str, fragment: int = 0) -> Any:
        snapshot = backend.snapshot()
        worker = next((w for w in snapshot.workers if w.name == name), None)
        if worker is None:
            return back("/workers")
        text = backend.log(name)
        return pages.log_fragment(text) if fragment else pages.log_page(snapshot, worker, text)

    # --- one issue -------------------------------------------------------------------------------

    def issue_page(
        repository: str, number: int, problems: list[str], status: int = 422
    ) -> HTMLResponse:
        snapshot = backend.snapshot()
        detail = backend.issue(repository, number)
        if detail is None:
            return HTMLResponse(pages.issues_page(snapshot, problems=problems), status)
        return HTMLResponse(
            pages.issue_page(
                snapshot.manager_id,
                detail,
                snapshot.now,
                backend.pull_request(repository, number),
                problems=problems,
                paused=snapshot.paused,
                draining=snapshot.draining,
            ),
            status,
        )

    @app.get("/issues/{owner}/{name}/{number}", response_class=HTMLResponse, response_model=None)
    def issue(owner: str, name: str, number: int, fragment: int = 0, notice: str = "") -> Any:
        repository = f"{owner}/{name}"
        detail = backend.issue(repository, number)
        if detail is None:
            return back("/", f"{repository}#{number} is not an open or claimed watched issue.")
        snapshot = backend.snapshot()
        if fragment:
            return pages.issue_fragment(detail, snapshot.now)
        return pages.issue_page(
            snapshot.manager_id,
            detail,
            snapshot.now,
            backend.pull_request(repository, number),
            notice,
            paused=snapshot.paused,
            draining=snapshot.draining,
        )

    @app.post("/issues/{owner}/{name}/{number}/skip", response_model=None)
    def skip_issue(owner: str, name: str, number: int) -> Any:
        repository = f"{owner}/{name}"
        try:
            backend.skip(repository, number)
        except ActionError as error:
            return issue_page(repository, number, [str(error)])
        return back(
            pages.issue_href(repository, number),
            f"{repository}#{number} is labelled worker:skip: no worker takes it, and a run in "
            "progress stops at its next checkpoint.",
        )

    @app.post("/issues/{owner}/{name}/{number}/release", response_model=None)
    async def release_issue(owner: str, name: str, number: int, request: Request) -> Any:
        repository = f"{owner}/{name}"
        reference = f"{repository}#{number}"
        detail = backend.issue(repository, number)
        if detail is None:
            return back("/", f"{reference} is not an open or claimed watched issue.")
        claim = detail.claim
        if claim is None or not detail.held:
            return issue_page(repository, number, [f"{reference} holds no claim."])
        try:
            if claim.mine and detail.log_worker:
                backend.stop_worker(detail.log_worker)
                done = (
                    f"{detail.log_worker} was stopped and is paused; {reference} is free for "
                    "other workers."
                )
            elif claim.mine:
                backend.release(repository, number, False)
                done = f"Released {reference}."
            else:
                confirm = (await form(request)).get("confirm", "")
                if confirm.strip() != reference:
                    return issue_page(
                        repository,
                        number,
                        [f"Type {reference} exactly to release another manager's claim."],
                    )
                backend.release(repository, number, True)
                done = f"Released {reference}."
        except ActionError as error:
            return issue_page(repository, number, [str(error)])
        return back(pages.issue_href(repository, number), done)

    # --- claims ----------------------------------------------------------------------------------

    @app.post("/claims/release", response_class=HTMLResponse, response_model=None)
    async def release(request: Request) -> Any:
        submitted = await form(request)
        repository = submitted.get("repository", "")
        issue = int(submitted.get("issue", "0"))
        confirm = submitted.get("confirm")
        force = confirm is not None
        if confirm is not None and confirm.strip() != f"{repository}#{issue}":
            return HTMLResponse(
                pages.fleet_page(
                    backend.snapshot(),
                    problems=[
                        f"Type {repository}#{issue} exactly to release another manager's claim."
                    ],
                ),
                422,
            )
        try:
            backend.release(repository, issue, force)
        except ActionError as error:
            return HTMLResponse(pages.fleet_page(backend.snapshot(), problems=[str(error)]), 422)
        return back("/fleet", f"Released {repository}#{issue}.")

    return app


def _profile_of(found: Mapping[str, object]) -> object:
    """The profile a found portable installation names, or None."""
    installation = found.get("installation")
    return installation.get("profile") if isinstance(installation, dict) else None


def _blank_worker() -> WorkerSettings:
    return WorkerSettings(name="x", agent="claude", account="x")
