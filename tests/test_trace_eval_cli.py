from __future__ import annotations

import json
from pathlib import Path

import pytest

from errand.actions import Click, Done, Navigate
from errand.agent import run_agent
from errand.browser.text import TextBackend, TextBrowser
from errand.checks import AnswerCheck
from errand.cli import main
from errand.evaluation import EvalTask, load_tasks, run_eval
from errand.models import HeuristicModel
from errand.models.scripted import ScriptedModel
from errand.replay import replay
from errand.trace import TraceWriter, load_trace


async def _record(browser: TextBrowser, sites: str, path: Path) -> None:
    writer = TraceWriter(path)
    try:
        await run_agent(
            "Find the webhook retry count",
            f"{sites}/docs",
            browser=browser,
            model=ScriptedModel(
                [
                    None,
                    Navigate(url=f"{sites}/docs/webhooks"),
                    Done(answer="8", evidence=["retried 8 times"]),
                ]
            ),
            trace=writer,
            backend_name="text",
        )
    finally:
        writer.close()


async def test_trace_round_trip(text_browser: TextBrowser, sites: str, tmp_path: Path) -> None:
    path = tmp_path / "run.jsonl"
    await _record(text_browser, sites, path)
    trace = load_trace(path)
    assert trace.header.goal == "Find the webhook retry count"
    assert [s.outcome for s in trace.steps] == ["error", "ok", "ok"]
    assert trace.steps[0].action is None
    assert "Interactive elements:" in trace.steps[1].observation
    assert trace.result is not None
    assert (trace.result.status, trace.result.answer) == ("done", "8")


async def test_replay_matches_and_moves_to_a_new_port(
    text_browser: TextBrowser, sites: str, tmp_path: Path
) -> None:
    path = tmp_path / "run.jsonl"
    await _record(text_browser, sites, path)
    same = await replay(path, backend=TextBackend())
    assert same.matches, same.mismatches
    # Pretend the trace was recorded on another port: the replay rebases every URL.
    moved = tmp_path / "moved.jsonl"
    moved.write_text(path.read_text().replace(sites, "http://127.0.0.1:9"))
    rebased = await replay(moved, backend=TextBackend(), base_url=sites)
    assert rebased.matches, rebased.mismatches


async def test_replay_reports_divergence(
    text_browser: TextBrowser, sites: str, tmp_path: Path
) -> None:
    path = tmp_path / "run.jsonl"
    await _record(text_browser, sites, path)
    lines = path.read_text().splitlines()
    step = json.loads(lines[2])
    step["fingerprint"] = "0" * 16
    lines[2] = json.dumps(step)
    path.write_text("\n".join(lines) + "\n")
    outcome = await replay(path, backend=TextBackend())
    assert outcome.mismatches == ["step 2: page state differs from the recording"]


def test_load_trace_rejects_bad_files(tmp_path: Path) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"type": "mystery"}\n')
    with pytest.raises(ValueError, match="unknown record type"):
        load_trace(bad)
    bad.write_text("\n")
    with pytest.raises(ValueError, match="no run header"):
        load_trace(bad)


def test_bundled_tasks_load() -> None:
    tasks = load_tasks()
    tiers = [t.tier for t in tasks]
    assert tiers.count("core") == 13
    assert tiers.count("hard") >= 10
    assert tiers.count("long") >= 7
    assert all(t.start.startswith("/") for t in tasks)


async def test_eval_scores_hidden_checks(sites: str, tmp_path: Path) -> None:
    tasks = [
        EvalTask(
            id="right",
            goal="What is the price of the Ridge Rain Shell?",
            start="/shop",
            checks=[AnswerCheck(contains=["139"])],
        ),
        EvalTask(
            id="wrong",
            goal="What is the price of the Ridge Rain Shell?",
            start="/shop",
            checks=[AnswerCheck(contains=["999"])],
        ),
    ]
    report = await run_eval(
        tasks,
        make_model=HeuristicModel,
        backend=TextBackend(),
        base_url=sites,
        trace_dir=tmp_path,
    )
    assert [r.success for r in report.results] == [True, False]
    assert report.results[1].status == "wrong"
    assert report.success_rate == 0.5
    assert report.mean_steps_passed == 1
    assert "| wrong | core | fail | 1 |" in report.table()
    assert (tmp_path / "right.jsonl").exists()


def test_cli_run_eval_and_replay(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    trace = tmp_path / "t.jsonl"
    code = main(
        [
            "run",
            "What is the price of the Ridge Rain Shell?",
            "--start",
            "/shop",
            "--backend",
            "text",
            "--trace",
            str(trace),
        ]
    )
    assert code == 0
    assert "done in 1 steps" in capsys.readouterr().out

    # The bundled sites run on a new port each time, so replay rebases the trace.
    assert main(["replay", str(trace), "--backend", "text"]) == 0
    assert "replay matches" in capsys.readouterr().out

    report = tmp_path / "report.json"
    code = main(
        [
            "eval",
            "--backend",
            "text",
            "--only",
            "shop-price,library-hours",
            "--report",
            str(report),
            "--min-success-rate",
            "0.9",
        ]
    )
    assert code == 1  # library-hours fails for the baseline, so 50% is under the gate
    data = json.loads(report.read_text())
    assert data["passed"] == 1
    assert report.with_suffix(".md").read_text().startswith("heuristic on text: 1/2")

    # A gate on one tier ignores the other: the core task passes, the hard one does not.
    only = "shop-price,shop-lighter"
    args = ["eval", "--backend", "text", "--only", only, "--min-success-rate", "1"]
    assert main([*args, "--gate-tier", "core"]) == 0
    out = capsys.readouterr().out
    assert "core: 1/1 passed" in out
    assert "hard: 0/1 passed" in out
    assert main([*args, "--gate-tier", "hard"]) == 1
    assert main(["eval", "--backend", "text", "--only", "shop-price", "--tier", "hard"]) == 2


def test_cli_reports_stops_and_bad_models(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        [
            "run",
            "Go nowhere",
            "--start",
            "/lab/loop",
            "--backend",
            "text",
            "--model",
            "heuristic",
            "--max-steps",
            "2",
        ]
    )
    assert code == 1
    assert "stopped (step_limit)" in capsys.readouterr().err
    assert main(["run", "x", "--start", "/", "--backend", "text", "--model", "nope"]) == 2


async def test_click_on_ref_from_old_page_is_reported(
    text_browser: TextBrowser, sites: str
) -> None:
    result = await run_agent(
        "x",
        f"{sites}/lab/loop",
        browser=text_browser,
        model=ScriptedModel([Click(ref="e7"), Click(ref="e8"), Click(ref="e9")]),
    )
    assert result.status == "too_many_failures"
    assert "no element e7" in result.history[0].detail


def test_cli_run_exits_nonzero_when_the_agent_declines(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import errand.cli as cli
    from errand.agent import RunResult

    async def declining(*_args: object, **_kwargs: object) -> RunResult:
        return RunResult(
            status="done", answer="It needs a payment.", steps=1, final_url="", declined=True
        )

    monkeypatch.setattr(cli, "run_agent", declining)
    code = main(["run", "Buy the Ridge Rain Shell", "--start", "/shop", "--backend", "text"])
    assert code == 2
    assert "declined after 1 steps" in capsys.readouterr().err
