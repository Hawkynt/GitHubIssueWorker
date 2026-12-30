"""Update and the way back, with a faked installer (F10.12)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from github_issue_worker.application.update import Outcome, Update, UpdateError
from github_issue_worker.domain.nightly import Nightly

NIGHTLY = Nightly("nightly-20261230", "new.whl", "abc")


class Machine:
    """Installer and manager in one, so that the order of their steps is seen."""

    def __init__(self) -> None:
        self.steps: list[str] = []
        self.installed = "old"
        self.up = True
        self.broken: set[str] = set()
        self.failing: dict[str, BaseException] = {}
        self.held = False

    def _step(self, name: str) -> None:
        self.steps.append(name)
        if name in self.failing:
            raise self.failing[name]

    def check(self) -> None:
        self._step("check")

    def fetch(self, nightly: Nightly) -> Path:
        self._step("fetch")
        return Path(nightly.wheel)

    def is_installed(self, wheel: Path) -> bool:
        return self.installed == wheel.stem

    def keep(self) -> None:
        self._step("keep")

    def install(self, wheel: Path) -> None:
        assert self.held
        self._step("install")
        self.installed = wheel.stem

    def restore(self) -> None:
        assert self.held
        self._step("restore")
        self.installed = "old"

    def running(self) -> bool:
        return self.up

    @contextmanager
    def held_down(self) -> Iterator[None]:
        self._step("drain")
        self.up, self.held = False, True
        try:
            yield
        finally:
            self.held = False

    def start(self) -> bool:
        assert not self.held
        self._step(f"start {self.installed}")
        self.up = self.installed not in self.broken
        return self.up

    def stop(self) -> None:
        self._step("stop")

    def update(self) -> Outcome:
        return Update(self, self, lambda text: None).run(NIGHTLY)


@pytest.fixture
def machine() -> Machine:
    return Machine()


def test_given_a_newer_nightly_then_it_is_installed_after_the_drain_and_started(
    machine: Machine,
) -> None:
    assert machine.update() is Outcome.UPDATED
    assert machine.steps == ["check", "fetch", "keep", "drain", "install", "start new"]


def test_given_a_new_version_that_does_not_come_up_then_the_one_before_runs_again(
    machine: Machine,
) -> None:
    machine.broken = {"new"}
    assert machine.update() is Outcome.WENT_BACK
    assert machine.steps[4:] == ["install", "start new", "stop", "drain", "restore", "start old"]
    assert machine.up


@pytest.mark.parametrize("failure", [UpdateError("no space left"), KeyboardInterrupt()])
def test_given_an_installation_that_fails_then_the_one_before_is_put_back_and_started(
    machine: Machine, failure: BaseException
) -> None:
    machine.failing["install"] = failure
    assert machine.update() is Outcome.WENT_BACK
    assert machine.steps[3:] == ["drain", "install", "restore", "start old"]


def test_given_the_newest_is_installed_and_running_then_nothing_is_interrupted(
    machine: Machine,
) -> None:
    machine.installed = "new"
    assert machine.update() is Outcome.CURRENT
    assert machine.steps == ["check", "fetch"]


def test_given_the_newest_is_installed_and_nothing_runs_then_it_is_started(
    machine: Machine,
) -> None:
    machine.installed, machine.up = "new", False
    assert machine.update() is Outcome.CURRENT
    assert machine.steps == ["check", "fetch", "start new"]


@pytest.mark.parametrize("step", ["check", "fetch", "keep"])
def test_given_a_preparation_that_fails_then_the_manager_is_left_running(
    machine: Machine, step: str
) -> None:
    machine.failing[step] = UpdateError("offline")
    with pytest.raises(UpdateError, match="offline"):
        machine.update()
    assert machine.up and "drain" not in machine.steps


def test_given_no_version_comes_up_then_it_is_an_error(machine: Machine) -> None:
    machine.broken = {"new", "old"}
    with pytest.raises(UpdateError, match="does not come up"):
        machine.update()


def test_given_the_way_back_fails_too_then_what_is_installed_is_still_started(
    machine: Machine,
) -> None:
    machine.failing = {"install": UpdateError("disk"), "restore": UpdateError("disk")}
    assert machine.update() is Outcome.WENT_BACK
    assert machine.steps[-1] == "start old"


def test_given_a_new_version_that_fails_and_cannot_be_replaced_then_it_is_an_error(
    machine: Machine,
) -> None:
    machine.broken = {"new"}
    machine.failing = {"restore": UpdateError("disk")}
    with pytest.raises(UpdateError, match="does not come up"):
        machine.update()
