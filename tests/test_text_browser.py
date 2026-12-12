from __future__ import annotations

import pytest

from errand.actions import Click, Navigate, Scroll, Type
from errand.browser import guard
from errand.browser.base import ActionError
from errand.browser.text import TextBrowser, _Page


def _ref(obs_elements: object, name: str) -> str:
    for e in obs_elements:  # type: ignore[attr-defined]
        if e.name == name:
            return str(e.ref)
    raise AssertionError(f"no element named {name!r}")


async def test_observation_lists_controls_in_document_order(
    text_browser: TextBrowser, sites: str
) -> None:
    await text_browser.goto(f"{sites}/lab/form")
    obs = await text_browser.observe()
    summary = [(e.role, e.name) for e in obs.elements]
    assert summary == [
        ("textbox", "Full name"),
        ("checkbox", "Subscribe to news"),
        ("radio", "Small"),
        ("radio", "Large"),
        ("textbox", "Notes"),
        ("button", "Save"),
        ("button", "Preview"),
        ("button", "Archive"),
        ("button", "Open menu"),
    ]
    assert obs.elements[0].value == "Ada"
    assert obs.elements[2].checked is True
    assert obs.elements[7].disabled
    assert obs.title == "Form lab"
    assert "Not a link" in obs.text


async def test_form_submission_sends_fields_toggles_and_the_clicked_button(
    text_browser: TextBrowser, sites: str
) -> None:
    await text_browser.goto(f"{sites}/lab/form")
    obs = await text_browser.observe()
    await text_browser.execute(Type(ref=_ref(obs.elements, "Full name"), text="Grace Hopper"))
    await text_browser.execute(Click(ref=_ref(obs.elements, "Subscribe to news")))
    await text_browser.execute(Click(ref=_ref(obs.elements, "Large")))
    await text_browser.execute(Type(ref=_ref(obs.elements, "Notes"), text="hi there"))
    await text_browser.execute(Click(ref=_ref(obs.elements, "Preview")))
    page = await text_browser.observe()
    assert page.path.startswith("/lab/echo?")
    for line in [
        "action = preview",
        "name = Grace Hopper",
        "news = yes",
        "size = large",
        "notes = hi there",
        "token = t0k3n",
    ]:
        assert page.contains(line), line


async def test_type_with_submit_and_post_forms(text_browser: TextBrowser, sites: str) -> None:
    await text_browser.goto(f"{sites}/lab/post")
    obs = await text_browser.observe()
    assert _ref(obs.elements, "Send message") == "e2"
    await text_browser.execute(Type(ref="e1", text="hello", submit=True))
    page = await text_browser.observe()
    assert page.contains("Received (POST)")
    assert page.contains("msg = hello")


async def test_menus_submit_the_option_a_browser_would(
    text_browser: TextBrowser, sites: str
) -> None:
    await text_browser.goto(f"{sites}/lab/menu")
    obs = await text_browser.observe()
    assert [(e.role, e.name) for e in obs.elements] == [
        ("combobox", "Size"),
        ("combobox", "Color"),
        ("combobox", "Extras"),
        ("button", "Send"),
    ]
    with pytest.raises(ActionError, match="not a text field"):
        await text_browser.execute(Type(ref=_ref(obs.elements, "Size"), text="Large"))
    await text_browser.execute(Click(ref=_ref(obs.elements, "Send")))
    page = await text_browser.observe()
    # The marked option, the first enabled one when none is marked, every marked one in a
    # multiple select, and the option's text when it has no value attribute.
    for line in ["size = m", "color = Blue", "extras = bag"]:
        assert page.contains(line), line
    assert page.path == "/lab/echo?size=m&color=Blue&extras=gift&extras=bag"


@pytest.mark.parametrize(
    ("html", "submitted"),
    [
        # A menu the page never closes still belongs to its form.
        ("<form><select name=a><option>A</option></form>", ["A"]),
        # An input ends the menu, as in the HTML parser.
        ("<form><select name=a><option>A<input name=b></form>", ["A"]),
        # Options in a disabled group count as disabled.
        ("<form><select name=a><optgroup disabled><option>A</optgroup><option>B</select>", ["B"]),
        # A list box with nothing marked submits nothing.
        ("<form><select name=a size=3><option>A<option>B</select>", []),
        # A size that isn't a number above 1 still makes a dropdown.
        ("<form><select name=a size=-1><option>A</select>", ["A"]),
        ("<form><select name=a size=01><option>A</select>", ["A"]),
        ("<form><select name=a size=abc><option>A</select>", ["A"]),
        # A textarea ends the menu too.
        ("<form><select name=a><option>A<textarea name=b></textarea></form>", ["A"]),
        # A marked option that is disabled submits nothing.
        ("<form><select name=a><option>A<option selected disabled>B</select>", []),
        # Only ASCII whitespace is collapsed in an option's text.
        ("<form><select name=a><option> A\u00a0 B </select>", ["A\u00a0 B"]),
    ],
)
def test_menu_edge_cases(html: str, submitted: list[str]) -> None:
    menu = _Page("http://site.test/", 200, html).forms[0].controls[0]
    assert menu.chosen == submitted


def test_text_in_a_menu_outside_its_options_is_dropped() -> None:
    page = _Page("http://site.test/", 200, "<form><select name=a>stray<option>A</select></form>")
    assert "stray" not in page.text


async def test_js_only_button_and_missing_refs_raise(text_browser: TextBrowser, sites: str) -> None:
    await text_browser.goto(f"{sites}/lab/form")
    with pytest.raises(ActionError, match="without JavaScript"):
        await text_browser.execute(Click(ref="e9"))
    with pytest.raises(ActionError, match="no element e99"):
        await text_browser.execute(Click(ref="e99"))


async def test_links_redirects_and_errors(text_browser: TextBrowser, sites: str) -> None:
    await text_browser.goto(f"{sites}/lab/links")
    obs = await text_browser.observe()
    await text_browser.execute(Click(ref=_ref(obs.elements, "Redirects home")))
    assert (await text_browser.observe()).path == "/lab/form"

    await text_browser.goto(f"{sites}/lab/links")
    with pytest.raises(ActionError, match="outside the allowed origins"):
        await text_browser.execute(Click(ref=_ref(obs.elements, "Redirects away")))
    with pytest.raises(ActionError, match="not an HTML page"):
        await text_browser.execute(Click(ref=_ref(obs.elements, "Raw data")))

    await text_browser.execute(Navigate(url=f"{sites}/lab/missing"))
    missing = await text_browser.observe()
    assert missing.status == 404
    assert "HTTP status: 404" in missing.render()
    await text_browser.execute(Scroll())  # a no-op without a viewport
    assert (await text_browser.observe()).status == 404


async def test_cookies_keep_a_cart_per_session(text_browser: TextBrowser, sites: str) -> None:
    await text_browser.goto(f"{sites}/shop/p/camp-mug")
    obs = await text_browser.observe()
    await text_browser.execute(Click(ref=_ref(obs.elements, "Add to cart")))
    cart = await text_browser.observe()
    assert cart.path == "/shop/cart?added=camp-mug"
    assert cart.contains("Camp Mug, quantity 1, $12.00")
    assert cart.contains("Cart (1)")


def test_guard_rules(sites: str, allowed: frozenset[str]) -> None:
    from errand.observation import Element, Observation

    page = Observation(
        url=f"{sites}/lab/signin",
        title="Sign in",
        text="",
        elements=(
            Element(ref="e1", role="textbox", name="Email", value=""),
            Element(ref="e2", role="textbox", name="Password", value="", sensitive=True),
            Element(ref="e3", role="button", name="Sign in"),
            Element(ref="e4", role="button", name="Archive", disabled=True),
            Element(ref="e5", role="link", name="Away", href="http://example.invalid/"),
        ),
    )
    assert guard.check(Type(ref="e1", text="a@b.c"), page, allowed) == Type(ref="e1", text="a@b.c")
    with pytest.raises(ActionError, match="never fills"):
        guard.check(Type(ref="e2", text="hunter2"), page, allowed)
    with pytest.raises(ActionError, match="not a text field"):
        guard.check(Type(ref="e3", text="x"), page, allowed)
    with pytest.raises(ActionError, match="disabled"):
        guard.check(Click(ref="e4"), page, allowed)
    with pytest.raises(ActionError, match="outside the allowed origins"):
        guard.check(Click(ref="e5"), page, allowed)
    with pytest.raises(ActionError, match="no element"):
        guard.check(Click(ref="e9"), page, allowed)
    resolved = guard.check(Navigate(url="/docs"), page, allowed)
    assert resolved == Navigate(url=f"{sites}/docs")
    with pytest.raises(ActionError):
        guard.check(Navigate(url="https://example.com/"), page, allowed)
