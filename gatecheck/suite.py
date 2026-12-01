"""Load eval suites from YAML files."""

import json
from pathlib import Path
from typing import Any, cast

import yaml

from .types import Suite, Task


def _prompt(task: dict[str, Any]) -> str:
    """Return a task's prompt: its own, or the JSON text of its structured `input`.

    Args:
        task: The task as read from YAML.

    Returns:
        The prompt text.

    Raises:
        ValueError: If the task has neither a prompt nor an input.
    """
    if task.get("prompt") is not None:
        return cast(str, task["prompt"])
    if "input" in task:
        # default=str: YAML reads a bare date as a date, which JSON has no word for.
        return json.dumps(task["input"], default=str, ensure_ascii=False)
    raise ValueError(f"task {task.get('id', '?')!r} needs a prompt or an input")


def load_suites(path: str | Path, only: list[str] | None = None) -> list[Suite]:
    """Load one suite file, or every `*.yaml` file in a directory.

    Suite-level tags are added to every task's own tags.

    Args:
        path: A suite file or a directory of them.
        only: If given, keep only suites whose name is in this list.

    Returns:
        The suites, in file-name order.
    """
    p = Path(path)
    files = [p] if p.is_file() else sorted(p.glob("*.yaml"))
    suites = []
    for f in files:
        raw = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        name = raw.get("name", f.stem)
        if only and name not in only:
            continue
        suite_tags = raw.get("tags", []) or []
        tasks = [
            Task(
                id=t["id"],
                prompt=_prompt(t),
                system=t.get("system"),
                graders=t.get("graders", []),
                expected=t.get("expected"),
                input=t.get("input"),
                # suite-level tags apply to every task, plus the task's own
                tags=list(dict.fromkeys([*suite_tags, *(t.get("tags", []) or [])])),
            )
            for t in raw.get("tasks", [])
        ]
        suites.append(Suite(
            name=name,
            description=raw.get("description", ""),
            tasks=tasks,
            models=raw.get("models"),
        ))
    return suites
