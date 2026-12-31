"""Which repositories a configuration watches, and with which keys (F1.7).

Pure: what an owner has is read by the caller.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel

from github_issue_worker.configuration import (
    Configuration,
    OwnerSettings,
    RepositoryOverrides,
    RepositorySettings,
)


def _owner_of(config: Configuration, repository: str) -> OwnerSettings | None:
    """The owner's entry that covers ``repository``; none when that entry excepts it."""
    owner, _, name = repository.casefold().partition("/")
    for entry in config.owners:
        if entry.owner.casefold() == owner:
            return None if name in {e.casefold() for e in entry.except_} else entry
    return None


def _own(config: Configuration, repository: str) -> RepositorySettings | None:
    wanted = repository.casefold()
    return next((r for r in config.named if r.repository.casefold() == wanted), None)


def is_covered(config: Configuration, repository: str) -> bool:
    """Whether an owner's entry stands for ``repository``."""
    return _owner_of(config, repository) is not None


def _first_set(own: Any, inherited: Any) -> Any:
    """``own`` where it is set, else ``inherited``; key by key inside a group such as ``bundle``."""
    if isinstance(own, BaseModel) and isinstance(inherited, BaseModel):
        keys = type(own).model_fields
        return own.model_copy(
            update={key: _first_set(getattr(own, key), getattr(inherited, key)) for key in keys}
        )
    return inherited if own is None else own


def settings_for(config: Configuration, repository: str) -> RepositorySettings:
    """The keys of ``repository``: its own entry's, then its owner's; the rest is unset."""
    own, owner = _own(config, repository), _owner_of(config, repository)
    if owner is None:
        return own or RepositorySettings(repository=repository)
    values = {}
    for key in RepositoryOverrides.model_fields:
        value = _first_set(getattr(own, key, None), getattr(owner, key))
        if value is not None:
            values[key] = value
    if own is not None and own.areas:
        values["areas"] = own.areas  # an owner's entry has none
    return RepositorySettings(repository=own.repository if own else repository, **values)


def watch_list(config: Configuration, writable: Iterable[str]) -> list[RepositorySettings]:
    """The repositories to watch: those with an entry, then the owners' among ``writable``."""
    names = {r.repository.casefold(): r.repository for r in config.named}
    for name in writable:
        if is_covered(config, name):
            names.setdefault(name.casefold(), name)
    return [settings_for(config, name) for name in names.values()]


def without(config: Configuration, repository: str) -> Configuration:
    """``config`` no longer watching ``repository``: its entry goes, an owner's entry excepts it."""
    covering = _owner_of(config, repository)
    own = _own(config, repository)
    if covering is None and own is None:
        return config
    entries: list[RepositorySettings | OwnerSettings] = []
    for entry in config.repositories:
        if entry is covering:
            excepted = [*covering.except_, repository.partition("/")[2]]
            entries.append(covering.model_copy(update={"except_": excepted}))
        elif not (
            isinstance(entry, RepositorySettings)
            and entry.repository.casefold() == repository.casefold()
        ):
            entries.append(entry)
    return config.model_copy(update={"repositories": entries})
