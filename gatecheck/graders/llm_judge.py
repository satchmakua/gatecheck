"""LLM-as-judge grader: a second model scores the output against a rubric.

This captures subjective qualities (faithfulness, tone, in-character-ness)
that exact-match graders cannot. It is non-deterministic, so it is excluded
from CI gating by default (see --deterministic-only).
"""

import json
from collections.abc import Callable
from typing import Any, cast

from ..types import GradeResult

JudgeFn = Callable[[str], str]
"""A judge model: takes a prompt and returns the model's reply text."""


def grade_llm_judge(
    output: str,
    spec: dict[str, Any],
    judge_fn: JudgeFn | None = None,
    judge_fns: list[JudgeFn] | None = None,
    **kwargs: Any,
) -> GradeResult:
    """Score the output with one or more judge models and pass on the mean score.

    With several judges, each scores independently and the verdict is their mean
    against `pass_threshold`, which reduces single-model bias. A judge whose reply has no
    usable score is left out of the mean.

    Args:
        output: The model's output.
        spec: The grader spec: `rubric`, and optional `pass_threshold` (default 4, on the
            judge's 1-5 scale).
        judge_fn: A single judge model.
        judge_fns: Several judge models; used instead of `judge_fn` when given.
        **kwargs: Grading context, unused here.

    Returns:
        The verdict with the mean score. Undecided when no judge is configured or none
        returned a usable score.
    """
    fns = list(judge_fns) if judge_fns else ([judge_fn] if judge_fn else [])
    if not fns:
        return GradeResult("llm_judge", passed=None, detail="no judge provider configured")
    prompt = (
        "You are grading an AI response. Grade strictly and fairly.\n"
        f"RUBRIC:\n{spec['rubric']}\n\n"
        f"RESPONSE TO GRADE:\n{output}\n\n"
        'Reply with ONLY JSON: {"score": <integer 1-5>, "rationale": "<one sentence>"}.'
    )
    scores, rationales = [], []
    for fn in fns:
        parsed = _safe_json(fn(prompt))
        if not parsed or "score" not in parsed:
            continue
        try:
            score = float(parsed["score"])
        except (TypeError, ValueError):
            continue  # judge returned a non-numeric score (null, "N/A", ...) -> skip
        scores.append(score)
        rationales.append(parsed.get("rationale", ""))
    if not scores:
        return GradeResult("llm_judge", passed=None, score=None,
                           detail=f"no parseable score from {len(fns)} judge(s)")
    mean_score = sum(scores) / len(scores)
    threshold = spec.get("pass_threshold", 4)
    detail = (rationales[0] if len(scores) == 1
              else f"mean {round(mean_score, 2)} across {len(scores)} judges: {scores}")
    return GradeResult("llm_judge", passed=mean_score >= threshold,
                       score=round(mean_score, 2), detail=detail)


def _safe_json(text: str) -> dict[str, Any] | None:
    """Parse the first JSON object in `text`, tolerating surrounding prose.

    Uses raw_decode so trailing text (including stray braces) after a valid
    object doesn't defeat the parse the way a greedy `{.*}` match would.

    Args:
        text: A judge's reply.

    Returns:
        The object, or None if there isn't one that parses.
    """
    start = text.find("{")
    if start == -1:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[start:])
        return cast(dict[str, Any], obj)
    except ValueError:
        return None
