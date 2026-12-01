from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator

import pytest

from errand.browser.text import TextBackend, TextBrowser
from errand.observation import origin_of
from errand.sites import serve_sites


@pytest.fixture(scope="session")
def sites() -> Iterator[str]:
    with serve_sites() as base:
        yield base


@pytest.fixture
def allowed(sites: str) -> frozenset[str]:
    return frozenset({origin_of(sites)})


@pytest.fixture
async def text_browser(allowed: frozenset[str]) -> AsyncIterator[TextBrowser]:
    async with TextBackend().session(allowed) as browser:
        yield browser


@pytest.fixture(scope="session")
def require_browser() -> bool:
    """CI sets ERRAND_REQUIRE_BROWSER=1 so a missing Chromium fails instead of skipping."""
    return os.environ.get("ERRAND_REQUIRE_BROWSER") == "1"
