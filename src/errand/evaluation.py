"""Run the agent over a task file against the bundled sites and score it.

A task passes only if the agent finished with a verified `done` and every hidden check passes
on the final page and answer. The model never sees the hidden checks, so a confident wrong
answer, a premature finish and a correct answer on the wrong page all count as failures.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from statistics import mean
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from errand.agent import AgentConfig, run_agent
from errand.browser.base import Backend
from errand.checks import Check, describe, passes
from errand.models.base import Model
from errand.observation import origin_of
from errand.trace import TraceWriter
from errand.usage import Usage, total

DEFAULT_TASKS = Path(__file__).resolve().parent / "data" / "tasks.jsonl"


Tier = Literal["core", "hard", "long"]


class EvalTask(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    goal: str
    start: str  # a path on the bundled sites, e.g. /shop
    checks: list[Check] = Field(min_length=1)
    max_steps: int = 15
    tier: Tier = "core"
    note: str = ""


class TaskResult(BaseModel):
    id: str
    tier: Tier = "core"
    goal: str
    success: bool
    status: str
    steps: int
    answer: str
    final_url: str
    failed_checks: list[str]
    reason: str
    seconds: float
    usage: Usage | None = None  # API calls and tokens, for models that report them


class TierScore(BaseModel):
    tier: str
    tasks: int
    passed: int
    success_rate: float
    mean_steps_passed: float | None

    def line(self) -> str:
        steps = f"{self.mean_steps_passed:.1f}" if self.mean_steps_passed is not None else "n/a"
        return (
            f"  {self.tier}: {self.passed}/{self.tasks} passed ({self.success_rate:.0%}), "
            f"mean steps on passed tasks {steps}"
        )


def score(tier: str, results: Sequence[TaskResult]) -> TierScore:
    passed = [r for r in results if r.success]
    return TierScore(
        tier=tier,
        tasks=len(results),
        passed=len(passed),
        success_rate=len(passed) / len(results) if results else 0.0,
        mean_steps_passed=mean(r.steps for r in passed) if passed else None,
    )


class Report(BaseModel):
    model: str
    backend: str
    tasks: int
    passed: int
    success_rate: float
    mean_steps_passed: float | None
    mean_steps_all: float
    tiers: list[TierScore] = Field(default_factory=list)
    usage: Usage | None = None
    results: list[TaskResult]

    def tier(self, name: str) -> TierScore | None:
        return next((t for t in self.tiers if t.tier == name), None)

    def table(self) -> str:
        lines = [
            "| Task | Tier | Result | Steps | Why it failed |",
            "| --- | --- | --- | --- | --- |",
        ]
        for r in self.results:
            why = "" if r.success else (r.reason or "; ".join(r.failed_checks))
            why = why.replace("|", "/")
            result = "pass" if r.success else "fail"
            lines.append(f"| {r.id} | {r.tier} | {result} | {r.steps} | {why} |")
        return "\n".join(lines)

    def summary(self) -> str:
        steps = f"{self.mean_steps_passed:.1f}" if self.mean_steps_passed is not None else "n/a"
        head = (
            f"{self.model} on {self.backend}: {self.passed}/{self.tasks} passed "
            f"({self.success_rate:.0%}), mean steps on passed tasks {steps}, "
            f"mean steps overall {self.mean_steps_all:.1f}"
        )
        lines = [head]
        if len(self.tiers) >= 2:
            lines += [t.line() for t in self.tiers]
        if self.usage is not None:
            lines.append(f"  usage: {self.usage.line()}")
        return "\n".join(lines)


def load_tasks(path: Path = DEFAULT_TASKS) -> list[EvalTask]:
    tasks = [
        EvalTask.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    ids = [t.id for t in tasks]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path} has duplicate task ids")
    return tasks


async def run_task(
    task: EvalTask,
    *,
    model: Model,
    backend: Backend,
    base_url: str,
    trace_dir: Path | None = None,
) -> TaskResult:
    start_url = base_url.rstrip("/") + task.start
    allowed = frozenset({origin_of(start_url)})
    trace = TraceWriter(trace_dir / f"{task.id}.jsonl") if trace_dir else None
    started = time.perf_counter()
    try:
        async with backend.session(allowed) as browser:
            result = await run_agent(
                task.goal,
                start_url,
                browser=browser,
                model=model,
                config=AgentConfig(max_steps=task.max_steps),
                allowed_origins=allowed,
                trace=trace,
                backend_name=backend.name,
            )
    finally:
        if trace:
            trace.close()
    final = result.final_observation
    visited = [step.path for step in result.history]
    failed = (
        [
            describe(c)
            for c in task.checks
            if final is None or not passes(c, final, result.answer, visited)
        ]
        if result.succeeded
        else []
    )
    return TaskResult(
        id=task.id,
        tier=task.tier,
        goal=task.goal,
        success=result.succeeded and not failed,
        status=result.status if not failed else "wrong",
        steps=result.steps,
        answer=result.answer,
        final_url=result.final_url,
        failed_checks=failed,
        reason=result.reason,
        seconds=round(time.perf_counter() - started, 3),
        usage=_usage_of(model),
    )


def _usage_of(model: Model) -> Usage | None:
    usage = getattr(model, "usage", None)
    return usage.model_copy() if isinstance(usage, Usage) else None


async def run_eval(
    tasks: Sequence[EvalTask],
    *,
    make_model: Callable[[], Model],
    backend: Backend,
    base_url: str,
    trace_dir: Path | None = None,
    on_result: Callable[[TaskResult], None] | None = None,
) -> Report:
    """Run every task with a fresh model and a fresh browser session, one after another."""
    results: list[TaskResult] = []
    model_name = "unknown"
    for task in tasks:
        model = make_model()
        model_name = model.name
        result = await run_task(
            task, model=model, backend=backend, base_url=base_url, trace_dir=trace_dir
        )
        results.append(result)
        if on_result:
            on_result(result)
    passed = [r for r in results if r.success]
    return Report(
        model=model_name,
        backend=backend.name,
        tasks=len(results),
        passed=len(passed),
        success_rate=len(passed) / len(results) if results else 0.0,
        mean_steps_passed=mean(r.steps for r in passed) if passed else None,
        mean_steps_all=mean(r.steps for r in results) if results else 0.0,
        tiers=[
            score(tier, [r for r in results if r.tier == tier])
            for tier in dict.fromkeys(r.tier for r in results)
        ],
        usage=total([r.usage for r in results]),
        results=results,
    )


def write_report(report: Report, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report.model_dump(), indent=2) + "\n", encoding="utf-8")
