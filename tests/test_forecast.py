"""The probability grader, its report columns and gate, and the command grader."""

import math
import sys
import textwrap
from pathlib import Path

import pytest

from gatecheck.cli import main
from gatecheck.gate import gate, save_baseline
from gatecheck.graders import is_deterministic, run_grader
from gatecheck.graders.forecast import log_score, parse_outcome, parse_probability
from gatecheck.report import summarize, write_reports
from gatecheck.runner import run_suites
from gatecheck.suite import load_suites
from gatecheck.types import GradeResult, TaskResult

# Five forecasts worked by hand: (probability, outcome, Brier, log score).
HAND = [
    (0.7, 1, 0.09, math.log(0.7)),      # (0.7 - 1)^2 = 0.09; ln 0.7 = -0.3567
    (0.7, 0, 0.49, math.log(0.3)),      # (0.7 - 0)^2 = 0.49; ln 0.3 = -1.2040
    (0.2, 0, 0.04, math.log(0.8)),      # (0.2 - 0)^2 = 0.04; ln 0.8 = -0.2231
    (0.5, 1, 0.25, math.log(0.5)),      # a coin flip: 0.25 and -0.6931
    (0.95, 1, 0.0025, math.log(0.95)),  # (0.95 - 1)^2 = 0.0025; ln 0.95 = -0.0513
]


def _scored(p, outcome, reference=None, task_id="t", model="python:app:forecast"):
    spec = {"type": "probability", "outcome": outcome}
    if reference is not None:
        spec["reference"] = reference
    return TaskResult(suite="s", task_id=task_id, model=model, output=str(p),
                      grades=[run_grader(spec, str(p))])


# ---- the probability grader --------------------------------------------------------------

@pytest.mark.parametrize("p, outcome, want_brier, want_log", HAND)
def test_brier_and_log_match_a_hand_computation(p, outcome, want_brier, want_log):
    g = run_grader({"type": "probability", "outcome": "yes" if outcome else "no"}, str(p))
    assert g.passed is True
    assert g.metrics["brier"] == pytest.approx(want_brier)
    assert g.metrics["log"] == pytest.approx(want_log)
    assert g.score == pytest.approx(want_brier)


def test_the_mean_of_the_hand_cases():
    # (0.09 + 0.49 + 0.04 + 0.25 + 0.0025) / 5 = 0.1745
    (row,) = summarize([_scored(p, o) for p, o, _, _ in HAND])
    assert row["forecasts"] == 5
    assert row["brier"] == pytest.approx(0.1745)
    assert row["log_score"] == pytest.approx(sum(lg for *_, lg in HAND) / 5, abs=1e-4)


@pytest.mark.parametrize("text, want", [
    ("0.58", 0.58),
    ("  58% ", 0.58),
    ('{"probability": 0.58, "reasoning": "..."}', 0.58),
    ('{"probability": "58%"}', 0.58),
    ("Reasoning...\nProbability: 40%\nOn reflection, higher.\nProbability: 58%", 0.58),
    ("0", 0.0),
    ("1", 1.0),
])
def test_a_probability_is_read_from_common_shapes(text, want):
    assert parse_probability(text) == pytest.approx(want)


@pytest.mark.parametrize("text", ["maybe", "1.5", "140%", "", '{"p": 0.5}', "true"])
def test_no_valid_probability_fails_the_task(text):
    g = run_grader({"type": "probability", "outcome": "yes"}, text)
    assert g.passed is False
    assert "brier" not in g.metrics


def test_key_names_the_field_in_json_output():
    g = run_grader({"type": "probability", "outcome": "no", "key": "p"}, '{"p": 0.3}')
    assert g.metrics["p"] == pytest.approx(0.3)


@pytest.mark.parametrize("value, want", [
    ("yes", 1), ("No", 0), ("true", 1), (True, 1), (False, 0), (1, 1), (0, 0),
])
def test_outcome_words(value, want):
    assert parse_outcome(value) == want


@pytest.mark.parametrize("spec", [
    {"type": "probability", "outcome": "maybe"},
    {"type": "probability"},
    {"type": "probability", "outcome": "yes", "reference": "high"},
])
def test_a_bad_outcome_or_reference_is_an_error(spec):
    with pytest.raises(ValueError):
        run_grader(spec, "0.5")


def test_certain_and_wrong_is_clipped_not_infinite():
    assert log_score(0.0, 1) == pytest.approx(math.log(0.001))
    assert log_score(1.0, 0) == pytest.approx(math.log(0.001))


def test_the_reference_is_scored_the_same_way():
    g = run_grader({"type": "probability", "outcome": "no", "reference": 0.1}, "0.4")
    assert g.metrics["brier"] == pytest.approx(0.16)
    assert g.metrics["ref_brier"] == pytest.approx(0.01)
    assert g.metrics["ref_log"] == pytest.approx(math.log(0.9))


def test_max_brier_makes_the_score_decide_the_task():
    spec = {"type": "probability", "outcome": "yes", "max_brier": 0.1}
    assert run_grader(spec, "0.8").passed is True    # Brier 0.04
    assert run_grader(spec, "0.6").passed is False   # Brier 0.16


def test_probability_and_command_need_no_model():
    assert is_deterministic({"type": "probability"})
    assert is_deterministic({"type": "command"})


# ---- the report ----------------------------------------------------------------------

def test_summary_puts_the_reference_beside_the_forecasts():
    (row,) = summarize([_scored(0.8, "yes", reference=0.6, task_id="a"),
                        _scored(0.3, "no", reference=0.5, task_id="b")])
    # forecasts: (0.04 + 0.09) / 2 = 0.065; reference: (0.16 + 0.25) / 2 = 0.205
    assert row["brier"] == pytest.approx(0.065)
    assert row["ref_forecasts"] == 2
    assert row["ref_brier"] == pytest.approx(0.205)
    assert row["brier_vs_ref"] == pytest.approx(-0.14)
    assert row["brier_lo"] <= row["brier"] <= row["brier_hi"]
    assert row["brier_vs_ref_lo"] <= row["brier_vs_ref"] <= row["brier_vs_ref_hi"]


def test_failed_forecasts_count_against_the_pass_rate_but_get_no_score():
    unparsed = TaskResult(suite="s", task_id="b", model="python:app:forecast",
                          output="no idea",
                          grades=[run_grader({"type": "probability", "outcome": "yes"}, "no idea")])
    crashed = TaskResult(suite="s", task_id="c", model="python:app:forecast", error="boom")
    (row,) = summarize([_scored(0.8, "yes", task_id="a"), unparsed, crashed])
    assert row["forecasts"] == 1
    assert row["brier"] == pytest.approx(0.04)
    assert row["pass_rate"] == pytest.approx(1 / 3, abs=1e-4)


def test_groups_without_forecasts_leave_the_columns_empty():
    plain = TaskResult(suite="s", task_id="t", model="m",
                       grades=[GradeResult("contains", passed=True)])
    (row,) = summarize([plain])
    assert row["forecasts"] is None
    assert row["brier"] is None


def test_the_interval_is_the_same_every_time():
    results = [_scored(p, o, task_id=str(i)) for i, (p, o, _, _) in enumerate(HAND)]
    first, again = summarize(results)[0], summarize(results)[0]
    assert (first["brier_lo"], first["brier_hi"]) == (again["brier_lo"], again["brier_hi"])
    assert first["brier_lo"] < first["brier"] < first["brier_hi"]


# ---- the gate ------------------------------------------------------------------------

def test_gate_fails_when_brier_rises_beyond_the_tolerance(tmp_path):
    base = tmp_path / "b.json"
    save_baseline([_scored(0.8, "yes", task_id="a"), _scored(0.2, "no", task_id="b")], base)
    worse = [_scored(0.6, "yes", task_id="a"), _scored(0.4, "no", task_id="b")]  # 0.04 -> 0.16
    ok, lines = gate(worse, base)
    assert ok is False
    assert any(ln.startswith("FAIL") and "Brier" in ln for ln in lines)
    ok, _ = gate(worse, base, brier_tolerance=0.15)
    assert ok is True


def test_gate_passes_a_better_brier(tmp_path):
    base = tmp_path / "b.json"
    save_baseline([_scored(0.6, "yes")], base)
    ok, lines = gate([_scored(0.9, "yes")], base)
    assert ok is True
    assert any(ln.startswith("OK") and "Brier" in ln for ln in lines)


def test_baseline_keeps_brier_only_where_there_are_forecasts(tmp_path):
    plain = TaskResult(suite="other", task_id="t", model="m",
                       grades=[GradeResult("contains", passed=True)])
    snap = save_baseline([_scored(0.8, "yes"), plain], tmp_path / "b.json")
    assert snap["s::python:app:forecast"]["brier"] == pytest.approx(0.04)
    assert "brier" not in snap["other::m"]


def test_a_new_forecasting_suite_is_reported_not_failed(tmp_path):
    ok, lines = gate([_scored(0.9, "no")], tmp_path / "none.json")
    assert ok is True
    assert any(ln.startswith("NEW") and "Brier" in ln for ln in lines)


# ---- end to end ----------------------------------------------------------------------

SUITE = """
name: forecasts
models: [python:targets_for_tests:forecast]
tasks:
  - id: rain
    input: {{question: "Will it rain?", guess: {rain}}}
    graders: [{{type: probability, outcome: yes, reference: 0.6}}]
  - id: snow
    input: {{question: "Will it snow?", guess: {snow}}}
    graders: [{{type: probability, outcome: no, reference: 0.5}}]
"""


def _suite_file(tmp_path, rain, snow):
    path = tmp_path / "forecasts.yaml"
    path.write_text(textwrap.dedent(SUITE.format(rain=rain, snow=snow)), encoding="utf-8")
    return path


def test_a_forecasting_suite_end_to_end(tmp_path):
    results = run_suites(load_suites(_suite_file(tmp_path, 0.8, 0.3)),
                         {"default_provider": "ollama", "model_options": {}})
    paths = write_reports(results, tmp_path / "out")
    (row,) = paths["rows"]
    assert row["brier"] == pytest.approx(0.065)
    assert row["ref_brier"] == pytest.approx(0.205)
    assert "## Forecast scores" in Path(paths["md"]).read_text(encoding="utf-8")
    assert "brier_vs_ref" in Path(paths["csv"]).read_text(encoding="utf-8").splitlines()[0]
    assert "Forecast scores" in Path(paths["html"]).read_text(encoding="utf-8")


def test_gate_command_line_uses_the_brier_tolerance(tmp_path, capsys):
    common = ["--baseline-dir", str(tmp_path / "baselines"), "--config", str(tmp_path / "none.yaml")]
    good = str(_suite_file(tmp_path, 0.8, 0.3))
    assert main(["baseline", "--suites", good, *common]) == 0
    worse = str(_suite_file(tmp_path, 0.6, 0.45))  # Brier 0.065 -> 0.1813
    out = ["--out", str(tmp_path / "results")]
    assert main(["gate", "--suites", worse, *common, *out]) == 1
    assert main(["gate", "--suites", worse, *common, *out, "--brier-tolerance", "0.2"]) == 0
    assert "Brier" in capsys.readouterr().out


# ---- the command grader --------------------------------------------------------------

def _python(code, *args):
    return [sys.executable, "-c", code, *args]


def test_command_passes_on_exit_zero_and_reads_stdin():
    check = _python("import sys; sys.exit(0 if 'PASS' in sys.stdin.read() else 3)")
    assert run_grader({"type": "command", "command": check}, "tests: PASS").passed is True
    g = run_grader({"type": "command", "command": check}, "tests: FAIL")
    assert g.passed is False
    assert g.detail.startswith("exit 3")


def test_command_gets_a_file_for_the_placeholder():
    check = _python("import sys; t = open(sys.argv[1], encoding='utf-8').read(); "
                    "sys.exit(0 if t == 'naïve café' else 1)", "{file}")
    assert run_grader({"type": "command", "command": check}, "naïve café").passed is True


def test_command_detail_shows_what_it_printed():
    check = _python("import sys; print('expected 2 fields', file=sys.stderr); sys.exit(1)")
    g = run_grader({"type": "command", "command": check}, "x")
    assert "expected 2 fields" in g.detail


def test_command_times_out():
    g = run_grader({"type": "command", "command": _python("import time; time.sleep(5)"),
                    "timeout": 0.5}, "x")
    assert g.passed is False
    assert "timed out" in g.detail


def test_command_as_a_shell_line():
    assert run_grader({"type": "command", "command": "exit 0"}, "x").passed is True
    assert run_grader({"type": "command", "command": "exit 1"}, "x").passed is False


def test_command_grader_needs_a_command():
    with pytest.raises(ValueError):
        run_grader({"type": "command"}, "x")
