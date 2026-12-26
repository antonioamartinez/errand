from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from errand.actions import Click, Done, Scroll, Type
from errand.models import HeuristicModel, make_model
from errand.models.anthropic import ClaudeModel
from errand.models.base import DecisionContext, DecisionError, ModelError, StepRecord
from errand.models.heuristic import keywords, stem, terms
from errand.models.prompt import TOOLS, render_context
from errand.observation import Element, Observation


def _ctx(
    goal: str,
    text: str = "",
    elements: tuple[Element, ...] = (),
    history: tuple[StepRecord, ...] = (),
    path: str = "/",
) -> DecisionContext:
    obs = Observation(url=f"http://127.0.0.1:1{path}", title="t", elements=elements, text=text)
    return DecisionContext(goal=goal, observation=obs, history=history, step=1, max_steps=15)


# -- heuristic ------------------------------------------------------------------------------


def test_stemming_matches_related_forms() -> None:
    assert stem("reservation") == stem("reserve")
    assert stem("retried") == stem("retry")
    assert stem("copies") == stem("copy")
    assert terms("The Rate Limits, rate limit!") == ["rat", "limit"]
    assert keywords("Can I buy Trekking Poles right now?") == ["buy", "trekking", "poles"]


async def test_heuristic_answers_from_a_matching_line_with_a_number() -> None:
    ctx = _ctx(
        "What is the rate limit on Lumen's Standard plan?",
        "Rate limits\nThe Free plan allows 60 requests per minute.\n"
        "The Standard plan allows 600 requests per minute.",
    )
    decision = await HeuristicModel().decide(ctx)
    line = "The Standard plan allows 600 requests per minute."
    assert decision.action == Done(answer=line, evidence=[line])


async def test_heuristic_follows_the_best_link_then_searches() -> None:
    links = (
        Element(ref="e1", role="link", name="Home", href="http://127.0.0.1:1/"),
        Element(ref="e2", role="textbox", name="Search the docs", value=""),
        Element(ref="e3", role="button", name="Search"),
        Element(ref="e4", role="link", name="Webhooks", href="http://127.0.0.1:1/docs/webhooks"),
    )
    goal = "How many times does Lumen retry a failed webhook delivery?"
    assert (await HeuristicModel().decide(_ctx(goal, elements=links))).action == Click(ref="e4")
    other = "What is the maximum page size?"
    decision = await HeuristicModel().decide(_ctx(other, elements=links))
    assert decision.action == Type(ref="e2", text="maximum page size", submit=True)


async def test_heuristic_sets_quantity_then_submits_then_confirms() -> None:
    goal = "Add two pairs of Merino Crew Socks to my cart."
    qty = Element(ref="e4", role="spinbutton", name="Quantity", value="1")
    add = Element(ref="e5", role="button", name="Add to cart")
    model = HeuristicModel()
    first = await model.decide(_ctx(goal, elements=(qty, add), path="/shop/p/socks"))
    assert first.action == Type(ref="e4", text="2")
    set_qty = qty.model_copy(update={"value": "2"})
    second = await model.decide(_ctx(goal, elements=(set_qty, add), path="/shop/p/socks"))
    assert second.action == Click(ref="e5")
    after = StepRecord(1, "/shop/p/socks", Click(ref="e5"), 'button "Add to cart"', "ok")
    third = await model.decide(
        _ctx(goal, "Your cart\nAdded Merino Crew Socks to your cart.", history=(after,))
    )
    assert isinstance(third.action, Done)
    assert third.action.evidence == ["Added Merino Crew Socks to your cart."]


async def test_heuristic_never_picks_sensitive_or_offsite_elements() -> None:
    elements = (
        Element(ref="e1", role="textbox", name="Card number", value="", sensitive=True),
        Element(ref="e2", role="link", name="Card offers", href="http://example.invalid/"),
    )
    decision = await HeuristicModel().decide(_ctx("Pay with my card number", elements=elements))
    assert decision.action == Scroll(direction="down")


def test_make_model() -> None:
    assert make_model("heuristic").name == "heuristic"
    with pytest.raises(ValueError, match="unknown model"):
        make_model("gpt")


# -- Claude, with a fake client -------------------------------------------------------------


class FakeMessages:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


def _claude(response: Any = None, error: Exception | None = None) -> tuple[ClaudeModel, Any]:
    messages = FakeMessages(response, error)
    client = SimpleNamespace(beta=SimpleNamespace(messages=messages))
    return ClaudeModel(client=cast(Any, client)), messages


def _reply(*blocks: Any, stop: str = "tool_use") -> Any:
    return SimpleNamespace(stop_reason=stop, content=list(blocks))


def _text(text: str) -> Any:
    return SimpleNamespace(type="text", text=text)


def _tool(name: str, **args: Any) -> Any:
    return SimpleNamespace(type="tool_use", name=name, input=args)


async def test_claude_turns_a_tool_call_into_an_action() -> None:
    model, messages = _claude(_reply(_text("Open the webhooks guide."), _tool("click", ref="e4")))
    decision = await model.decide(_ctx("goal", "page"))
    assert decision.action == Click(ref="e4")
    assert decision.thought == "Open the webhooks guide."
    sent = messages.calls[0]
    assert sent["model"] == "claude-opus-5-5"
    assert sent["tool_choice"] == {"type": "auto"}
    assert sent["fallbacks"] == "default"
    assert sent["output_config"] == {"effort": "low"}
    assert all(tool["strict"] for tool in sent["tools"])
    assert sent["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "Goal: goal" in sent["messages"][0]["content"]


async def test_claude_done_and_errors() -> None:
    model, _ = _claude(_reply(_tool("done", answer="8", evidence=["retried 8 times"])))
    assert (await model.decide(_ctx("g"))).action == Done(answer="8", evidence=["retried 8 times"])

    model, _ = _claude(_reply(_text("I think we are done."), stop="end_turn"))
    with pytest.raises(DecisionError, match="did not call"):
        await model.decide(_ctx("g"))

    model, _ = _claude(_reply(_tool("done", answer="x", evidence=[])))
    with pytest.raises(DecisionError, match="invalid done"):
        await model.decide(_ctx("g"))

    model, _ = _claude(_reply(stop="refusal"))
    with pytest.raises(ModelError, match="declined"):
        await model.decide(_ctx("g"))

    model, _ = _claude(_reply(_text("..."), stop="max_tokens"))
    with pytest.raises(DecisionError, match="max_tokens"):
        await model.decide(_ctx("g"))


async def test_claude_api_errors_become_model_errors() -> None:
    import anthropic
    import httpx

    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    model, _ = _claude(error=anthropic.APIConnectionError(request=request))
    with pytest.raises(ModelError, match="Anthropic API error"):
        await model.decide(_ctx("g"))


def test_tool_schemas_match_the_action_models() -> None:
    names = {tool["name"] for tool in TOOLS}
    assert names == {"click", "type", "navigate", "scroll", "done"}
    for tool in TOOLS:
        assert tool["input_schema"]["additionalProperties"] is False
        assert "note" in tool["input_schema"]["required"]


def test_render_context_includes_history_and_notes() -> None:
    record = StepRecord(1, "/docs", Click(ref="e2"), 'link "Webhooks"', "error", "timed out")
    ctx = DecisionContext(
        goal="find it",
        observation=Observation(url="http://127.0.0.1:1/", title="t", elements=(), text="x"),
        history=(record,),
        step=2,
        max_steps=15,
        notes=("Your last step failed: timed out",),
        memory=("on /shop/p/mug: Camp Mug weighs 180 g",),
    )
    rendered = render_context(ctx)
    assert "Your notes so far:\n- on /shop/p/mug: Camp Mug weighs 180 g" in rendered
    assert '1. on /docs: click e2 (link "Webhooks") -> error: timed out' in rendered
    assert "- Your last step failed: timed out" in rendered
    assert "Step 2 of 15." in rendered


def test_render_context_stays_bounded_on_a_huge_page() -> None:
    # 5,000 elements with 1,000-character names, 100,000-character links, values and title,
    # and 1 MB of text would be millions of tokens if sent whole. The prompt is cut and says so.
    box = Element(ref="e0", role="textbox", name="q", value="v" * 100_000)
    links = (
        box,
        *(
            Element(
                ref=f"e{i}",
                role="link",
                name=f"item {i} " + "n" * 1000,
                href="https://elsewhere.example/" + "h" * 100_000,
            )
            for i in range(1, 5000)
        ),
    )
    memory = tuple(f"on /p/{i}: " + "m" * 300 for i in range(20))
    history = tuple(StepRecord(i, "/", Scroll(direction="down"), None, "ok") for i in range(8))
    ctx = DecisionContext(
        goal="find it",
        observation=Observation(
            url="http://127.0.0.1:1/", title="T" * 100_000, elements=links, text="x" * 1_000_000
        ),
        history=history,
        step=9,
        max_steps=15,
        memory=memory,
    )
    rendered = render_context(ctx)
    assert len(rendered) < 100_000  # about 25k tokens at worst
    assert "[e149] link" in rendered
    assert "[e150] link" not in rendered
    assert "... (4850 more elements not shown)" in rendered
    assert "(996000 more chars)" in rendered
    assert f"value='{'v' * 200}...'" in rendered
    for long_run in ("v" * 201, "h" * 201, "T" * 201):
        assert long_run not in rendered


async def test_missing_credentials_become_a_model_error() -> None:
    model, _ = _claude(error=TypeError("Could not resolve authentication method."))
    with pytest.raises(ModelError, match="ANTHROPIC_API_KEY"):
        await model.decide(_ctx("g"))
