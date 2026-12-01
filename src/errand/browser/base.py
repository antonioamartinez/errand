"""The browser contract. The agent talks to a `Browser`; a `Backend` hands out fresh ones."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Protocol

from errand.actions import Click, Navigate, Scroll, Type
from errand.observation import Observation


class ActionError(RuntimeError):
    """An action could not be carried out. The agent reports it to the model and carries on."""


class Browser(Protocol):
    """One isolated session: its own cookies, its own history."""

    async def goto(self, url: str) -> None: ...

    async def observe(self) -> Observation: ...

    async def execute(self, action: Click | Type | Navigate | Scroll) -> None:
        """Carry out an action already checked by `errand.browser.guard`.

        Raises `ActionError` when the page refuses it (missing element, timeout, blocked request).
        """
        ...


class Backend(Protocol):
    name: str

    def session(self, allowed_origins: frozenset[str]) -> AbstractAsyncContextManager[Browser]: ...
