"""Fields the agent must never type into, however the page marks them up."""

from __future__ import annotations

import pytest

from errand.actions import Type
from errand.browser import guard
from errand.browser.base import ActionError
from errand.browser.text import TextBrowser
from errand.observation import is_sensitive_field


@pytest.mark.parametrize(
    ("input_type", "autocomplete", "hints"),
    [
        ("password", "", ()),
        ("", "cc-number", ()),
        ("", "billing cc-number", ()),
        ("", "section-pay shipping cc-csc", ()),
        ("", "cc-exp-month", ()),
        ("", "one-time-code", ()),
        ("", "", ("cardnumber",)),
        ("", "", ("d", "d", "CVV")),
        ("", "", ("", "", "Security code")),
        ("", "", ("pin",)),
    ],
)
def test_payment_and_credential_fields_are_sensitive(
    input_type: str, autocomplete: str, hints: tuple[str, ...]
) -> None:
    assert is_sensitive_field(input_type, autocomplete, hints)


@pytest.mark.parametrize(
    ("autocomplete", "hints"),
    [
        ("email", ("user", "user", "Email")),
        ("", ("q", "", "Search")),
        ("name", ("name", "", "Name")),
    ],
)
def test_ordinary_fields_are_not(autocomplete: str, hints: tuple[str, ...]) -> None:
    assert not is_sensitive_field("text", autocomplete, hints)


async def test_guard_refuses_every_card_field_on_a_realistic_checkout(
    text_browser: TextBrowser, sites: str, allowed: frozenset[str]
) -> None:
    await text_browser.goto(f"{sites}/lab/checkout")
    obs = await text_browser.observe()
    textboxes = [e for e in obs.elements if e.role == "textbox"]
    assert [e.sensitive for e in textboxes] == [False, True, True, True, True]

    guard.check(Type(ref=textboxes[0].ref, text="Sam"), obs, allowed)
    for element in textboxes[1:]:
        with pytest.raises(ActionError, match="never fills"):
            guard.check(Type(ref=element.ref, text="4111111111111111"), obs, allowed)
