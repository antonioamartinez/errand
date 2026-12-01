"""Policies that pick the next action. `make_model` turns a CLI name into one."""

from __future__ import annotations

from errand.models.base import (
    Decision,
    DecisionContext,
    DecisionError,
    Model,
    ModelError,
    StepRecord,
)
from errand.models.heuristic import HeuristicModel
from errand.models.scripted import ScriptedModel


def make_model(spec: str, *, effort: str = "low") -> Model:
    """`heuristic`, `claude` (the default Claude model) or `claude:<model id>`."""
    if spec == "heuristic":
        return HeuristicModel()
    if spec == "claude" or spec.startswith("claude:"):
        from errand.models.anthropic import DEFAULT_MODEL, ClaudeModel

        _, _, model_id = spec.partition(":")
        return ClaudeModel(model_id or DEFAULT_MODEL, effort=effort)
    raise ValueError(f"unknown model {spec!r}; use heuristic, claude or claude:<model id>")


__all__ = [
    "Decision",
    "DecisionContext",
    "DecisionError",
    "HeuristicModel",
    "Model",
    "ModelError",
    "ScriptedModel",
    "StepRecord",
    "make_model",
]
