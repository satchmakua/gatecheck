"""Regression gating: compare a run against a committed baseline and fail on drops."""

import json
from pathlib import Path
from typing import Any

from .report import summarize
from .types import TaskResult


def save_baseline(
    results: list[TaskResult], path: str | Path
) -> dict[str, dict[str, float | None]]:
    """Save a run's per-(suite, model) scores as the baseline to gate later runs against.

    Each (suite, model) keeps its pass rate and mean judge score; one that forecasts also
    keeps its mean Brier score.

    Args:
        results: The run's task results.
        path: The baseline JSON file to write. Parent folders are created.

    Returns:
        What was written: scores keyed by `suite::model`.
    """
    rows = summarize(results)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    snap = {}
    for r in rows:
        entry = {"pass_rate": r["pass_rate"], "mean_judge": r["mean_judge"]}
        if r.get("brier") is not None:
            entry["brier"] = r["brier"]
        snap[f"{r['suite']}::{r['model']}"] = entry
    path.write_text(json.dumps(snap, indent=2))
    return snap


def gate(
    results: list[TaskResult],
    baseline_path: str | Path,
    tolerance: float = 0.0,
    min_pass_rate: float | None = None,
    brier_tolerance: float = 0.0,
) -> tuple[bool, list[str]]:
    """Check a run against the baseline and decide whether it passes.

    A (suite, model) fails if its pass rate is below `min_pass_rate`, or more than
    `tolerance` below the baseline's. One that forecasts also fails if its mean Brier
    score is more than `brier_tolerance` above the baseline's (a higher Brier score is
    worse). A (suite, model) with no baseline entry is reported but never fails the gate.

    Args:
        results: The run's task results.
        baseline_path: The baseline JSON file. A missing file means no baseline.
        tolerance: How far the pass rate may fall below the baseline before failing.
        min_pass_rate: An absolute floor for every pass rate, or None for no floor.
        brier_tolerance: How far a mean Brier score may rise above the baseline before
            failing.

    Returns:
        Whether the gate passed, and one report line per check (`OK`, `FAIL`, `NEW` or
        `SKIP`).
    """
    rows = summarize(results)
    path = Path(baseline_path)
    baseline: dict[str, Any] = json.loads(path.read_text()) if path.exists() else {}

    ok = True
    lines = []
    for r in rows:
        key = f"{r['suite']}::{r['model']}"
        pr = r["pass_rate"]
        if pr is None:
            lines.append(f"SKIP {key}: no auto-graded tasks")
            continue
        base = baseline.get(key, {})
        base_pr = base.get("pass_rate")
        if min_pass_rate is not None and pr < min_pass_rate:
            ok = False
            lines.append(f"FAIL {key}: pass_rate {pr:.3f} < min {min_pass_rate}")
        elif base_pr is None:
            lines.append(f"NEW  {key}: pass_rate {pr:.3f} (no baseline)")
        elif pr < base_pr - tolerance:
            ok = False
            lines.append(f"FAIL {key}: pass_rate {pr:.3f} < baseline {base_pr:.3f} "
                         f"(tolerance {tolerance})")
        else:
            lines.append(f"OK   {key}: pass_rate {pr:.3f} (baseline {base_pr:.3f})")

        brier = r.get("brier")
        if brier is None:
            continue
        base_brier = base.get("brier")
        if base_brier is None:
            lines.append(f"NEW  {key}: Brier {brier:.4f} (no baseline)")
        elif brier > base_brier + brier_tolerance:
            ok = False
            lines.append(f"FAIL {key}: Brier {brier:.4f} > baseline {base_brier:.4f} "
                         f"(tolerance {brier_tolerance})")
        else:
            lines.append(f"OK   {key}: Brier {brier:.4f} (baseline {base_brier:.4f})")
    return ok, lines
