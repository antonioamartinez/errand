"""The model contract. Every policy, from a fixed script to Claude, implements `Model`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from errand.actions import Action
from errand.observation import Observation

Outcome = Literal["ok", "error", "rejected"]


class ModelError(RuntimeError):
    """The model could not be reached or refused outright. The run stops."""


class DecisionError(RuntimeError):
    """The model answered but not with one valid action. The agent counts a failed step."""


@dataclass(frozen=True)
class StepRecord:
    """One finished step, as later steps (and the trace) see it."""

    index: int
    path: str
    action: Action | None  # None when the model gave no valid action
    target: str | None  # e.g. 'button "Add to cart"', resolved when the action ran
    outcome: Outcome
    detail: str = ""  # error message or reason a done was rejected

    def summary(self) -> str:
        from errand.actions import signature

        what = signature(self.action) if self.action is not None else "(no valid action)"
        line = f"{self.index}. on {self.path}: {what}"
        if self.target:
            line += f" ({self.target})"
        line += f" -> {self.outcome}"
        return line + (f": {self.detail}" if self.detail else "")


@dataclass(frozen=True)
class DecisionContext:
    goal: str
    observation: Observation
    history: Sequence[StepRecord]
    step: int
    max_steps: int
    notes: Sequence[str] = field(default_factory=tuple)  # warnings from the agent, e.g. loops
    memory: Sequence[str] = field(default_factory=tuple)  # notes the model kept, oldest first


@dataclass(frozen=True)
class Decision:
    action: Action
    thought: str = ""


class Model(Protocol):
    name: str

    async def decide(self, context: DecisionContext) -> Decision: ...
