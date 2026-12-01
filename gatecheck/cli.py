#!/usr/bin/env python3
"""Command-line interface: run | baseline | gate."""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import yaml

from . import recording
from .gate import gate as run_gate
from .gate import save_baseline
from .report import write_reports
from .runner import run_suites
from .suite import load_suites
from .types import TaskResult


def _load_config(path: str) -> dict[str, Any]:
    """Read the YAML config file.

    Args:
        path: The config file.

    Returns:
        Its contents, or an empty config when the file doesn't exist.
    """
    p = Path(path)
    return cast(dict[str, Any], yaml.safe_load(p.read_text()) if p.exists() else {})


def _add_common(ap: argparse.ArgumentParser) -> None:
    """Add the options every subcommand shares.

    Args:
        ap: The subcommand's parser.
    """
    ap.add_argument("--suites", default="suites", help="suite file or directory")
    ap.add_argument("--config", default="gatecheck.config.yaml")
    ap.add_argument("--models", nargs="*", help="override models (provider:model ...)")
    ap.add_argument("--only", nargs="*", help="limit to named suites")
    ap.add_argument("--deterministic-only", action="store_true",
                    help="skip llm_judge graders (use in CI without judge access)")
    ap.add_argument("--max-cost", type=float, default=None,
                    help="stop the run once cumulative USD cost reaches this budget")
    ap.add_argument("--concurrency", type=int, default=1,
                    help="run up to N tasks in parallel (default 1 = sequential)")
    ap.add_argument("--repeat", type=int, default=1,
                    help="run each task N times; verdict is a majority vote (default 1)")
    ap.add_argument("--cache", action="store_true",
                    help="reuse identical (model, prompt) completions within the run")
    ap.add_argument("--cache-dir", metavar="DIR",
                    help="persist the completion cache to DIR so unchanged tasks "
                         "are skipped across runs")
    ap.add_argument("--judge-model", nargs="*",
                    help="override the judge model(s) for all llm_judge graders "
                         "(e.g. --judge-model anthropic:claude-haiku-5-5)")
    recorded = ap.add_mutually_exclusive_group()
    recorded.add_argument("--record", metavar="FILE",
                          help="record every model call the run makes to FILE, so it can "
                               "be replayed offline (needs gatecheck[record])")
    recorded.add_argument("--replay", metavar="FILE",
                          help="answer every model call from FILE instead of the network: "
                               "no key, no cost")


def _run_recorded(
    args: argparse.Namespace, run: Callable[[], list[TaskResult]]
) -> tuple[list[TaskResult], list[str]]:
    """Run under --record or --replay.

    Args:
        args: The parsed command line; `record` or `replay` names the bundle.
        run: Runs the suites and returns the results.

    Returns:
        The results, and the problems: reasons the command must fail even though it
        produced results (a replay that no longer matches its recording, or a recording
        that could not be written).

    Raises:
        Exception: Whatever the run raised, when the run itself failed (or Kinescope is
            missing) rather than only the writing of the recording.
    """
    results: list[TaskResult] | None = None
    problems: list[str] = []
    try:
        if args.record:
            if args.concurrency > 1:
                print("  --record runs tasks one at a time, so the recording replays in order")
            with recording.record(args.record):
                results = run()
            print(f"recorded the run's model calls -> {args.record}")
        else:
            with recording.replay(args.replay) as rec:
                results = run()
            divergences = rec.divergences
            if divergences:
                problems.append(
                    f"the recording no longer matches this run: {len(divergences)} "
                    "divergence(s)")
                problems += [f"   call {d['seq']}: {d['reason']}" for d in divergences[:10]]
                problems.append("Record it again with --record to gate the new behavior.")
            else:
                print(f"replayed with 0 divergences <- {args.replay}")
    except Exception as exc:
        if results is None or not args.record:
            raise  # the run itself failed (or Kinescope is missing), not the recording
        # Kinescope's own message goes on to suggest its command line. Keep what happened.
        reason = str(exc).split(". ")[0].rstrip(".")
        problems.append(f"the recording was not written: {reason}.")
        problems.append("Take the secret out of what the run sends, or unset that variable "
                        "for the run, and record again.")
    return results, problems


def _text_table(rows: list[dict[str, Any]]) -> str:
    """Render summary rows as fixed-width text for the terminal.

    Args:
        rows: Rows from `report.summarize`.

    Returns:
        One line per (suite, model), plus a forecast line where it forecasts.
    """
    if not rows:
        return "(no results)"
    lines = []
    for r in rows:
        lines.append(
            f"{r['suite']:<18} {r['model']:<26} "
            f"pass={r['pass_rate']} ci=[{r['pass_rate_lo']},{r['pass_rate_hi']}] "
            f"judge={r['mean_judge']} "
            f"cost=${r['cost_usd']} p50={r['p50_latency_s']}s p95={r['p95_latency_s']}s")
        if r.get("forecasts"):
            line = (f"{'':<18} forecasts={r['forecasts']} "
                    f"brier={r['brier']} ci=[{r['brier_lo']},{r['brier_hi']}] "
                    f"log={r['log_score']} ci=[{r['log_lo']},{r['log_hi']}]")
            if r.get("ref_brier") is not None:
                line += (f" | reference brier={r['ref_brier']} log={r['ref_log']}"
                         f" | vs reference {r['brier_vs_ref']:+.4f} "
                         f"ci=[{r['brier_vs_ref_lo']:+.4f},{r['brier_vs_ref_hi']:+.4f}]")
            lines.append(line)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Run the `gatecheck` command line.

    Args:
        argv: The arguments, without the program name; defaults to `sys.argv[1:]`.

    Returns:
        The exit code: 0 on success, 1 on a failed gate, a run with problems, or no suites
        found, and 2 when recording is unavailable or the recording is bad.
    """
    parser = argparse.ArgumentParser(prog="gatecheck", description="LLM eval harness")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="run suites and write a report")
    _add_common(p_run)
    p_run.add_argument("--out", default="results")

    p_base = sub.add_parser("baseline", help="run suites and save a baseline")
    _add_common(p_base)
    p_base.add_argument("--name", default="default")
    p_base.add_argument("--baseline-dir", default="baselines")

    p_gate = sub.add_parser("gate", help="run suites and fail on regression")
    _add_common(p_gate)
    p_gate.add_argument("--name", default="default")
    p_gate.add_argument("--baseline-dir", default="baselines")
    p_gate.add_argument("--tolerance", type=float, default=0.0)
    p_gate.add_argument("--min-pass-rate", type=float, default=None)
    p_gate.add_argument("--brier-tolerance", type=float, default=0.0,
                        help="allow a forecasting suite's mean Brier score to rise this "
                             "much above the baseline before failing")
    p_gate.add_argument("--out", default="results")

    args = parser.parse_args(argv)
    config = _load_config(args.config)
    suites = load_suites(args.suites, only=args.only)
    if not suites:
        print("no suites found")
        return 1

    def run() -> list[TaskResult]:
        return run_suites(
            suites, config,
            cli_models=args.models,
            deterministic_only=getattr(args, "deterministic_only", False),
            max_cost=args.max_cost,
            workers=args.concurrency,
            repeat=args.repeat,
            cache=args.cache,
            judge_model=args.judge_model,
            cache_dir=args.cache_dir,
        )

    problems: list[str] = []
    if args.record or args.replay:
        try:
            results, problems = _run_recorded(args, run)
        except (recording.RecordingUnavailable, recording.BadRecording) as exc:
            print(exc)
            return 2
    else:
        results = run()
    # A replay that diverged didn't measure this code against the recording it claims to.
    diverged = bool(problems) and bool(args.replay)

    def finish(code: int) -> int:
        if problems:
            print("\n" + "\n".join(problems))
            return 1
        return code

    if args.cmd == "run":
        paths = write_reports(results, args.out)
        print("\n" + _text_table(paths["rows"]))
        print("\nwrote:", {k: paths[k] for k in ("json", "csv", "md", "transcripts", "html")})
        return finish(0)

    if args.cmd == "baseline":
        if diverged:
            print("baseline not saved")
            return finish(1)
        path = Path(args.baseline_dir) / f"{args.name}.json"
        save_baseline(results, path)
        print(f"saved baseline -> {path}")
        return finish(0)

    if args.cmd == "gate":
        write_reports(results, args.out)
        path = Path(args.baseline_dir) / f"{args.name}.json"
        ok, lines = run_gate(results, path,
                             tolerance=args.tolerance,
                             min_pass_rate=args.min_pass_rate,
                             brier_tolerance=args.brier_tolerance)
        print("\n".join(lines))
        ok = ok and not diverged  # answers from a recording this code no longer matches
        print("\nGATE:", "PASS" if ok else "FAIL")
        return finish(0 if ok else 1)

    return 1


if __name__ == "__main__":
    sys.exit(main())
