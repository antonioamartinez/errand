from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from errand.cli import main
from errand.evaluation import Report, TaskResult
from errand.models.anthropic import ClaudeModel
from errand.spread import combine, wilson
from errand.usage import Usage, total


def _usage(**tokens: int) -> Any:
    return SimpleNamespace(
        input_tokens=tokens.get("input", 0),
        output_tokens=tokens.get("output", 0),
        cache_creation_input_tokens=tokens.get("write", 0),
        cache_read_input_tokens=tokens.get("read", 0),
    )


def test_usage_prices_each_call_by_the_model_that_answered() -> None:
    usage = Usage()
    usage.record("claude-opus-5-5", _usage(input=1_000_000, output=100_000, read=1_000_000))
    assert usage.cost_usd == pytest.approx(4.0 + 2.0 + 0.2)
    usage.record("claude-opus-5-5", _usage(write=1_000_000))
    assert usage.cost_usd == pytest.approx(11.2)
    usage.record("some-other-model", _usage(input=10))
    assert (usage.calls, usage.unpriced_calls, usage.input_tokens) == (3, 1, 1_000_010)
    assert "plus 1 unpriced calls" in usage.line()
    assert total([None, None]) is None
    both = total([usage, None, Usage(calls=1, cost_usd=1.0)])
    assert both is not None
    assert (both.calls, both.cost_usd) == (4, pytest.approx(12.2))


async def test_claude_records_usage_per_call() -> None:
    reply = SimpleNamespace(
        stop_reason="tool_use",
        model="claude-opus-5-5",
        usage=_usage(input=1_000, output=500, read=2_000),
        content=[SimpleNamespace(type="tool_use", name="click", input={"ref": "e1", "note": ""})],
    )

    class Messages:
        async def create(self, **kwargs: Any) -> Any:
            return reply

    client = SimpleNamespace(beta=SimpleNamespace(messages=Messages()))
    model = ClaudeModel(client=cast(Any, client))
    from errand.models.base import DecisionContext
    from errand.observation import Observation

    ctx = DecisionContext(
        goal="g",
        observation=Observation(url="http://127.0.0.1:1/", title="t", elements=(), text="x"),
        history=(),
        step=1,
        max_steps=15,
    )
    await model.decide(ctx)
    await model.decide(ctx)
    assert model.usage.calls == 2
    assert model.usage.output_tokens == 1_000
    assert model.usage.cost_usd == pytest.approx(2 * (0.004 + 0.01 + 0.0004))


def test_wilson_interval() -> None:
    low, high = wilson(20, 20)
    assert high == 1.0
    assert low == pytest.approx(0.8389, abs=1e-3)
    low, high = wilson(5, 10)
    assert (low, high) == (pytest.approx(0.2366, abs=1e-3), pytest.approx(0.7634, abs=1e-3))
    assert wilson(0, 0) == (0.0, 1.0)


def _result(task_id: str, tier: str, success: bool, steps: int = 3) -> TaskResult:
    return TaskResult(
        id=task_id,
        tier=cast(Any, tier),
        goal="g",
        success=success,
        status="done" if success else "step_limit",
        steps=steps,
        answer="",
        final_url="",
        failed_checks=[],
        reason="" if success else "ran out of steps",
        seconds=0.1,
        usage=Usage(calls=steps, cost_usd=0.5),
    )


def _report(*outcomes: bool) -> Report:
    tiers = ["core", "hard", "hard"]
    results = [
        _result(f"t{i}", tiers[i], ok, steps=2 + i) for i, ok in enumerate(outcomes, start=0)
    ]
    passed = sum(outcomes)
    return Report(
        model="claude:claude-opus-5-5",
        backend="playwright",
        tasks=len(results),
        passed=passed,
        success_rate=passed / len(results),
        mean_steps_passed=None,
        mean_steps_all=0.0,
        usage=total([r.usage for r in results]),
        results=results,
    )


def test_combine_reports_each_task_and_tier() -> None:
    spread = combine([_report(True, True, True), _report(True, False, True)])
    assert spread.runs == 2
    overall, core, hard = spread.scopes
    assert overall.passed_per_run == [3, 2]
    assert (overall.min_rate, overall.max_rate) == (pytest.approx(2 / 3), 1.0)
    assert overall.mean_rate == pytest.approx(5 / 6)
    assert core.passed_per_run == [1, 1]
    assert hard.passed_per_run == [2, 1]
    assert [t.passed for t in spread.tasks] == [2, 1, 2]
    assert spread.tasks[1].failures == ["ran out of steps"]
    assert spread.tasks[1].steps_range == (3, 3)
    assert spread.usage is not None
    assert spread.usage.cost_usd == pytest.approx(3.0)
    assert "about $1.50 per run" in spread.summary()
    assert "| t1 | hard | 1 of 2 | 3.0 (3) | ran out of steps |" in spread.table()


def test_combine_refuses_mismatched_runs() -> None:
    with pytest.raises(ValueError, match="no reports"):
        combine([])
    other = _report(True, True, True).model_copy(update={"model": "heuristic"})
    with pytest.raises(ValueError, match="cannot combine"):
        combine([_report(True, True, True), other])
    short = _report(True, True, True)
    short = short.model_copy(update={"results": short.results[:2]})
    with pytest.raises(ValueError, match="same tasks"):
        combine([_report(True, True, True), short])


def test_cli_eval_runs_and_spread(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "spread.json"
    args = ["eval", "--backend", "text", "--only", "shop-price,library-hours"]
    assert main([*args, "--runs", "2", "--report", str(out), "--traces", str(tmp_path)]) == 0
    printed = capsys.readouterr().out
    assert "run 2 of 2" in printed
    assert "passed 1, 1 of 2 per run; mean 50%, min 50%, max 50%" in printed
    data = json.loads(out.read_text())
    assert data["runs"] == 2
    assert len(data["reports"]) == 2
    assert "| library-hours | core | 0 of 2 |" in out.with_suffix(".md").read_text()
    assert (tmp_path / "run-2" / "shop-price.jsonl").exists()
    assert main([*args, "--runs", "2", "--min-success-rate", "0.6"]) == 1
    assert main([*args, "--runs", "0"]) == 2

    one, two = tmp_path / "one.json", tmp_path / "two.json"
    assert main([*args, "--report", str(one)]) == 0
    assert main([*args, "--report", str(two)]) == 0
    capsys.readouterr()
    combined = tmp_path / "combined.json"
    assert main(["spread", str(one), str(two), "--out", str(combined)]) == 0
    assert "heuristic on text, 2 runs:" in capsys.readouterr().out
    assert json.loads(combined.read_text())["runs"] == 2
    assert main(["spread", str(tmp_path / "missing.json")]) == 2
