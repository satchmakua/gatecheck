"""The `command` grader: run a command on the output and pass when it exits 0.

For checks a string match can't make: does the generated code compile, do its tests pass,
does a file validate. The output goes to the command's stdin, or, when the command has a
`{file}` placeholder, into a temporary file whose path takes the placeholder's place.

The command runs as written, with the run's environment, like a line in a Makefile. A suite
is code: only run suites you trust.
"""

import os
import subprocess
import tempfile
from typing import Any

from ..types import GradeResult


def grade_command(output: str, spec: dict[str, Any], **kwargs: Any) -> GradeResult:
    """Run a command on the output and pass when it exits 0.

    Args:
        output: The model's output.
        spec: The grader spec: `command` (a shell string, or a list run without a shell),
            optional `timeout` in seconds (default 60), and optional `suffix` for the
            temporary file's name (default `.txt`).
        **kwargs: Grading context, unused here.

    Returns:
        The verdict, with the exit code and the end of what the command printed. A command
        that times out fails.

    Raises:
        ValueError: If the spec has no `command`.
    """
    command = spec.get("command")
    if not command:
        raise ValueError("a command grader needs a `command`")
    timeout = float(spec.get("timeout", 60))
    as_file = "{file}" in (command if isinstance(command, str) else " ".join(command))

    path = None
    try:
        if as_file:
            fd, path = tempfile.mkstemp(suffix=spec.get("suffix", ".txt"))
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(output)
            command = (command.replace("{file}", path) if isinstance(command, str)
                       else [part.replace("{file}", path) for part in command])
        try:
            proc = subprocess.run(
                command, shell=isinstance(command, str), timeout=timeout,
                input=None if as_file else output, capture_output=True,
                text=True, encoding="utf-8", errors="replace",
            )
        except subprocess.TimeoutExpired:
            return GradeResult("command", passed=False, detail=f"timed out after {timeout:g}s")
    finally:
        if path is not None:
            os.unlink(path)

    said = " ".join((proc.stderr or proc.stdout or "").split())
    detail = f"exit {proc.returncode}" + (f": {said[-300:]}" if said else "")
    return GradeResult("command", passed=proc.returncode == 0, detail=detail)
