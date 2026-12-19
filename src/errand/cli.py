"""Command line: `errand run | eval | spread | replay | serve-sites`."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from statistics import mean

from errand.agent import AgentConfig, run_agent
from errand.browser import BackendName, open_backend
from errand.evaluation import (
    DEFAULT_TASKS,
    Report,
    TaskResult,
    load_tasks,
    run_eval,
    write_report,
)
from errand.models import make_model
from errand.observation import origin_of
from errand.replay import replay
from errand.sites import serve_forever, serve_sites
from errand.spread import combine, load_reports, write_spread
from errand.trace import TraceWriter


@contextmanager
def _start_url(start: str) -> Iterator[str]:
    """A path such as /shop means the bundled sites, served for the length of the command."""
    if start.startswith("/"):
        with serve_sites() as base:
            yield base + start
    else:
        yield start


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--model", default="heuristic", help="heuristic, claude or claude:<model id>")
    p.add_argument("--effort", default="low", help="effort for Claude models (default: low)")
    p.add_argument("--backend", choices=["text", "playwright"], default="playwright")
    p.add_argument("--headed", action="store_true", help="show the Chromium window")


async def _run(args: argparse.Namespace) -> int:
    model = make_model(args.model, effort=args.effort)
    backend_name: BackendName = args.backend
    with _start_url(args.start) as start_url:
        allowed = frozenset({origin_of(start_url), *args.allow_origin})
        trace = TraceWriter(Path(args.trace)) if args.trace else None
        try:
            async with (
                open_backend(backend_name, headless=not args.headed) as backend,
                backend.session(allowed) as browser,
            ):
                result = await run_agent(
                    args.goal,
                    start_url,
                    browser=browser,
                    model=model,
                    config=AgentConfig(max_steps=args.max_steps),
                    allowed_origins=allowed,
                    trace=trace,
                    backend_name=backend.name,
                )
        finally:
            if trace:
                trace.close()
    for record in result.history:
        print(record.summary())
    if result.succeeded and result.declined:
        # A deliberate refusal is not the goal reached; scripts must not read it as success.
        print(f"\ndeclined after {result.steps} steps: {result.answer}", file=sys.stderr)
        return 2
    if result.succeeded:
        print(f"\ndone in {result.steps} steps" + (f": {result.answer}" if result.answer else ""))
        return 0
    print(f"\nstopped ({result.status}): {result.reason}", file=sys.stderr)
    return 1


async def _eval(args: argparse.Namespace) -> int:
    tasks = load_tasks(Path(args.tasks))
    if args.only:
        wanted = set(args.only.split(","))
        tasks = [t for t in tasks if t.id in wanted]
    if args.tier:
        tasks = [t for t in tasks if t.tier == args.tier]
    if not tasks:
        raise ValueError("no tasks match --only and --tier")
    if args.runs < 1:
        raise ValueError("--runs must be at least 1")
    backend_name: BackendName = args.backend

    def show(r: TaskResult) -> None:
        mark = "pass" if r.success else "FAIL"
        detail = "" if r.success else f"  ({r.reason or '; '.join(r.failed_checks)})"
        cost = f"  {r.usage.calls} calls ${r.usage.cost_usd:.3f}" if r.usage else ""
        print(f"{mark}  {r.tier:<4} {r.id:<24} {r.steps:>2} steps{cost}{detail}", flush=True)

    reports: list[Report] = []
    with serve_sites() as base:
        async with open_backend(backend_name, headless=not args.headed) as backend:
            for run in range(1, args.runs + 1):
                if args.runs > 1:
                    print(f"\nrun {run} of {args.runs}", flush=True)
                traces = Path(args.traces) if args.traces else None
                if traces and args.runs > 1:
                    traces = traces / f"run-{run}"
                report = await run_eval(
                    tasks,
                    make_model=lambda: make_model(args.model, effort=args.effort),
                    backend=backend,
                    base_url=base,
                    trace_dir=traces,
                    on_result=show,
                )
                print("\n" + report.summary(), flush=True)
                reports.append(report)

    spread = combine(reports) if args.runs > 1 else None
    if spread:
        print("\n" + spread.summary())
    if args.report:
        if spread:
            write_spread(spread, Path(args.report))
        else:
            write_report(reports[0], Path(args.report))
            Path(args.report).with_suffix(".md").write_text(
                f"{reports[0].summary()}\n\n{reports[0].table()}\n", encoding="utf-8"
            )
    if args.min_success_rate is not None:
        # With several runs the gate applies to the mean success rate across them.
        scope = args.gate_tier or "all"
        rates = [r.success_rate if scope == "all" else _tier_rate(r, scope) for r in reports]
        rate = mean(rates)
        label = f"{scope} tier " if args.gate_tier else ""
        if rate < args.min_success_rate:
            print(
                f"{label}success rate {rate:.0%} is below the gate {args.min_success_rate:.0%}",
                file=sys.stderr,
            )
            return 1
    return 0


def _tier_rate(report: Report, tier: str) -> float:
    gated = report.tier(tier)
    if gated is None:
        raise ValueError(f"no {tier} tasks ran, so the gate cannot be checked")
    return gated.success_rate


def _spread(args: argparse.Namespace) -> int:
    spread = combine(load_reports([Path(p) for p in args.reports]))
    print(spread.summary())
    print("\n" + spread.table())
    if args.out:
        write_spread(spread, Path(args.out))
    return 0


async def _replay(args: argparse.Namespace) -> int:
    backend_name: BackendName = args.backend
    with serve_sites() as base:
        async with open_backend(backend_name, headless=not args.headed) as backend:
            outcome = await replay(
                Path(args.trace), backend=backend, base_url=None if args.live else base
            )
    for record in outcome.result.history:
        print(record.summary())
    if outcome.matches:
        print(f"\nreplay matches the recording ({outcome.result.status})")
        return 0
    print("\nreplay diverged:\n" + "\n".join(f"- {m}" for m in outcome.mismatches), file=sys.stderr)
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="errand", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="pursue one goal")
    run.add_argument("goal")
    run.add_argument("--start", required=True, help="start URL, or a path on the bundled sites")
    run.add_argument("--max-steps", type=int, default=15)
    run.add_argument("--trace", help="write a JSON Lines trace here")
    run.add_argument(
        "--allow-origin", action="append", default=[], help="another origin the agent may visit"
    )
    _add_common(run)

    ev = sub.add_parser("eval", help="score a model on the bundled task set")
    ev.add_argument("--tasks", default=str(DEFAULT_TASKS))
    ev.add_argument("--only", help="comma-separated task ids")
    ev.add_argument("--report", help="write the report as JSON (and a .md table next to it)")
    ev.add_argument("--traces", help="write one trace per task into this directory")
    ev.add_argument("--tier", choices=["core", "hard", "long"], help="run only this tier")
    ev.add_argument(
        "--runs",
        type=int,
        default=1,
        help="run the task set this many times and report the spread (default: 1)",
    )
    ev.add_argument(
        "--min-success-rate",
        type=float,
        help="exit 1 below this rate (0 to 1); with --runs, the mean rate across runs",
    )
    ev.add_argument(
        "--gate-tier",
        choices=["core", "hard", "long"],
        help="apply --min-success-rate to one tier only",
    )
    _add_common(ev)

    rp = sub.add_parser("replay", help="re-run a trace and check every step matches")
    rp.add_argument("trace")
    rp.add_argument("--backend", choices=["text", "playwright"], default="playwright")
    rp.add_argument("--headed", action="store_true")
    rp.add_argument(
        "--live", action="store_true", help="replay against the trace's own URLs, not local sites"
    )

    sp = sub.add_parser("spread", help="combine saved eval reports into one result with its spread")
    sp.add_argument("reports", nargs="+", help="report JSON files from `errand eval --report`")
    sp.add_argument("--out", help="write the combined result as JSON (and a .md next to it)")

    serve = sub.add_parser("serve-sites", help="serve the practice sites on 127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "serve-sites":
        serve_forever(args.port)
        return 0
    if args.command == "spread":
        try:
            return _spread(args)
        except (OSError, ValueError) as exc:
            print(f"errand: {exc}", file=sys.stderr)
            return 2
    handler = {"run": _run, "eval": _eval, "replay": _replay}[args.command]
    try:
        return asyncio.run(handler(args))
    except (RuntimeError, ValueError) as exc:
        print(f"errand: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
