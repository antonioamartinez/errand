"""The real browser: headless Chromium driven by Playwright.

Each observation runs one script in the page that finds the interactive elements, computes
their accessible names with the same rules as the text backend, and tags each one with a
`data-errand-ref` attribute. Actions then target `[data-errand-ref="eN"]`, so a ref always
means the element the model was shown.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from playwright.async_api import Browser as PwBrowser
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, Playwright, Request, Response, Route, async_playwright

from errand.actions import Click, Navigate, Scroll, Type
from errand.browser.base import ActionError
from errand.observation import (
    Element,
    Observation,
    is_sensitive_field,
    normalize_text,
    origin_of,
)

SNAPSHOT_JS = r"""
(maxText) => {
  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
  const TEXT = ["text", "email", "search", "tel", "url", "password", ""];
  const roleOf = (el) => {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    if (tag === "a") return el.hasAttribute("href") ? "link" : null;
    if (tag === "button") return "button";
    if (tag === "textarea") return "textbox";
    if (tag === "select") return "combobox";
    if (tag === "input") {
      if (["submit", "button", "reset"].includes(type)) return "button";
      if (type === "number") return "spinbutton";
      if (type === "checkbox" || type === "radio") return type;
      if (TEXT.includes(type)) return "textbox";
    }
    return null;
  };
  const nameOf = (el, role) => {
    const tag = el.tagName.toLowerCase();
    const labels = el.labels ? Array.from(el.labels).map((l) => l.innerText).join(" ") : "";
    const candidates = [
      el.getAttribute("aria-label"),
      labels,
      tag === "a" || tag === "button" ? el.innerText : "",
      el.getAttribute("placeholder"),
      tag === "input" && role === "button" ? el.value : "",
      el.getAttribute("title"),
      el.getAttribute("name"),
    ];
    for (const c of candidates) if (clean(c)) return clean(c);
    return "";
  };
  const visible = (el) => {
    if (el.hidden) return false;
    const style = getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  for (const old of document.querySelectorAll("[data-errand-ref]")) {
    old.removeAttribute("data-errand-ref");
  }
  const elements = [];
  let n = 0;
  for (const el of document.querySelectorAll("a, button, input, textarea, select")) {
    const role = roleOf(el);
    if (!role || !visible(el)) continue;
    n += 1;
    const ref = "e" + n;
    el.setAttribute("data-errand-ref", ref);
    const typable = role === "textbox" || role === "spinbutton";
    elements.push({
      ref,
      role,
      name: nameOf(el, role),
      value: typable ? el.value : null,
      checked: role === "checkbox" || role === "radio" ? el.checked : null,
      disabled: !!el.disabled,
      // Raw facts; Python decides with the same rule as the text backend.
      field: typable ? {
        type: (el.getAttribute("type") || "").toLowerCase(),
        autocomplete: el.getAttribute("autocomplete") || "",
        hints: [el.getAttribute("name") || "", el.id || "", nameOf(el, role)],
      } : null,
      href: role === "link" ? el.href : null,
    });
  }
  return { elements, text: (document.body ? document.body.innerText : "").slice(0, maxText) };
}
"""


def _element(raw: dict[str, object]) -> Element:
    field = raw.pop("field", None)
    sensitive = isinstance(field, dict) and is_sensitive_field(
        str(field.get("type", "")),
        str(field.get("autocomplete", "")),
        [str(h) for h in field.get("hints", [])],
    )
    return Element.model_validate({**raw, "sensitive": sensitive})


class PlaywrightPage:
    def __init__(
        self, page: Page, action_timeout_ms: float, allowed_origins: frozenset[str]
    ) -> None:
        self._page = page
        self._timeout = action_timeout_ms
        self._allowed = allowed_origins
        self._last_good: str | None = None
        self._status = 200
        self._blocked: str | None = None
        page.on("response", self._on_response)
        page.on("requestfailed", self._on_request_failed)

    def _on_response(self, response: Response) -> None:
        if response.request.is_navigation_request() and response.frame == self._page.main_frame:
            self._status = response.status

    def _on_request_failed(self, request: Request) -> None:
        # The route guard aborted this page's own navigation, for example a same-origin link
        # that redirects to another origin. Chromium commits its error page for it only after
        # the action that caused it has returned, so the URL alone can miss it.
        if (
            request.is_navigation_request()
            and request.frame == self._page.main_frame
            and origin_of(request.url) not in self._allowed
        ):
            self._blocked = request.url

    async def goto(self, url: str) -> None:
        try:
            await self._page.goto(url, wait_until="load", timeout=self._timeout)
        except PlaywrightError as exc:
            raise ActionError(f"could not load {url}: {_first_line(exc)}") from exc
        await self._stay_inside()

    async def observe(self) -> Observation:
        # A navigation can still be settling (a redirect, or going back after a blocked
        # request); its old document disappears mid-snapshot. Wait for the new one and retry.
        # The model is never shown a page outside the allowed origins, even if an error page
        # committed after the action that caused it had already returned.
        await self._return_inside()
        for attempt in range(3):
            try:
                await self._page.wait_for_load_state("load", timeout=self._timeout)
                snapshot = await self._page.evaluate(SNAPSHOT_JS, 20_000)
                title = await self._page.title()
                break
            except PlaywrightError as exc:
                if attempt == 2 or "context was destroyed" not in str(exc):
                    raise ActionError(f"could not read the page: {_first_line(exc)}") from exc
        if origin_of(self._page.url) not in self._allowed:
            # An error page committed while we were reading; undo it and read again once.
            await self._return_inside()
            snapshot = await self._page.evaluate(SNAPSHOT_JS, 20_000)
            title = await self._page.title()
        if origin_of(self._page.url) in self._allowed:
            self._last_good = self._page.url
        return Observation(
            url=self._page.url,
            title=title,
            elements=tuple(_element(e) for e in snapshot["elements"]),
            text=normalize_text(snapshot["text"]),
            status=self._status,
        )

    async def execute(self, action: Click | Type | Navigate | Scroll) -> None:
        page = self._page
        self._blocked = None
        try:
            match action:
                case Navigate(url=url):
                    if origin_of(url) not in self._allowed:
                        # Refuse before Chromium commits an error page we would have to undo.
                        raise ActionError(f"{url} is outside the allowed origins")
                    await page.goto(url, wait_until="load", timeout=self._timeout)
                case Scroll(direction=direction):
                    viewport = page.viewport_size
                    delta = 0.8 * (viewport["height"] if viewport else 720)
                    await page.mouse.wheel(0, delta if direction == "down" else -delta)
                case Click(ref=ref):
                    await page.locator(_selector(ref)).click(timeout=self._timeout)
                case Type(ref=ref, text=text, submit=submit):
                    target = page.locator(_selector(ref))
                    await target.fill(text, timeout=self._timeout)
                    if submit:
                        await target.press("Enter", timeout=self._timeout)
            await page.wait_for_load_state("load", timeout=self._timeout)
        except PlaywrightError as exc:
            await self._return_inside()
            raise ActionError(_first_line(exc)) from exc
        if self._blocked is not None:
            await self._undo_blocked(self._blocked)
        await self._stay_inside()

    async def _undo_blocked(self, blocked: str) -> None:
        # Wait for the error page to commit so going back undoes it now, instead of it landing
        # under the next observation.
        with suppress(PlaywrightError):
            await self._page.wait_for_url(
                lambda url: origin_of(url) not in self._allowed, timeout=self._timeout
            )
        await self._return_inside()
        raise ActionError(f"that action left the allowed origins ({blocked})")

    async def _return_inside(self) -> str | None:
        """If the page ended up outside the allowed origins (including Chromium's own error
        page after the request guard aborted a navigation), go back. Returns the bad URL."""
        with suppress(PlaywrightError):
            await self._page.wait_for_load_state("load", timeout=self._timeout)
        url = self._page.url
        if origin_of(url) in self._allowed:
            return None
        with suppress(PlaywrightError):
            await self._page.go_back(wait_until="load", timeout=self._timeout)
        if origin_of(self._page.url) not in self._allowed and self._last_good:
            with suppress(PlaywrightError):
                await self._page.goto(self._last_good, wait_until="load", timeout=self._timeout)
        return url

    async def _stay_inside(self) -> None:
        left = await self._return_inside()
        if left is not None:
            raise ActionError(f"that action left the allowed origins ({left})")


def _selector(ref: str) -> str:
    return f'[data-errand-ref="{ref}"]'


def _first_line(exc: Exception) -> str:
    return str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__


class PlaywrightBackend:
    """Owns one Chromium process; every `session()` is a fresh, isolated browser context."""

    name = "playwright"

    def __init__(self, browser: PwBrowser, action_timeout_ms: float = 5_000) -> None:
        self._browser = browser
        self._timeout = action_timeout_ms

    @classmethod
    @asynccontextmanager
    async def launch(
        cls, *, headless: bool = True, action_timeout_ms: float = 5_000
    ) -> AsyncIterator[PlaywrightBackend]:
        async with async_playwright() as pw:
            browser = await _launch(pw, headless)
            try:
                yield cls(browser, action_timeout_ms)
            finally:
                await browser.close()

    @asynccontextmanager
    async def session(self, allowed_origins: frozenset[str]) -> AsyncIterator[PlaywrightPage]:
        context = await self._browser.new_context(viewport={"width": 1280, "height": 900})

        async def guard(route: Route) -> None:
            # Defence in depth: the agent already refuses off-origin actions, and this stops a
            # page from loading anything (scripts, images, redirects) from elsewhere.
            if origin_of(route.request.url) in allowed_origins:
                await route.continue_()
            else:
                await route.abort("blockedbyclient")

        await context.route("**/*", guard)
        try:
            yield PlaywrightPage(await context.new_page(), self._timeout, allowed_origins)
        finally:
            await context.close()


async def _launch(pw: Playwright, headless: bool) -> PwBrowser:
    try:
        return await pw.chromium.launch(headless=headless)
    except PlaywrightError as exc:
        raise RuntimeError(
            "Chromium is not installed for Playwright. Run `uv run playwright install chromium`."
        ) from exc
