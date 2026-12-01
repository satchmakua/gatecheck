"""The `probability` grader: score a forecast of a yes/no question once its outcome is known.

The output is a probability that the answer is yes: a number from 0 to 1, a percentage
("58%"), JSON with a `probability` field, or text whose last "Probability: 58%" line holds
it. The grader's spec gives the outcome. It reports two proper scoring rules:

- **Brier score:** the squared miss, `(p - outcome)^2`. 0 is perfect, 0.25 is what a
  forecast of 50% always gets, and 1 is certain and wrong. Lower is better.
- **Log score:** the natural log of the probability given to what happened. 0 is
  perfect, about -0.693 is a forecast of 50%, and it falls without limit as a forecast
  grows certain and wrong, so it punishes overconfidence harder. Higher is better. The
  probability is clipped to [0.001, 0.999] first, as Metaculus does, so one certain miss
  can't make the mean infinite.

A `reference` forecast (another forecaster's, such as a prediction community's) is scored
the same way, so a report can put the two side by side.
"""

import json
import math
import re
from typing import Any

from ..types import GradeResult

CLIP = 0.001

_NUMBER = r"([0-9]*\.?[0-9]+)"
_BARE = re.compile(rf"\s*{_NUMBER}\s*(%?)\s*")
_LABELED = re.compile(rf"probability\W{{0,3}}\s*{_NUMBER}\s*(%?)", re.IGNORECASE)

_YES = {"yes", "true", "1", "y"}
_NO = {"no", "false", "0", "n"}


def _as_probability(number: str | float, percent: str | bool) -> float | None:
    """Turn a parsed number into a probability.

    Args:
        number: The number, as text or a number.
        percent: Truthy when the number was written as a percentage.

    Returns:
        The probability, or None when it falls outside 0 to 1.
    """
    value = float(number) / 100 if percent else float(number)
    return value if 0.0 <= value <= 1.0 else None


def _from_value(value: object, key: str) -> float | None:
    """Read a probability from a JSON value.

    Args:
        value: A number, a "58%" string, or an object holding one under `key`.
        key: The field to look in when `value` is an object.

    Returns:
        The probability, or None when there isn't a valid one. Booleans don't count.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _as_probability(value, False)
    if isinstance(value, str):
        match = _BARE.fullmatch(value)
        return _as_probability(*match.groups()) if match else None
    if isinstance(value, dict) and key in value:
        return _from_value(value[key], key)
    return None


def parse_probability(output: object, key: str = "probability") -> float | None:
    """Find the probability in a target's output.

    Tries, in order: the output as JSON, a bare number or percentage, then the last
    "Probability: ..." line in free text. A bare number must be from 0 to 1; a percentage
    must be from 0% to 100%.

    Args:
        output: The target's output, usually text.
        key: The JSON field that holds the probability.

    Returns:
        The probability, or None when there isn't a valid one.
    """
    text = output.strip() if isinstance(output, str) else str(output)
    try:
        return _from_value(json.loads(text), key)
    except (ValueError, TypeError):
        pass
    bare = _BARE.fullmatch(text)
    if bare:
        return _as_probability(*bare.groups())
    labeled = _LABELED.findall(text)
    if labeled:
        return _as_probability(*labeled[-1])
    return None


def parse_outcome(value: object) -> int:
    """Read a yes/no outcome.

    Args:
        value: yes/no, true/false, or 1/0, in any case.

    Returns:
        1 for yes and 0 for no.

    Raises:
        ValueError: If the value isn't one of those.
    """
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)) and value in (0, 1):
        return int(value)
    word = str(value).strip().lower()
    if word in _YES:
        return 1
    if word in _NO:
        return 0
    raise ValueError(f"a probability grader needs `outcome: yes` or `outcome: no`, not {value!r}")


def brier(p: float, outcome: int) -> float:
    """Compute the Brier score of a forecast.

    Args:
        p: The forecast probability of yes.
        outcome: 1 if the answer was yes, 0 if no.

    Returns:
        The squared miss, from 0 (perfect) to 1 (certain and wrong).
    """
    return (p - outcome) ** 2


def log_score(p: float, outcome: int) -> float:
    """Compute the log score of a forecast, clipping `p` to [0.001, 0.999] first.

    Args:
        p: The forecast probability of yes.
        outcome: 1 if the answer was yes, 0 if no.

    Returns:
        The natural log of the probability given to what happened: 0 is perfect, and
        lower is worse.
    """
    p = min(max(p, CLIP), 1 - CLIP)
    return math.log(p if outcome else 1 - p)


def grade_probability(output: str, spec: dict[str, Any], **kwargs: Any) -> GradeResult:
    """Score the output's probability against the spec's outcome.

    Args:
        output: The model's output.
        spec: The grader spec: `outcome` (yes or no), optional `key` (the JSON field to
            read, default "probability"), optional `reference` (another forecast to score
            alongside), and optional `max_brier`.
        **kwargs: Grading context, unused here.

    Returns:
        The verdict, with the Brier score as its score and every measured number in its
        metrics. The task passes when the output holds a valid probability, or, with
        `max_brier`, only when its Brier score is at or under that.

    Raises:
        ValueError: If the outcome isn't yes or no, or the reference isn't a probability.
    """
    outcome = parse_outcome(spec.get("outcome"))
    p = parse_probability(output, spec.get("key", "probability"))
    if p is None:
        return GradeResult("probability", passed=False,
                           detail="no probability in the output (a number from 0 to 1, "
                                  "a percentage, or JSON with a probability)")
    metrics = {"p": p, "outcome": outcome,
               "brier": brier(p, outcome), "log": log_score(p, outcome)}
    detail = (f"p={p:.3f}, outcome {'yes' if outcome else 'no'}: "
              f"Brier {metrics['brier']:.4f}, log {metrics['log']:.4f}")

    if spec.get("reference") is not None:
        ref = _from_value(spec["reference"], "probability")
        if ref is None:
            raise ValueError(f"reference {spec['reference']!r} isn't a probability")
        metrics.update(ref_p=ref, ref_brier=brier(ref, outcome), ref_log=log_score(ref, outcome))
        detail += f"; reference p={ref:.3f}: Brier {metrics['ref_brier']:.4f}"

    ceiling = spec.get("max_brier")
    passed = True if ceiling is None else metrics["brier"] <= float(ceiling)
    if ceiling is not None:
        detail += f" (max {float(ceiling):g})"
    return GradeResult("probability", passed=passed, score=round(metrics["brier"], 6),
                       detail=detail, metrics=metrics)
