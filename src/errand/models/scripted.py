"""Replays a fixed list of actions. Used by tests and by `errand replay`."""

from __future__ import annotations

from collections.abc import Iterable

from errand.actions import Action
from errand.models.base import Decision, DecisionContext, DecisionError, ModelError


class ScriptedModel:
    """`None` in the script stands for a step where the model gave no valid action."""

    name = "scripted"

    def __init__(self, actions: Iterable[Action | None]) -> None:
        self._actions = list(actions)
        self.calls: list[DecisionContext] = []

    async def decide(self, context: DecisionContext) -> Decision:
        self.calls.append(context)
        if len(self.calls) > len(self._actions):
            raise ModelError(f"the script has only {len(self._actions)} actions")
        action = self._actions[len(self.calls) - 1]
        if action is None:
            raise DecisionError("scripted invalid decision")
        return Decision(action, thought="scripted")
