"""Run a Python function as the thing under test: `python:module.path:function`.

A model id usually names a model. This one names your own code, so a suite can evaluate a
whole application (a pipeline that retrieves, calls a model or three, and combines the
answers) with the same tasks, graders, baselines and gate as a bare model.

The function is called with the task's `input` when the task has one, otherwise with its
prompt. If it has a parameter named `system` it also gets the task's system prompt. It may
be `async`. What it returns becomes the task's output: a string as it is, a `Completion`
with its tokens (priced by its own model unless it says what it cost), anything else as
JSON.

Async targets all run on one event loop that lasts for the whole process, so a client or a
lock the application keeps between calls stays usable from one task to the next.
"""

import asyncio
import importlib
import inspect
import json
import os
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from functools import reduce
from typing import Any, TypeVar, cast

from .. import recording
from ..pricing import cost_usd
from ..types import Completion, Task
from .base import Provider

_T = TypeVar("_T")


def resolve(target: str) -> Callable[..., Any]:
    """Turn `module.path:function` into the callable it names.

    Modules are looked up in the working directory as well as among installed packages, so
    `gatecheck run` works from a project folder without installing the project.

    Args:
        target: The target, `module.path:function`. The function part may be dotted to
            reach a method or nested attribute.

    Returns:
        The callable.

    Raises:
        ValueError: If the target isn't `module:function`, the module can't be imported,
            or it has no such callable.
    """
    module_name, sep, func_name = target.partition(":")
    if not sep or not module_name or not func_name:
        raise ValueError(
            f"python target {target!r} must be module:function, "
            "for example python:myapp.pipeline:run"
        )
    cwd = os.getcwd()
    if cwd not in sys.path:
        sys.path.insert(0, cwd)
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise ValueError(f"python target: can't import module {module_name!r} ({exc})") from exc
    try:
        func = reduce(getattr, func_name.split("."), module)
    except AttributeError:
        func = None
    if not callable(func):
        raise ValueError(f"python target: module {module_name!r} has no function {func_name!r}")
    return cast(Callable[..., Any], func)


async def _await(awaitable: Awaitable[_T]) -> _T:
    return await awaitable


_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()


def _run_async(awaitable: Awaitable[_T]) -> _T:
    """Run an awaitable on the one event loop every async target shares.

    The loop lives on its own thread for the life of the process. A fresh loop per task
    (asyncio.run) would close under the clients an application keeps between calls.

    Args:
        awaitable: What the target returned.

    Returns:
        The awaitable's result.
    """
    global _loop
    with _loop_lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, name="gatecheck-async-targets",
                             daemon=True).start()
    return asyncio.run_coroutine_threadsafe(_await(awaitable), _loop).result()


class PythonProvider(Provider):
    """Calls a Python function in place of a model.

    Attributes:
        name: The provider id, "python".
        cacheable: Always False. The function is the thing under test and its code changes
            between runs, which a cache keyed on (model id, prompt) can't see, so it is
            never answered from the cache.
    """

    name = "python"
    cacheable = False

    def complete(
        self,
        model: str,
        messages: list[dict[str, str]],
        options: dict[str, Any] | None = None,
    ) -> Completion:
        """Call the function with the last user message, for `gatecheck.complete()`.

        Args:
            model: The target, `module.path:function`.
            messages: Chat messages; the last user message is the input and the system
                message, if any, is passed as `system`.
            options: Unused.

        Returns:
            The function's answer as a completion.
        """
        system = next((m["content"] for m in messages if m["role"] == "system"), None)
        user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        return self._call(model, user, system)

    def complete_task(
        self,
        task: Task,
        model: str,
        messages: list[dict[str, str]],
        options: dict[str, Any] | None = None,
    ) -> Completion:
        """Call the function with a task's input, structured or not, for a suite run.

        Args:
            task: The task; its `input` is passed when it has one, otherwise its prompt.
            model: The target, `module.path:function`.
            messages: Unused; the task carries what the function needs.
            options: Unused.

        Returns:
            The function's answer as a completion.
        """
        value = task.input if task.input is not None else task.prompt
        return self._call(model, value, task.system)

    def _call(self, target: str, value: Any, system: str | None) -> Completion:
        """Resolve the target, call it, and turn its answer into a completion.

        Args:
            target: The target, `module.path:function`.
            value: The argument to call it with.
            system: The system prompt, passed only if the function has a `system`
                parameter.

        Returns:
            The answer. A `Completion` is kept as it is, a string becomes its text, and
            anything else is serialized to JSON. While a run is recorded, the model calls
            the function made are its token usage and cost.

        Raises:
            RuntimeError: If the function calls `sys.exit()`, which would otherwise end the
                whole run.
        """
        func = resolve(target)
        kwargs = {}
        try:
            if "system" in inspect.signature(func).parameters:
                kwargs["system"] = system
        except (TypeError, ValueError):
            pass  # no inspectable signature (a builtin, say): call it with the input alone

        # While a run is being recorded, the calls the function makes are its usage.
        rec = recording.current()
        mark = rec.mark() if rec is not None else None
        started = time.time()
        try:
            result = func(value, **kwargs)
            if inspect.isawaitable(result):
                result = _run_async(result)
        except SystemExit as exc:
            # A script's main() often ends in sys.exit(). Left alone it would end the whole
            # run, and with code 0 a failing gate would report success.
            raise RuntimeError(
                f"the target called sys.exit({exc.code!r}); a target has to return its answer"
            ) from exc
        elapsed = round(time.time() - started, 3)

        if isinstance(result, Completion):
            comp = result
            if not comp.latency_s:
                comp.latency_s = elapsed
        else:
            text = (result if isinstance(result, str)
                    else json.dumps(result, default=str, ensure_ascii=False))
            comp = Completion(text=text, model=target, provider=self.name, latency_s=elapsed)

        if comp.cost_usd is None:
            if mark is not None:
                # Recording: the calls the function made are what it used, all of them.
                usage = cast(recording.Recording, rec).usage_since(mark)
                comp.prompt_tokens = usage.prompt_tokens
                comp.completion_tokens = usage.completion_tokens
                comp.cost_usd = usage.cost_usd
            elif comp is result:
                # A Completion handed straight back is priced by the model that made it.
                comp.cost_usd = cost_usd(f"{comp.provider}:{comp.model}",
                                         comp.prompt_tokens, comp.completion_tokens)
        return comp
