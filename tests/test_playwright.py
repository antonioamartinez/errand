"""The real browser. Skipped when Chromium is missing, unless ERRAND_REQUIRE_BROWSER=1 (CI).

The key property: for every page the agent can reach, Chromium and the text backend produce
the same observation, so traces, the heuristic and the eval behave the same on both.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from errand.actions import Click, Navigate, Type
from errand.agent import run_agent
from errand.browser.base import ActionError, Backend, Browser
from errand.browser.text import TextBackend
from errand.evaluation import load_tasks, run_eval
from errand.models import HeuristicModel
from errand.observation import Observation

pytestmark = pytest.mark.browser

PAGES = [
    "/",
    "/shop",
    "/shop?page=2",
    "/shop/p/merino-crew-socks",
    "/shop/search?q=hat",
    "/shop/cart",
    "/docs",
    "/docs/webhooks",
    "/docs/search?q=maximum+page+size",
    "/library",
    "/library/book/piranesi",
    "/library/hours",
    "/library/account",
    "/lab/form",
    "/lab/post",
    "/lab/menu",
    "/lab/links",
    "/lab/signin",
    "/lab/checkout",
    "/lab/missing",
]


@pytest.fixture
async def chromium(require_browser: bool) -> AsyncIterator[Backend]:
    from errand.browser.playwright import PlaywrightBackend

    try:
        launcher = PlaywrightBackend.launch()
        backend = await launcher.__aenter__()
    except RuntimeError as exc:
        if require_browser:
            raise
        pytest.skip(f"Chromium is not available: {exc}")
    try:
        yield backend
    finally:
        await launcher.__aexit__(None, None, None)


def _shape(obs: Observation) -> tuple[object, ...]:
    elements = [
        (e.ref, e.role, e.name, e.value, e.checked, e.disabled, e.sensitive, e.href)
        for e in obs.elements
    ]
    return (obs.url, obs.title, obs.status, elements, obs.text)


async def _observe(browser: Browser, url: str) -> Observation:
    await browser.goto(url)
    return await browser.observe()


@pytest.mark.parametrize("path", PAGES)
async def test_chromium_and_text_backends_see_the_same_page(
    chromium: Backend, sites: str, allowed: frozenset[str], path: str
) -> None:
    async with chromium.session(allowed) as real, TextBackend().session(allowed) as text:
        seen = await _observe(real, sites + path)
        expected = await _observe(text, sites + path)
    assert _shape(seen) == _shape(expected)
    assert seen.fingerprint() == expected.fingerprint()


async def test_chromium_fills_and_submits_forms(
    chromium: Backend, sites: str, allowed: frozenset[str]
) -> None:
    async with chromium.session(allowed) as browser:
        await browser.goto(f"{sites}/lab/form")
        await browser.observe()  # refs exist only after an observation, as in the agent loop
        await browser.execute(Type(ref="e1", text="Grace Hopper"))
        await browser.execute(Click(ref="e2"))
        await browser.execute(Click(ref="e4"))
        await browser.execute(Click(ref="e7"))  # Preview
        page = await browser.observe()
        assert page.path.startswith("/lab/echo")
        for line in ["action = preview", "name = Grace Hopper", "news = yes", "size = large"]:
            assert page.contains(line), line

        await browser.goto(f"{sites}/lab/menu")
        await browser.observe()
        await browser.execute(Click(ref="e4"))  # Send
        page = await browser.observe()
        assert page.path == "/lab/echo?size=m&color=Blue&extras=gift&extras=bag"

        await browser.goto(f"{sites}/lab/post")
        await browser.observe()
        await browser.execute(Type(ref="e1", text="hello", submit=True))
        assert (await browser.observe()).contains("msg = hello")


async def test_chromium_never_leaves_the_allowed_origins(
    chromium: Backend, sites: str, allowed: frozenset[str]
) -> None:
    async with chromium.session(allowed) as browser:
        await browser.goto(f"{sites}/lab/links")
        await browser.observe()
        with pytest.raises(ActionError):
            await browser.execute(Click(ref="e3"))  # same-origin link that redirects away
        assert (await browser.observe()).url.startswith(sites)
        with pytest.raises(ActionError):
            await browser.execute(Navigate(url="http://example.invalid/away"))
        assert (await browser.observe()).url.startswith(sites)


async def test_heuristic_reserves_a_pickup_in_chromium(
    chromium: Backend, sites: str, allowed: frozenset[str]
) -> None:
    async with chromium.session(allowed) as browser:
        result = await run_agent(
            "Reserve the Summit Daypack for pickup at the Eastside store.",
            f"{sites}/shop",
            browser=browser,
            model=HeuristicModel(),
            backend_name=chromium.name,
        )
    assert result.status == "done", result.reason
    assert result.final_observation is not None
    assert result.final_observation.contains("Your reservation is confirmed")


async def test_eval_scores_match_across_backends(chromium: Backend, sites: str) -> None:
    tasks = load_tasks()
    real = await run_eval(tasks, make_model=HeuristicModel, backend=chromium, base_url=sites)
    text = await run_eval(tasks, make_model=HeuristicModel, backend=TextBackend(), base_url=sites)
    assert [(r.id, r.success, r.steps) for r in real.results] == [
        (r.id, r.success, r.steps) for r in text.results
    ]
