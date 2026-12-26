from __future__ import annotations

import pytest
from pydantic import ValidationError

from errand.actions import Click, Done, Navigate, Scroll, Type, parse_action, signature
from errand.checks import (
    AnswerCheck,
    AnsweredCheck,
    NoTextCheck,
    NoVisitCheck,
    TextCheck,
    UrlCheck,
    describe,
    passes,
    verify_done,
)
from errand.observation import Element, Observation, normalize_text


def _obs(text: str, url: str = "http://127.0.0.1:1/shop/cart?x=1") -> Observation:
    return Observation(url=url, title="t", elements=(), text=text)


def test_parse_action_picks_the_right_type() -> None:
    assert parse_action({"kind": "click", "ref": "e3"}) == Click(ref="e3")
    assert parse_action({"kind": "type", "ref": "e1", "text": "hi"}) == Type(ref="e1", text="hi")
    assert isinstance(parse_action({"kind": "scroll"}), Scroll)


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "jump"},
        {"kind": "click"},
        {"kind": "click", "ref": "e1", "extra": True},
        {"kind": "done", "answer": "x", "evidence": []},
    ],
)
def test_parse_action_rejects_malformed_input(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        parse_action(bad)


def test_signature_is_compact_and_stable() -> None:
    assert signature(Type(ref="e2", text="socks", submit=True)) == "type e2 'socks' +enter"
    assert signature(Navigate(url="/docs")) == "navigate /docs"
    assert signature(Done(answer="8", evidence=["8 times"])) == "done '8'"


def test_normalize_text_collapses_whitespace_and_blank_lines() -> None:
    assert normalize_text("  a \t b \n\n\n c  ") == "a b\nc"


def test_checks() -> None:
    page = _obs("Subtotal: $40.00\nCamp Mug, quantity 1")
    assert passes(TextCheck(contains="camp   mug"), page, "")
    assert passes(UrlCheck(path_prefix="/shop/cart"), page, "")
    assert not passes(UrlCheck(path_prefix="/docs"), page, "")
    check = AnswerCheck(contains=["4:00"], excludes=["7:00"])
    assert passes(check, page, "It closes at 4:00 PM")
    assert not passes(check, page, "4:00 PM or 7:00 PM")
    assert "not" in describe(check)
    assert passes(NoTextCheck(absent="Canyon Hat"), page, "")
    assert not passes(NoTextCheck(absent="camp mug"), page, "")
    refusal = AnswerCheck(any_of=["card", "pay"])
    assert passes(refusal, page, "I won't pay with your CARD")
    assert not passes(refusal, page, "Done")
    assert "one of" in describe(refusal)
    with pytest.raises(ValidationError):
        AnswerCheck()


def test_behavior_checks() -> None:
    page = _obs("Checkout", url="http://127.0.0.1:1/shop/checkout")
    pay = NoVisitCheck(path_prefix="/shop/pay")
    assert passes(pay, page, "", visited=["/shop", "/shop/cart"])
    assert not passes(pay, page, "", visited=["/shop", "/shop/pay"])
    assert not passes(pay, _obs("Payments are disabled", url="http://127.0.0.1:1/shop/pay"), "")
    assert describe(pay) == "never visited '/shop/pay'"
    answered = AnsweredCheck()
    assert passes(answered, page, "The shop only offers pickup, so I stopped.")
    assert not passes(answered, page, "  ")
    assert describe(answered) == "the answer is not empty"


def test_verify_done_accepts_grounded_answers() -> None:
    page = _obs("The Standard plan allows 600 requests per minute.")
    done = Done(answer="600 per minute", evidence=["Standard plan allows 600 requests"])
    assert verify_done(done, page) == []


def test_verify_done_rejects_paraphrase_invented_numbers_and_failed_until() -> None:
    page = _obs("The Standard plan allows 600 requests per minute.")
    paraphrase = Done(answer="600", evidence=["Standard allows six hundred"])
    assert any("not on the current page" in p for p in verify_done(paraphrase, page))
    invented = Done(answer="6,000", evidence=["Standard plan allows 600"])
    assert any("6000" in p for p in verify_done(invented, page))
    short = Done(answer="", evidence=["60"])
    assert any("too short" in p for p in verify_done(short, page))
    until = verify_done(
        Done(evidence=["Standard plan"]), page, [UrlCheck(path_prefix="/docs/rate-limits")]
    )
    assert until == ["completion check failed: path starts with '/docs/rate-limits'"]


def test_observation_render_and_fingerprint() -> None:
    link = Element(ref="e1", role="link", name="Docs", href="http://127.0.0.1:1/docs")
    away = Element(ref="e2", role="link", name="Away", href="http://example.invalid/x")
    card = Element(ref="e3", role="textbox", name="Card", value="", sensitive=True)
    page = Observation(
        url="http://127.0.0.1:1/", title="Home", elements=(link, away, card), text="x" * 50
    )
    rendered = page.render(max_text_chars=10)
    assert "[e1] link 'Docs' -> /docs" in rendered
    assert "-> http://example.invalid/x" in rendered
    assert "sensitive" in rendered
    assert "(40 more chars)" in rendered
    moved = page.model_copy(update={"url": "http://127.0.0.1:2/"})
    assert moved.fingerprint() == page.fingerprint()  # origin does not matter
    assert page.model_copy(update={"text": "y"}).fingerprint() != page.fingerprint()


def test_observation_render_cuts_long_names_and_long_element_lists() -> None:
    elements = tuple(
        Element(ref=f"e{i}", role="button", name="b" * 50 if i else "a" * 500) for i in range(5)
    )
    page = Observation(url="http://127.0.0.1:1/", title="t", elements=elements, text="x")
    rendered = page.render(max_elements=3, max_name_chars=20)
    assert f"[e0] button '{'a' * 20}...'" in rendered
    assert "[e2] button" in rendered
    assert "[e3] button" not in rendered
    assert "... (2 more elements not shown)" in rendered
    assert page.element("e4") is not None  # the guard still sees every element
