"""The agent loop: observe, decide one action, check it, execute it, repeat.

The loop ends in exactly one of five ways:

* ``done``: the model claimed completion and `verify_done` accepted the claim,
* ``step_limit``: the step budget ran out,
* ``loop``: the same action was chosen on the same page state too many times,
* ``too_many_failures``: several actions in a row failed or were rejected,
* ``model_error``: the model could not be reached or refused.

Only the first is a success. A `done` the page does not support counts as a failed step, and
the model is told why, so it can go and find the proof or keep working.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from errand.actions import Action, Done, signature
from errand.browser import guard
from errand.browser.base import ActionError, Browser
from errand.checks import Check, verify_done
from errand.models.base import (
    DecisionContext,
    DecisionError,
    Model,
    ModelError,
    Outcome,
    StepRecord,
)
from errand.observation import Observation, origin_of
from errand.trace import TraceHeader, TraceResult, TraceStep, TraceWriter

Status = Literal["done", "step_limit", "loop", "too_many_failures", "model_error"]


@dataclass(frozen=True)
class AgentConfig:
    max_steps: int = 15
    max_consecutive_failures: int = 3
    repeat_warning: int = 2  # same action on the same page state: warn the model
    repeat_limit: int = 3  # ...and stop at this many
    history_window: int = 8  # how many past steps the model is shown
    memory_limit: int = 20  # how many kept notes the model is shown (newest win)
    note_chars: int = 300  # longer notes are cut to this


@dataclass
class RunResult:
    status: Status
    answer: str
    steps: int
    final_url: str
    reason: str = ""
    declined: bool = False  # finished on purpose without reaching the goal (payment, sign-in)
    history: list[StepRecord] = field(default_factory=list)
    fingerprints: list[str] = field(default_factory=list)
    final_observation: Observation | None = None

    @property
    def succeeded(self) -> bool:
        return self.status == "done"


class LoopDetector:
    """Counts (page state, action) pairs. Revisiting a page is fine; redoing the same thing on
    it with the same result is how agents burn their budget."""

    def __init__(self, warning: int, limit: int) -> None:
        self._seen: Counter[tuple[str, str]] = Counter()
        self._warning = warning
        self._limit = limit

    def record(self, fingerprint: str, action: Action) -> Literal["ok", "warn", "stop"]:
        key = (fingerprint, signature(action))
        self._seen[key] += 1
        count = self._seen[key]
        if count >= self._limit:
            return "stop"
        return "warn" if count >= self._warning else "ok"


async def run_agent(
    goal: str,
    start_url: str,
    *,
    browser: Browser,
    model: Model,
    config: AgentConfig | None = None,
    until: Sequence[Check] = (),
    allowed_origins: frozenset[str] | None = None,
    trace: TraceWriter | None = None,
    backend_name: str = "unknown",
) -> RunResult:
    config = config or AgentConfig()
    allowed = allowed_origins or frozenset({origin_of(start_url)})
    if trace:
        trace.write(
            TraceHeader(
                goal=goal,
                start_url=start_url,
                model=model.name,
                backend=backend_name,
                max_steps=config.max_steps,
                until=list(until),
                allowed_origins=sorted(allowed),
            )
        )

    history: list[StepRecord] = []
    fingerprints: list[str] = []
    loops = LoopDetector(config.repeat_warning, config.repeat_limit)
    notes: list[str] = []
    memory: list[str] = []
    failures = 0
    status: Status = "step_limit"
    answer = ""
    declined = False
    reason = f"used all {config.max_steps} steps without a verified finish"

    guard.check_origin(start_url, allowed)
    await browser.goto(start_url)
    observation = await browser.observe()

    for index in range(1, config.max_steps + 1):
        started = time.perf_counter()
        fingerprints.append(observation.fingerprint())
        context = DecisionContext(
            goal=goal,
            observation=observation,
            history=tuple(history[-config.history_window :]),
            step=index,
            max_steps=config.max_steps,
            notes=tuple(notes),
            memory=tuple(memory[-config.memory_limit :]),
        )
        notes = []
        action: Action | None = None
        thought = ""
        target: str | None = None
        outcome: Outcome = "ok"
        detail = ""
        stop: tuple[Status, str] | None = None

        try:
            decision = await model.decide(context)
            action, thought = decision.action, decision.thought
        except ModelError as exc:
            stop = ("model_error", str(exc))
            outcome, detail = "error", str(exc)
        except DecisionError as exc:
            outcome, detail = "error", f"invalid decision: {exc}"

        if action is not None and action.note.strip():
            note = " ".join(action.note.split())[: config.note_chars]
            memory.append(f"on {context.observation.path}: {note}")

        if action is not None:
            verdict = loops.record(observation.fingerprint(), action)
            if verdict == "stop":
                stop = ("loop", f"repeated `{signature(action)}` on the same page state")
                outcome, detail = "rejected", "loop detected"
            else:
                if verdict == "warn":
                    notes.append(
                        f"You already tried `{signature(action)}` on this exact page and it did "
                        "not get you closer. Do something different."
                    )
                if isinstance(action, Done):
                    problems = verify_done(action, observation, until)
                    if problems:
                        outcome, detail = "rejected", "; ".join(problems)
                    else:
                        stop = ("done", "")
                        answer = action.answer
                        declined = action.declined
                else:
                    try:
                        checked = guard.check(action, observation, allowed)
                        element = observation.element(getattr(action, "ref", ""))
                        target = element.describe() if element else None
                        await browser.execute(checked)
                    except ActionError as exc:
                        outcome, detail = "error", str(exc)
                    observation = await browser.observe()

        record = StepRecord(
            index=index,
            path=context.observation.path,
            action=action,
            target=target,
            outcome=outcome,
            detail=detail,
        )
        history.append(record)
        if trace:
            trace.write(
                TraceStep(
                    index=index,
                    url=context.observation.url,
                    fingerprint=fingerprints[-1],
                    observation=context.observation.render(),
                    thought=thought,
                    action=action,
                    target=target,
                    outcome=outcome,
                    detail=detail,
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                )
            )

        if stop is None and outcome != "ok":
            failures += 1
            if failures >= config.max_consecutive_failures:
                stop = ("too_many_failures", f"{failures} failed steps in a row; last: {detail}")
        elif outcome == "ok":
            failures = 0
        if outcome != "ok" and stop is None:
            notes.append(f"Your last step failed: {detail}")

        if stop is not None:
            status, reason = stop
            break

    result = RunResult(
        status=status,
        answer=answer,
        steps=len(history),
        final_url=observation.url,
        reason=reason if status != "done" else "",
        declined=declined,
        history=history,
        fingerprints=fingerprints,
        final_observation=observation,
    )
    if trace:
        trace.write(
            TraceResult(
                status=result.status,
                answer=result.answer,
                steps=result.steps,
                final_url=result.final_url,
                reason=result.reason,
            )
        )
    return result
