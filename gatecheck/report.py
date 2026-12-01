"""Aggregate results into per-(suite, model) summaries and write reports."""

import csv
import html
import json
import math
import random
import statistics
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from .types import GradeResult, TaskResult

SUMMARY_COLS = ["suite", "model", "tasks", "passed", "pass_rate",
                "pass_rate_lo", "pass_rate_hi", "mean_judge",
                "prompt_tokens", "completion_tokens", "cost_usd", "judge_cost_usd",
                "p50_latency_s", "p95_latency_s"]

# Filled in for a (suite, model) whose tasks use the probability grader; None otherwise.
# Means over the scored forecasts, each with a 95% bootstrap interval. `ref_*` scores the
# reference forecasts on the same tasks, and `brier_vs_ref` is the paired difference
# (negative: the model under test beat the reference).
FORECAST_COLS = ["forecasts", "brier", "brier_lo", "brier_hi",
                 "log_score", "log_lo", "log_hi",
                 "ref_forecasts", "ref_brier", "ref_log",
                 "brier_vs_ref", "brier_vs_ref_lo", "brier_vs_ref_hi"]

BOOTSTRAP_RESAMPLES = 2000


def summarize(results: list[TaskResult]) -> list[dict[str, Any]]:
    """Aggregate results into one summary row per (suite, model).

    Args:
        results: Task results from a run.

    Returns:
        One row per (suite, model), sorted, with the `SUMMARY_COLS` and `FORECAST_COLS`
        keys: pass rate with its Wilson 95% interval, mean judge score, tokens, cost and
        latency percentiles. A value is None where nothing was measured.
    """
    groups: dict[tuple[str, str], list[TaskResult]] = {}
    for r in results:
        groups.setdefault((r.suite, r.model), []).append(r)

    rows = []
    for (suite, model), rs in sorted(groups.items()):
        verdicts = [x.verdict for x in rs if x.verdict is not None]
        passed = sum(1 for v in verdicts if v)
        pass_lo, pass_hi = _wilson(passed, len(verdicts))
        judge_scores = [g.score for x in rs for g in x.grades
                        if g.grader == "llm_judge" and g.score is not None]
        latencies = [x.latency_s for x in rs if x.latency_s]
        rows.append({
            "suite": suite,
            "model": model,
            "tasks": len(rs),
            "passed": passed,
            "pass_rate": round(passed / len(verdicts), 4) if verdicts else None,
            "pass_rate_lo": pass_lo,
            "pass_rate_hi": pass_hi,
            "mean_judge": round(statistics.mean(judge_scores), 2) if judge_scores else None,
            "prompt_tokens": sum(x.prompt_tokens for x in rs),
            "completion_tokens": sum(x.completion_tokens for x in rs),
            "cost_usd": round(sum(x.cost_usd for x in rs), 6),
            "judge_cost_usd": round(sum(x.judge_cost_usd for x in rs), 6),
            "p50_latency_s": round(statistics.median(latencies), 3) if latencies else None,
            "p95_latency_s": round(_percentile(latencies, 95), 3) if latencies else None,
            **_forecast_scores(rs),
        })
    return rows


def _forecast_scores(results: list[TaskResult]) -> dict[str, Any]:
    """Compute mean Brier and log scores over a group's scored forecasts.

    Args:
        results: One (suite, model) group's results.

    Returns:
        The `FORECAST_COLS` values, each mean with a 95% bootstrap interval; all None
        when the group has no scored forecasts.
    """
    scored = [g.metrics for r in results if not r.error for g in r.grades
              if g.grader == "probability" and "brier" in g.metrics]
    row: dict[str, Any] = dict.fromkeys(FORECAST_COLS)
    if not scored:
        return row
    row["forecasts"] = len(scored)
    row["brier"], row["brier_lo"], row["brier_hi"] = _mean_ci([m["brier"] for m in scored])
    row["log_score"], row["log_lo"], row["log_hi"] = _mean_ci([m["log"] for m in scored])
    paired = [m for m in scored if "ref_brier" in m]
    if paired:
        row["ref_forecasts"] = len(paired)
        row["ref_brier"] = round(statistics.mean(m["ref_brier"] for m in paired), 4)
        row["ref_log"] = round(statistics.mean(m["ref_log"] for m in paired), 4)
        row["brier_vs_ref"], row["brier_vs_ref_lo"], row["brier_vs_ref_hi"] = _mean_ci(
            [m["brier"] - m["ref_brier"] for m in paired])
    return row


def _mean_ci(
    xs: list[float], resamples: int = BOOTSTRAP_RESAMPLES
) -> tuple[float, float, float]:
    """Compute a mean and its 95% percentile-bootstrap interval.

    The resampling is seeded, so the same scores always give the same interval.

    Args:
        xs: The values; at least one.
        resamples: Bootstrap resamples to draw.

    Returns:
        The mean, the interval's low end and its high end, rounded to 4 places.
    """
    mean = statistics.mean(xs)
    rng = random.Random(0)
    n = len(xs)
    means = sorted(sum(rng.choices(xs, k=n)) / n for _ in range(resamples))
    lo = means[int(0.025 * (resamples - 1))]
    hi = means[int(math.ceil(0.975 * (resamples - 1)))]
    return round(mean, 4), round(lo, 4), round(hi, 4)


def _percentile(xs: list[float], p: float) -> float:
    """Compute a percentile by linear interpolation between closest ranks.

    Args:
        xs: The values.
        p: The percentile, from 0 to 100.

    Returns:
        The percentile, or 0.0 for no values.
    """
    if not xs:
        return 0.0
    s = sorted(xs)
    k = (len(s) - 1) * p / 100.0
    lo = int(k)
    if lo + 1 < len(s):
        return s[lo] + (s[lo + 1] - s[lo]) * (k - lo)
    return s[lo]


def _wilson(successes: int, n: int, z: float = 1.96) -> tuple[float | None, float | None]:
    """Compute the Wilson score interval for a binomial proportion (95% by default).

    More honest than the normal approximation at small n and extreme rates --
    e.g. 1/1 gives roughly (0.21, 1.0), a useful "don't trust this yet" signal.

    Args:
        successes: How many passed.
        n: How many were decided.
        z: The normal quantile for the confidence level.

    Returns:
        The interval's low and high ends rounded to 4 places, or (None, None) when there
        are no trials.
    """
    if n == 0:
        return None, None
    p = successes / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = (z / denom) * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)


def _md_table(rows: list[dict[str, Any]]) -> str:
    """Render summary rows as a Markdown table.

    Args:
        rows: Rows from `summarize`.

    Returns:
        The table, or a placeholder line when there are no rows.
    """
    if not rows:
        return "_no results_"
    header = "| " + " | ".join(SUMMARY_COLS) + " |"
    sep = "| " + " | ".join("---" for _ in SUMMARY_COLS) + " |"
    body = ["| " + " | ".join(str(r.get(c, "")) for c in SUMMARY_COLS) + " |" for r in rows]
    return "\n".join([header, sep, *body])


def _signed_ci(row: dict[str, Any], key: str) -> str:
    """Format a paired difference with its interval, like `+0.0312 [+0.0101, +0.0533]`.

    Args:
        row: A summary row.
        key: The difference's column; `<key>_lo` and `<key>_hi` hold its interval.

    Returns:
        The formatted difference, or "" when there isn't one.
    """
    if row[key] is None:
        return ""
    return f"{row[key]:+.4f} [{row[key + '_lo']:+.4f}, {row[key + '_hi']:+.4f}]"


def _forecast_md(rows: list[dict[str, Any]]) -> str:
    """Render Brier and log scores for the groups that forecast, next to their reference.

    Args:
        rows: Rows from `summarize`.

    Returns:
        A Markdown table with a note on reading it, or "" when no group forecasts.
    """
    rows = [r for r in rows if r.get("forecasts")]
    if not rows:
        return ""
    header = ("| suite | model | forecasts | Brier [95% CI] | log score [95% CI] "
              "| reference Brier | reference log | Brier vs reference [95% CI] |")
    sep = "| --- | --- | --- | --- | --- | --- | --- | --- |"
    body = [
        f"| {r['suite']} | {r['model']} | {r['forecasts']} "
        f"| {r['brier']} [{r['brier_lo']}, {r['brier_hi']}] "
        f"| {r['log_score']} [{r['log_lo']}, {r['log_hi']}] "
        f"| {_fmt(r['ref_brier'])} | {_fmt(r['ref_log'])} | {_signed_ci(r, 'brier_vs_ref')} |"
        for r in rows
    ]
    note = ("Brier: lower is better, 0.25 is always saying 50%. Log score: higher is better, "
            "-0.693 is always saying 50%. A negative difference means the forecasts beat "
            "the reference.")
    return "\n".join([header, sep, *body, "", note])


def _preview(text: object, limit: int = 200) -> str:
    """Make a single-line, length-bounded preview of (possibly multi-line) text.

    Args:
        text: The text; anything else is converted with `str()`.
        limit: The most characters to keep before adding "...".

    Returns:
        The preview, with runs of whitespace collapsed to single spaces.
    """
    s = " ".join(str(text).split())
    return s if len(s) <= limit else s[:limit] + "..."


def _failures_md(results: list[TaskResult], max_items: int = 50) -> str:
    """Render per-task detail for everything that didn't pass -- the actionable part.

    Args:
        results: Task results from a run.
        max_items: The most failures to show; the rest are counted.

    Returns:
        Markdown blocks, one per failing task.
    """
    failed = [r for r in results if r.verdict is False]
    if not failed:
        return "All graded tasks passed."
    blocks = []
    for r in failed[:max_items]:
        lines = [f"### {r.suite} :: {r.task_id} :: {r.model}"]
        if r.samples > 1 and r.pass_fraction is not None:
            lines.append(f"- samples: {r.samples}, pass fraction: {r.pass_fraction}")
        if r.prompt:
            lines.append(f"- prompt: {_preview(r.prompt)}")
        if r.error:
            lines.append(f"- error: {_preview(r.error)}")
        else:
            lines.append(f"- output: {_preview(r.output)}")
            lines += [f"- failed `{g.grader}`: {g.detail}"
                      for g in r.grades if g.passed is False]
        blocks.append("\n".join(lines))
    hidden = len(failed) - max_items
    if hidden > 0:
        blocks.append(f"_... and {hidden} more failing tasks (see transcripts)._")
    return "\n\n".join(blocks)


def _flaky_md(results: list[TaskResult]) -> str:
    """List tasks whose pass/fail flipped across repeated samples (with --repeat > 1).

    Args:
        results: Task results from a run.

    Returns:
        A Markdown list, or "" when nothing was flaky.
    """
    flaky = [r for r in results
             if r.samples > 1 and r.pass_fraction is not None
             and 0.0 < r.pass_fraction < 1.0]
    return "\n".join(
        f"- {r.suite} :: {r.task_id} :: {r.model} — "
        f"pass fraction {r.pass_fraction} across {r.samples} runs"
        for r in flaky
    )


def _tag_rows(results: list[TaskResult]) -> list[dict[str, Any]]:
    """Group pass rates by (tag, model) -- a cross-suite capability view.

    A task with several tags contributes to each.

    Args:
        results: Task results from a run.

    Returns:
        One row per (tag, model) with its pass rate and Wilson interval; empty until
        tasks are tagged.
    """
    groups: dict[tuple[str, str], list[TaskResult]] = {}
    for r in results:
        for tag in r.tags:
            groups.setdefault((tag, r.model), []).append(r)
    rows = []
    for (tag, model), rs in sorted(groups.items()):
        verdicts = [x.verdict for x in rs if x.verdict is not None]
        passed = sum(1 for v in verdicts if v)
        lo, hi = _wilson(passed, len(verdicts))
        rows.append({
            "tag": tag, "model": model, "tasks": len(rs), "passed": passed,
            "pass_rate": round(passed / len(verdicts), 4) if verdicts else None,
            "pass_rate_lo": lo, "pass_rate_hi": hi,
        })
    return rows


def _tags_md(results: list[TaskResult]) -> str:
    """Render the per-tag pass rates as a Markdown table.

    Args:
        results: Task results from a run.

    Returns:
        The table, or "" when no task is tagged.
    """
    rows = _tag_rows(results)
    if not rows:
        return ""
    header = "| tag | model | tasks | pass | 95% CI |"
    sep = "| --- | --- | --- | --- | --- |"
    body = [f"| {r['tag']} | {r['model']} | {r['tasks']} | {r['pass_rate']} "
            f"| [{r['pass_rate_lo']}, {r['pass_rate_hi']}] |" for r in rows]
    return "\n".join([header, sep, *body])


# ---- HTML dashboard ---------------------------------------------------------
# A self-contained page (inline CSS/JS, no dependencies) for browsing a run.
# Everything model-derived is escaped -- outputs routinely contain markup.

_CSS = """
:root { --pass:#1a7f37; --fail:#cf222e; --na:#6e7781; --line:#d0d7de; --muted:#57606a; }
* { box-sizing: border-box; }
body { font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
       margin: 2rem auto; max-width: 1100px; padding: 0 1rem; color: #1f2328; }
h1 { font-size: 1.4rem; }
h2 { font-size: 1.1rem; margin-top: 2rem; border-bottom: 1px solid var(--line); padding-bottom: .3rem; }
.stamp { color: var(--muted); font-weight: normal; }
table { border-collapse: collapse; width: 100%; font-size: .9rem; }
th, td { text-align: left; padding: .4rem .5rem; border-bottom: 1px solid var(--line); vertical-align: top; }
th { color: var(--muted); font-weight: 600; }
.num { font-variant-numeric: tabular-nums; }
.ci { color: var(--muted); font-size: .8rem; }
.badge { display: inline-block; padding: .1rem .4rem; border-radius: .4rem;
         font-size: .75rem; font-weight: 700; color: #fff; }
.badge.pass { background: var(--pass); }
.badge.fail { background: var(--fail); }
.badge.na { background: var(--na); }
td.out { max-width: 440px; white-space: pre-wrap; word-break: break-word; }
.meta { color: var(--muted); font-size: .75rem; margin-top: .25rem; }
ul.grades { margin: 0; padding-left: 1rem; }
ul.grades li.pass { color: var(--pass); }
ul.grades li.fail { color: var(--fail); }
ul.grades li.na { color: var(--na); }
#filter { margin: .5rem 0; padding: .4rem .6rem; width: 320px;
          border: 1px solid var(--line); border-radius: .4rem; }
"""

_JS = """
function _filter() {
  var q = document.getElementById('filter').value.toLowerCase();
  document.querySelectorAll('#tasks tbody tr').forEach(function (r) {
    r.style.display = r.textContent.toLowerCase().indexOf(q) > -1 ? '' : 'none';
  });
}
"""

_VERDICT: dict[bool | None, tuple[str, str]] = {True: ("PASS", "pass"), False: ("FAIL", "fail"), None: ("—", "na")}


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _fmt(value: Any) -> Any:
    return "" if value is None else value


def _pass_cell(row: dict[str, Any]) -> str:
    pr = row["pass_rate"]
    if pr is None:
        return "—"
    return f"{pr} <span class='ci'>[{row['pass_rate_lo']}–{row['pass_rate_hi']}]</span>"


def _grades_html(grades: list[GradeResult]) -> str:
    if not grades:
        return "<span class='na'>—</span>"
    cls: dict[bool | None, str] = {True: "pass", False: "fail", None: "na"}
    items = []
    for g in grades:
        score = f" ({g.score})" if g.score is not None else ""
        items.append(f"<li class='{cls[g.passed]}'>{_esc(g.grader)}{score}: "
                     f"{_esc(_preview(g.detail, 120))}</li>")
    return "<ul class='grades'>" + "".join(items) + "</ul>"


def _task_row_html(r: TaskResult) -> str:
    label, cls = _VERDICT[r.verdict]
    body = _esc(r.error) if r.error else _esc(_preview(r.output, 300))
    meta = ""
    if r.cached:
        meta += "<div class='meta'>served from cache</div>"
    if r.samples > 1 and r.pass_fraction is not None:
        meta += f"<div class='meta'>{r.samples} runs · pass {r.pass_fraction}</div>"
    return (
        f"<tr class='task {cls}'>"
        f"<td><span class='badge {cls}'>{label}</span></td>"
        f"<td>{_esc(r.suite)}</td><td>{_esc(r.task_id)}</td><td>{_esc(r.model)}</td>"
        f"<td class='out'>{body}{meta}</td>"
        f"<td>{_grades_html(r.grades)}</td>"
        "</tr>"
    )


def _html_report(rows: list[dict[str, Any]], results: list[TaskResult], stamp: str) -> str:
    """Render the self-contained HTML dashboard for a run.

    Args:
        rows: Rows from `summarize`.
        results: Task results from the run.
        stamp: The run's timestamp, for the title.

    Returns:
        The page, with inline CSS and JS and every model-derived value escaped.
    """
    summary = "".join(
        "<tr>"
        f"<td>{_esc(r['suite'])}</td><td>{_esc(r['model'])}</td>"
        f"<td class='num'>{r['tasks']}</td><td class='num'>{_pass_cell(r)}</td>"
        f"<td class='num'>{_fmt(r['mean_judge'])}</td>"
        f"<td class='num'>${_fmt(r['cost_usd'])}</td>"
        f"<td class='num'>${_fmt(r['judge_cost_usd'])}</td>"
        f"<td class='num'>{_fmt(r['p50_latency_s'])}</td>"
        f"<td class='num'>{_fmt(r['p95_latency_s'])}</td>"
        "</tr>"
        for r in rows
    ) or "<tr><td colspan='9'>no results</td></tr>"
    tag_data = _tag_rows(results)
    tag_section = ""
    if tag_data:
        trows = "".join(
            "<tr>"
            f"<td>{_esc(r['tag'])}</td><td>{_esc(r['model'])}</td>"
            f"<td class='num'>{r['tasks']}</td><td class='num'>{_pass_cell(r)}</td>"
            "</tr>" for r in tag_data)
        tag_section = (
            "<h2>Tags</h2><table class='summary'><thead><tr>"
            "<th>tag</th><th>model</th><th>tasks</th><th>pass</th>"
            f"</tr></thead><tbody>{trows}</tbody></table>")
    forecast_rows = [r for r in rows if r.get("forecasts")]
    forecast_section = ""
    if forecast_rows:
        frows = "".join(
            "<tr>"
            f"<td>{_esc(r['suite'])}</td><td>{_esc(r['model'])}</td>"
            f"<td class='num'>{r['forecasts']}</td>"
            f"<td class='num'>{r['brier']} <span class='ci'>[{r['brier_lo']}–{r['brier_hi']}]</span></td>"
            f"<td class='num'>{r['log_score']} <span class='ci'>[{r['log_lo']}–{r['log_hi']}]</span></td>"
            f"<td class='num'>{_fmt(r['ref_brier'])}</td>"
            f"<td class='num'>{_esc(_signed_ci(r, 'brier_vs_ref'))}</td>"
            "</tr>" for r in forecast_rows)
        forecast_section = (
            "<h2>Forecast scores</h2><table class='summary'><thead><tr>"
            "<th>suite</th><th>model</th><th>forecasts</th><th>Brier</th><th>log score</th>"
            "<th>reference Brier</th><th>vs reference</th>"
            f"</tr></thead><tbody>{frows}</tbody></table>"
            "<p class='meta'>Brier: lower is better, 0.25 is always saying 50%. Log score: "
            "higher is better. A negative difference means the forecasts beat the "
            "reference.</p>")
    tasks = "".join(_task_row_html(r) for r in results)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>gatecheck run {_esc(stamp)}</title>
<style>{_CSS}</style>
</head><body>
<h1>Eval run <span class="stamp">{_esc(stamp)}</span></h1>
<h2>Summary</h2>
<table class="summary"><thead><tr>
<th>suite</th><th>model</th><th>tasks</th><th>pass</th><th>judge</th>
<th>cost</th><th>judge cost</th><th>p50 s</th><th>p95 s</th>
</tr></thead><tbody>{summary}</tbody></table>
{forecast_section}
{tag_section}
<h2>Tasks</h2>
<input id="filter" placeholder="filter tasks (suite, id, model, text)…" oninput="_filter()">
<table class="tasks" id="tasks"><thead><tr>
<th>result</th><th>suite</th><th>task</th><th>model</th><th>output / error</th><th>graders</th>
</tr></thead><tbody>{tasks}</tbody></table>
<script>{_JS}</script>
</body></html>
"""


def write_reports(results: list[TaskResult], out_dir: str | Path) -> dict[str, Any]:
    """Write every report for a run into a folder, all named with the run's timestamp.

    Writes the full results as JSON, the summary as CSV and Markdown (with failures,
    forecast scores, tags and flaky tasks), per-task transcripts as JSONL, and an HTML
    dashboard.

    Args:
        results: Task results from the run.
        out_dir: The folder to write into; created if missing.

    Returns:
        The path of each file under `json`, `csv`, `md`, `transcripts` and `html`, plus
        the summary rows under `rows`.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    rows = summarize(results)

    json_path = out / f"run-{stamp}.json"
    json_path.write_text(json.dumps(
        {"summary": rows, "results": [asdict(r) for r in results]}, indent=2))

    csv_path = out / f"summary-{stamp}.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=SUMMARY_COLS + FORECAST_COLS)
        writer.writeheader()
        writer.writerows(rows)

    md_path = out / f"summary-{stamp}.md"
    sections = [f"# Eval run -- {stamp}", _md_table(rows)]
    forecasts = _forecast_md(rows)
    if forecasts:
        sections += ["## Forecast scores", forecasts]
    tags = _tags_md(results)
    if tags:
        sections += ["## Tags", tags]
    sections += ["## Failures", _failures_md(results)]
    flaky = _flaky_md(results)
    if flaky:
        sections += ["## Flaky tasks", flaky]
    md_path.write_text("\n\n".join(sections) + "\n", encoding="utf-8")

    # Per-task transcripts (input, output, grades) as JSONL -- the artifact you
    # grep when a task fails and you need to see exactly what was sent and got back.
    jsonl_path = out / f"transcripts-{stamp}.jsonl"
    with open(jsonl_path, "w", newline="") as f:
        for r in results:
            record = asdict(r)
            record["verdict"] = r.verdict
            f.write(json.dumps(record) + "\n")

    html_path = out / f"dashboard-{stamp}.html"
    html_path.write_text(_html_report(rows, results, stamp), encoding="utf-8")

    return {"json": str(json_path), "csv": str(csv_path), "md": str(md_path),
            "transcripts": str(jsonl_path), "html": str(html_path), "rows": rows}
