"""Re-run a recorded trace and check that every step sees the same page state.

The recorded actions are fed back through the real agent loop (guard, loop detection, done
verification included) with a scripted model, so a replay exercises the same code as the
original run. A step whose page fingerprint differs means the site, the backend or the agent
changed behaviour since the trace was recorded.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from errand.actions import Action, Navigate
from errand.agent import AgentConfig, RunResult, run_agent
from errand.browser.base import Backend
from errand.models.scripted import ScriptedModel
from errand.observation import origin_of
from errand.trace import load_trace


@dataclass
class ReplayResult:
    result: RunResult
    expected_status: str | None
    mismatches: list[str] = field(default_factory=list)

    @property
    def matches(self) -> bool:
        return not self.mismatches


def _rebase(action: Action | None, old: str, new: str) -> Action | None:
    if isinstance(action, Navigate) and action.url.startswith(old):
        return Navigate(url=new + action.url.removeprefix(old))
    return action


async def replay(path: Path, *, backend: Backend, base_url: str | None = None) -> ReplayResult:
    """Replay `path`. `base_url` moves a trace recorded on one port of the sites to another."""
    trace = load_trace(path)
    header = trace.header
    old_origin = origin_of(header.start_url)
    new_origin = origin_of(base_url) if base_url else old_origin
    start = new_origin + header.start_url.removeprefix(old_origin)
    allowed = frozenset(
        new_origin if origin == old_origin else origin for origin in header.allowed_origins
    )
    actions = [_rebase(step.action, old_origin, new_origin) for step in trace.steps]
    async with backend.session(allowed) as browser:
        result = await run_agent(
            header.goal,
            start,
            browser=browser,
            model=ScriptedModel(actions),
            config=AgentConfig(max_steps=header.max_steps),
            until=header.until,
            allowed_origins=allowed,
            backend_name=backend.name,
        )
    mismatches: list[str] = []
    for index, (step, seen) in enumerate(zip(trace.steps, result.fingerprints, strict=False), 1):
        if step.fingerprint != seen:
            mismatches.append(f"step {index}: page state differs from the recording")
    if len(result.fingerprints) != len(trace.steps):
        mismatches.append(
            f"recorded {len(trace.steps)} steps, replay took {len(result.fingerprints)}"
        )
    expected = trace.result.status if trace.result else None
    if expected is not None and expected != result.status:
        mismatches.append(f"recorded status {expected}, replay ended {result.status}")
    return ReplayResult(result=result, expected_status=expected, mismatches=mismatches)
