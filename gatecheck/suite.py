"""Load eval suites from YAML files."""

import json
from pathlib import Path

import yaml

from .types import Suite, Task


def _prompt(task):
    """A task's prompt: its own, or the JSON text of its structured `input`."""
    if task.get("prompt") is not None:
        return task["prompt"]
    if "input" in task:
        # default=str: YAML reads a bare date as a date, which JSON has no word for.
        return json.dumps(task["input"], default=str, ensure_ascii=False)
    raise ValueError(f"task {task.get('id', '?')!r} needs a prompt or an input")


def load_suites(path, only=None):
    """Load one suite file or every *.yaml in a directory.

    `only` optionally restricts to suites whose name is in the given list.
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
