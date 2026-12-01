"""Browser backends. `text` needs nothing installed; `playwright` drives headless Chromium."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from errand.browser.base import ActionError, Backend, Browser
from errand.browser.text import TextBackend

BackendName = Literal["text", "playwright"]


@asynccontextmanager
async def open_backend(name: BackendName, *, headless: bool = True) -> AsyncIterator[Backend]:
    if name == "text":
        yield TextBackend()
        return
    from errand.browser.playwright import PlaywrightBackend

    async with PlaywrightBackend.launch(headless=headless) as backend:
        yield backend


__all__ = ["ActionError", "Backend", "BackendName", "Browser", "open_backend"]
