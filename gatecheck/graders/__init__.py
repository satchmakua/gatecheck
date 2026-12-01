"""Grader registry and dispatch."""

from collections.abc import Callable
from typing import Any, cast

from ..types import GradeResult
from .command import grade_command
from .deterministic import DETERMINISTIC
from .forecast import grade_probability
from .llm_judge import JudgeFn, grade_llm_judge
from .pairwise import grade_pairwise

Grader = Callable[..., GradeResult]
"""A grader: called as `grader(output, spec, **context)` and returns its verdict."""

# No model in the loop: these run under --deterministic-only.
_NO_MODEL: dict[str, Grader] = {
    **DETERMINISTIC, "probability": grade_probability, "command": grade_command,
}

_GRADERS = dict(_NO_MODEL)
_GRADERS["llm_judge"] = grade_llm_judge
_GRADERS["pairwise"] = grade_pairwise

# judge-backed graders are NOT in _NO_MODEL -> skipped under --deterministic-only
DETERMINISTIC_TYPES = set(_NO_MODEL)
JUDGE_TYPES = {"llm_judge", "pairwise"}


def run_grader(
    spec: dict[str, Any],
    output: str,
    judge_fn: JudgeFn | None = None,
    judge_fns: list[JudgeFn] | None = None,
    task_input: str | None = None,
) -> GradeResult:
    """Grade one output with the grader a spec names.

    Args:
        spec: The grader spec from the suite; its `type` picks the grader.
        output: The model's output to grade.
        judge_fn: A judge model, for the judge-backed graders.
        judge_fns: Several judge models, for an ensemble.
        task_input: The task's prompt, which the pairwise judge sees for context.

    Returns:
        The verdict. An unknown grader type gives an undecided result rather than an
        error.
    """
    fn = _GRADERS.get(cast(str, spec.get("type")))
    if fn is None:
        return GradeResult(spec.get("type", "?"), passed=None, detail="unknown grader")
    return fn(output, spec, judge_fn=judge_fn, judge_fns=judge_fns, task_input=task_input)


def is_deterministic(spec: dict[str, Any]) -> bool:
    """Report whether a grader runs without a model in the loop.

    Args:
        spec: The grader spec from the suite.

    Returns:
        True for the graders that still run under `--deterministic-only`.
    """
    return spec.get("type") in DETERMINISTIC_TYPES
