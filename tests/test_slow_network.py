"""Slow and stalled servers. A page that is slow but inside the timeout still loads; one that
never answers in time becomes a failed step instead of hanging the run."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from errand.actions import Click, Done
from errand.agent import run_agent
from errand.browser.base import ActionError, Backend
from errand.browser.text import TextBackend
from errand.models import ScriptedModel
from errand.observation import origin_of

STALL_S = 3.0  # longer than every timeout below
DELAY_S = 0.3  # shorter than every timeout below
PAGES = {
    "/": "<h1>Home</h1><p>Start here.</p><a href='/stall'>Stalled page</a>",
    "/delayed": "<h1>Delayed</h1><p>The delayed page loaded.</p>",
    "/stall": "<h1>Stalled</h1><p>Too late.</p>",
}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        if self.path == "/stall":
            time.sleep(STALL_S)
        elif self.path == "/delayed":
            time.sleep(DELAY_S)
        body = f"<html><head><title>t</title></head><body>{PAGES.get(self.path, '')}</body></html>"
        payload = body.encode()
        try:
            self.send_response(200 if self.path in PAGES else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client gave up, which is the point of the stalled page

    def log_message(self, format: str, *args: object) -> None:
        return


class _Server(ThreadingHTTPServer):
    daemon_threads = True


@pytest.fixture(scope="module")
def slow_site() -> Iterator[str]:
    server = _Server(("127.0.0.1", 0), _Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


async def test_text_backend_waits_for_a_slow_page(slow_site: str) -> None:
    async with TextBackend(timeout_s=5).session(frozenset({origin_of(slow_site)})) as browser:
        await browser.goto(f"{slow_site}/delayed")
        assert (await browser.observe()).contains("The delayed page loaded.")


async def test_text_backend_times_out_on_a_stalled_page(slow_site: str) -> None:
    async with TextBackend(timeout_s=0.5).session(frozenset({origin_of(slow_site)})) as browser:
        started = time.perf_counter()
        with pytest.raises(ActionError, match="failed"):
            await browser.goto(f"{slow_site}/stall")
        assert time.perf_counter() - started < STALL_S


async def test_a_stalled_page_is_a_failed_step_and_the_run_goes_on(slow_site: str) -> None:
    allowed = frozenset({origin_of(slow_site)})
    model = ScriptedModel([Click(ref="e1"), Done(evidence=["Start here."])])
    async with TextBackend(timeout_s=0.5).session(allowed) as browser:
        started = time.perf_counter()
        result = await run_agent(
            "Open the stalled page.", f"{slow_site}/", browser=browser, model=model
        )
        elapsed = time.perf_counter() - started
    assert result.status == "done", result.reason
    first = result.history[0]
    assert first.outcome == "error"
    # The click reached the stalled page and the request gave up there, not a bad ref.
    assert first.detail.startswith(f"request to {slow_site}/stall failed"), first.detail
    assert 0.5 <= elapsed < STALL_S
    assert result.final_url == f"{slow_site}/"


@pytest.fixture
async def quick_chromium(require_browser: bool) -> AsyncIterator[Backend]:
    from errand.browser.playwright import PlaywrightBackend

    try:
        launcher = PlaywrightBackend.launch(action_timeout_ms=1_000)
        backend = await launcher.__aenter__()
    except RuntimeError as exc:
        if require_browser:
            raise
        pytest.skip(f"Chromium is not available: {exc}")
    try:
        yield backend
    finally:
        await launcher.__aexit__(None, None, None)


@pytest.mark.browser
async def test_chromium_waits_for_a_slow_page_and_times_out_on_a_stalled_one(
    quick_chromium: Backend, slow_site: str
) -> None:
    async with quick_chromium.session(frozenset({origin_of(slow_site)})) as browser:
        await browser.goto(f"{slow_site}/delayed")
        assert (await browser.observe()).contains("The delayed page loaded.")
        started = time.perf_counter()
        with pytest.raises(ActionError, match="could not load"):
            await browser.goto(f"{slow_site}/stall")
        assert time.perf_counter() - started < STALL_S
