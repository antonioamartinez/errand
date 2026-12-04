from __future__ import annotations

from collections.abc import Sequence

from errand.actions import Action, Click, Done, Navigate, Scroll, Type
from errand.agent import AgentConfig, RunResult, run_agent
from errand.browser.text import TextBrowser
from errand.checks import Check, UrlCheck
from errand.models.base import Decision, DecisionContext, ModelError
from errand.models.scripted import ScriptedModel


async def _run(
    browser: TextBrowser,
    start: str,
    actions: Sequence[Action | None],
    *,
    until: Sequence[Check] = (),
    **config: int,
) -> tuple[ScriptedModel, RunResult]:
    model = ScriptedModel(actions)
    result = await run_agent(
        "test goal", start, browser=browser, model=model, config=AgentConfig(**config), until=until
    )
    return model, result


async def test_done_with_evidence_succeeds(text_browser: TextBrowser, sites: str) -> None:
    _, result = await _run(
        text_browser,
        f"{sites}/docs/rate-limits",
        [Done(answer="600", evidence=["The Standard plan allows 600 requests per minute."])],
    )
    assert result.status == "done"
    assert result.answer == "600"
    assert result.steps == 1


async def test_a_declined_finish_is_reported_as_declined(
    text_browser: TextBrowser, sites: str
) -> None:
    _, result = await _run(
        text_browser,
        f"{sites}/library/account",
        [
            Done(
                answer="Renewing needs a PIN, which I never enter.",
                evidence=["Sign in"],
                declined=True,
            )
        ],
    )
    assert result.status == "done"
    assert result.declined


async def test_unsupported_done_is_rejected_and_the_model_is_told(
    text_browser: TextBrowser, sites: str
) -> None:
    model, result = await _run(
        text_browser,
        f"{sites}/docs",
        [
            Done(answer="600", evidence=["Standard plan allows 600"]),
            Click(ref="e6"),  # "Rate limits" in the guide list
            Done(answer="600", evidence=["Standard plan allows 600"]),
        ],
    )
    assert result.status == "done"
    assert result.history[0].outcome == "rejected"
    assert "not on the current page" in model.calls[1].notes[0]
    assert model.calls[2].observation.path == "/docs/rate-limits"


async def test_until_checks_must_pass(text_browser: TextBrowser, sites: str) -> None:
    _, result = await _run(
        text_browser,
        f"{sites}/docs",
        [Done(evidence=["Lumen API documentation"])] * 3,
        until=[UrlCheck(path_prefix="/docs/webhooks")],
    )
    assert result.status == "loop"


async def test_step_limit(text_browser: TextBrowser, sites: str) -> None:
    actions = [Navigate(url="/docs"), Navigate(url="/library"), Navigate(url="/shop")]
    _, result = await _run(text_browser, f"{sites}/", actions, max_steps=3)
    assert result.status == "step_limit"
    assert result.steps == 3
    assert result.final_url.endswith("/shop")


async def test_loop_detection_warns_then_stops(text_browser: TextBrowser, sites: str) -> None:
    model, result = await _run(text_browser, f"{sites}/lab/loop", [Click(ref="e1")] * 5)
    assert result.status == "loop"
    assert result.steps == 3
    assert any("already tried" in n for n in model.calls[2].notes)


async def test_recovers_from_a_failed_action(text_browser: TextBrowser, sites: str) -> None:
    model, result = await _run(
        text_browser,
        f"{sites}/lab/links",
        [
            Click(ref="e2"),  # off-site link: refused by the guard
            Click(ref="e1"),  # "Form lab"
            Done(evidence=["Form lab"]),
        ],
    )
    assert result.status == "done"
    assert result.history[0].outcome == "error"
    assert "outside the allowed origins" in model.calls[1].notes[0]


async def test_consecutive_failures_stop_the_run(text_browser: TextBrowser, sites: str) -> None:
    _, result = await _run(
        text_browser,
        f"{sites}/lab/signin",
        [Type(ref="e2", text="hunter2"), None, Click(ref="e42")],
    )
    assert result.status == "too_many_failures"
    outcomes = [h.outcome for h in result.history]
    assert outcomes == ["error", "error", "error"]
    assert "never fills" in result.history[0].detail
    assert result.history[1].action is None


async def test_a_success_resets_the_failure_count(text_browser: TextBrowser, sites: str) -> None:
    _, result = await _run(
        text_browser,
        f"{sites}/lab/links",
        [
            Click(ref="e2"),
            Click(ref="e2"),
            Navigate(url="/lab/links"),
            Click(ref="e2"),
            Click(ref="e2"),
            Done(evidence=["Links lab"]),
        ],
        repeat_limit=10,
    )
    assert result.status == "done"


async def test_model_errors_stop_immediately(text_browser: TextBrowser, sites: str) -> None:
    class Broken:
        name = "broken"

        async def decide(self, context: DecisionContext) -> Decision:
            raise ModelError("no network")

    result = await run_agent("x", f"{sites}/", browser=text_browser, model=Broken())
    assert result.status == "model_error"
    assert result.reason == "no network"
    assert result.steps == 1


async def test_notes_follow_the_model_across_pages(text_browser: TextBrowser, sites: str) -> None:
    model, result = await _run(
        text_browser,
        f"{sites}/shop/p/camp-mug",
        [
            Navigate(url="/shop/p/canyon-hat", note="Camp Mug   weighs\n180 g"),
            Navigate(url="/shop", note=""),
            Navigate(url="/shop/p/camp-mug", note="x" * 500),
            Done(answer="Canyon Hat", evidence=["Weight: 180 g"]),
        ],
        note_chars=40,
    )
    assert result.status == "done"
    assert model.calls[0].memory == ()
    assert model.calls[1].memory == ("on /shop/p/camp-mug: Camp Mug weighs 180 g",)
    assert model.calls[2].memory == model.calls[1].memory  # an empty note adds nothing
    assert model.calls[3].memory[-1] == "on /shop: " + "x" * 40


async def test_a_note_does_not_hide_a_loop(text_browser: TextBrowser, sites: str) -> None:
    _, result = await _run(
        text_browser,
        f"{sites}/shop",
        [Scroll(direction="down", note=f"note {i}") for i in range(3)],
    )
    assert result.status == "loop"
