"""Deterministic graders: no model in the loop, so verdicts are reproducible."""

import json
import re
from collections.abc import Callable
from typing import Any

from jsonschema import ValidationError, validate

from ..types import GradeResult


def grade_exact(output: str, spec: dict[str, Any], **kwargs: Any) -> GradeResult:
    """Pass if the output, stripped of surrounding whitespace, equals `value`.

    Args:
        output: The model's output.
        spec: The grader spec: `value`, and optional `ignorecase`.
        **kwargs: Grading context, unused here.

    Returns:
        The verdict.
    """
    target = spec["value"]
    out = output.strip()
    ok = (out.lower() == target.lower()) if spec.get("ignorecase") else (out == target)
    return GradeResult("exact", passed=ok, detail=f"== {target!r}")


def grade_contains(output: str, spec: dict[str, Any], **kwargs: Any) -> GradeResult:
    """Pass if expected text appears in the output.

    Args:
        output: The model's output.
        spec: The grader spec: `any_of` (pass if any appears), `all_of` (pass only if
            all appear) or `value` (one string or a list, treated as `any_of`), and
            optional `ignorecase`.
        **kwargs: Grading context, unused here.

    Returns:
        The verdict, listing which strings matched.
    """
    needles = spec.get("any_of") or spec.get("all_of") or spec.get("value") or []
    if isinstance(needles, str):
        needles = [needles]
    ic = spec.get("ignorecase", False)
    hay = output.lower() if ic else output
    found = [n for n in needles if (n.lower() if ic else n) in hay]
    require_all = "all_of" in spec
    ok = (len(found) == len(needles)) if require_all else (len(found) > 0)
    return GradeResult("contains", passed=ok, detail=f"matched {found} of {needles}")


def grade_regex(output: str, spec: dict[str, Any], **kwargs: Any) -> GradeResult:
    """Pass if `pattern` matches anywhere in the output.

    Args:
        output: The model's output.
        spec: The grader spec: `pattern` (a Python regex), and optional `ignorecase`.
        **kwargs: Grading context, unused here.

    Returns:
        The verdict.
    """
    flags = re.IGNORECASE if spec.get("ignorecase") else 0
    match = re.search(spec["pattern"], output, flags)
    return GradeResult("regex", passed=bool(match),
                       detail=f"/{spec['pattern']}/ -> {bool(match)}")


def grade_json_schema(output: str, spec: dict[str, Any], **kwargs: Any) -> GradeResult:
    """Pass if the output holds valid JSON, conforming to `schema` when one is given.

    The JSON may be inside a fenced code block or surrounded by prose.

    Args:
        output: The model's output.
        spec: The grader spec, with an optional JSON Schema under `schema`.
        **kwargs: Grading context, unused here.

    Returns:
        The verdict, with the parse or schema error when it fails.
    """
    text = _extract_json(output)
    try:
        obj = json.loads(text)
    except Exception as exc:
        return GradeResult("json_schema", passed=False, detail=f"invalid JSON: {exc}")
    schema = spec.get("schema")
    if schema:
        try:
            validate(obj, schema)
        except ValidationError as exc:
            return GradeResult("json_schema", passed=False, detail=f"schema: {exc.message}")
    return GradeResult("json_schema", passed=True, detail="valid")


def _extract_json(text: str) -> str:
    """Find the JSON in an output.

    Args:
        text: The model's output.

    Returns:
        The contents of the first fenced code block if there is one, else the span from
        the first `{` to the last `}`, else the whole text stripped.
    """
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        return fenced.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start:end + 1]
    return text.strip()


DETERMINISTIC: dict[str, Callable[..., GradeResult]] = {
    "exact": grade_exact,
    "contains": grade_contains,
    "regex": grade_regex,
    "json_schema": grade_json_schema,
}
