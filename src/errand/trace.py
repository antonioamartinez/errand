"""JSON Lines traces: one header, one line per step, one result line.

A trace records what the model saw (the rendered observation and its fingerprint), what it
chose and why, and what happened. `errand replay` feeds the recorded actions back through the
agent against a fresh browser and checks that every step sees the same page state.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TextIO

from pydantic import BaseModel, Field

from errand.actions import Action
from errand.checks import Check
from errand.models.base import Outcome


class TraceHeader(BaseModel):
    type: Literal["run"] = "run"
    goal: str
    start_url: str
    model: str
    backend: str
    max_steps: int
    until: list[Check] = Field(default_factory=list)
    allowed_origins: list[str]
    started_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class TraceStep(BaseModel):
    type: Literal["step"] = "step"
    index: int
    url: str
    fingerprint: str
    observation: str
    thought: str
    action: Action | None
    target: str | None
    outcome: Outcome
    detail: str = ""
    duration_ms: float


class TraceResult(BaseModel):
    type: Literal["result"] = "result"
    status: str
    answer: str
    steps: int
    final_url: str
    reason: str = ""


class Trace(BaseModel):
    header: TraceHeader
    steps: list[TraceStep]
    result: TraceResult | None


class TraceWriter:
    """Appends and flushes each line as it happens, so a crashed run still leaves a trace."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._fh: TextIO = path.open("w", encoding="utf-8")

    def write(self, record: TraceHeader | TraceStep | TraceResult) -> None:
        self._fh.write(record.model_dump_json() + "\n")
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()


def load_trace(path: Path) -> Trace:
    header: TraceHeader | None = None
    steps: list[TraceStep] = []
    result: TraceResult | None = None
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        raw: dict[str, Any] = json.loads(line)
        kind = raw.get("type")
        if kind == "run":
            header = TraceHeader.model_validate(raw)
        elif kind == "step":
            steps.append(TraceStep.model_validate(raw))
        elif kind == "result":
            result = TraceResult.model_validate(raw)
        else:
            raise ValueError(f"{path}:{number}: unknown record type {kind!r}")
    if header is None:
        raise ValueError(f"{path} has no run header")
    return Trace(header=header, steps=steps, result=result)
