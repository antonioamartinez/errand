"""Combine several eval runs of the same task set into one result with its spread.

One run of a model that samples is one draw: 10 of 10 can be luck. Running the same tasks N
times and reporting each task's pass count, the lowest, mean and highest success rate across
runs, and an interval on the pooled rate shows how much of a score is the model and how much
is the draw.

The interval is a 95% Wilson score interval on all attempts pooled (passes over runs times
tasks). It treats every attempt as independent, which repeated runs of the same tasks are not,
so read it as a rough guide to run-to-run noise on this task set, not as a claim about tasks
outside it.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path
from statistics import mean

from pydantic import BaseModel

from errand.evaluation import Report
from errand.usage import Usage, total

Z_95 = 1.959964


def wilson(passed: int, attempts: int, z: float = Z_95) -> tuple[float, float]:
    """The Wilson score interval for `passed` successes out of `attempts`."""
    if attempts == 0:
        return (0.0, 1.0)
    p = passed / attempts
    denom = 1 + z * z / attempts
    center = (p + z * z / (2 * attempts)) / denom
    half = z * math.sqrt(p * (1 - p) / attempts + z * z / (4 * attempts * attempts)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


class RateSpread(BaseModel):
    scope: str  # "all" or a tier: "core", "hard" or "long"
    tasks: int
    passed_per_run: list[int]
    mean_rate: float
    min_rate: float
    max_rate: float
    low_95: float
    high_95: float

    def line(self) -> str:
        runs = ", ".join(str(p) for p in self.passed_per_run)
        return (
            f"  {self.scope}: passed {runs} of {self.tasks} per run; "
            f"mean {self.mean_rate:.0%}, min {self.min_rate:.0%}, max {self.max_rate:.0%}, "
            f"95% interval {self.low_95:.0%} to {self.high_95:.0%}"
        )


class TaskSpread(BaseModel):
    id: str
    tier: str
    passed: int
    runs: int
    mean_steps_passed: float | None
    steps_range: tuple[int, int] | None  # fewest and most steps over the passed runs
    failures: list[str]  # why each failed run failed


class Spread(BaseModel):
    model: str
    backend: str
    runs: int
    scopes: list[RateSpread]
    tasks: list[TaskSpread]
    usage: Usage | None = None
    reports: list[Report]

    def summary(self) -> str:
        lines = [f"{self.model} on {self.backend}, {self.runs} runs:"]
        lines += [s.line() for s in self.scopes]
        if self.usage is not None:
            per_run = self.usage.cost_usd / self.runs
            lines.append(f"  usage: {self.usage.line()}; about ${per_run:.2f} per run")
        return "\n".join(lines)

    def table(self) -> str:
        lines = [
            "| Task | Tier | Passed | Steps when passed (mean, range) | Why it failed |",
            "| --- | --- | --- | --- | --- |",
        ]
        for t in self.tasks:
            steps = "n/a"
            if t.mean_steps_passed is not None and t.steps_range is not None:
                low, high = t.steps_range
                span = str(low) if low == high else f"{low} to {high}"
                steps = f"{t.mean_steps_passed:.1f} ({span})"
            why = "; ".join(t.failures).replace("|", "/")
            lines.append(f"| {t.id} | {t.tier} | {t.passed} of {t.runs} | {steps} | {why} |")
        return "\n".join(lines)


def _scope(name: str, reports: Sequence[Report]) -> RateSpread:
    picked = [[r for r in rep.results if name == "all" or r.tier == name] for rep in reports]
    tasks = len(picked[0])
    passed = [sum(r.success for r in run) for run in picked]
    rates = [p / tasks for p in passed]
    low, high = wilson(sum(passed), tasks * len(reports))
    return RateSpread(
        scope=name,
        tasks=tasks,
        passed_per_run=passed,
        mean_rate=mean(rates),
        min_rate=min(rates),
        max_rate=max(rates),
        low_95=low,
        high_95=high,
    )


def combine(reports: Sequence[Report]) -> Spread:
    """Combine reports from runs of the same model, backend and tasks."""
    if not reports:
        raise ValueError("no reports to combine")
    first = reports[0]
    ids = [r.id for r in first.results]
    for rep in reports[1:]:
        if (rep.model, rep.backend) != (first.model, first.backend):
            raise ValueError(
                f"cannot combine {rep.model} on {rep.backend} with {first.model} on {first.backend}"
            )
        if [r.id for r in rep.results] != ids:
            raise ValueError("every report must cover the same tasks in the same order")

    tasks = []
    for i, task_id in enumerate(ids):
        runs = [rep.results[i] for rep in reports]
        passed = [r for r in runs if r.success]
        tasks.append(
            TaskSpread(
                id=task_id,
                tier=runs[0].tier,
                passed=len(passed),
                runs=len(runs),
                mean_steps_passed=mean(r.steps for r in passed) if passed else None,
                steps_range=(min(r.steps for r in passed), max(r.steps for r in passed))
                if passed
                else None,
                failures=[r.reason or "; ".join(r.failed_checks) for r in runs if not r.success],
            )
        )
    tiers = list(dict.fromkeys(r.tier for r in first.results))
    scopes = [_scope("all", reports)]
    if len(tiers) > 1:
        scopes += [_scope(t, reports) for t in tiers]
    return Spread(
        model=first.model,
        backend=first.backend,
        runs=len(reports),
        scopes=scopes,
        tasks=tasks,
        usage=total([rep.usage for rep in reports]),
        reports=list(reports),
    )


def load_reports(paths: Sequence[Path]) -> list[Report]:
    return [Report.model_validate_json(p.read_text(encoding="utf-8")) for p in paths]


def write_spread(spread: Spread, path: Path) -> None:
    """Write the spread as JSON, with a Markdown summary and per-task table next to it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(spread.model_dump(), indent=2) + "\n", encoding="utf-8")
    path.with_suffix(".md").write_text(
        f"```text\n{spread.summary()}\n```\n\n{spread.table()}\n", encoding="utf-8"
    )
