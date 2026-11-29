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
from functools import reduce

from .. import recording
from ..pricing import cost_usd
from ..types import Completion
from .base import Provider


def resolve(target):
    """Turn `module.path:function` into the callable it names.

    Modules are looked up in the working directory as well as among installed packages, so
    `gatecheck run` works from a project folder without installing the project.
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
    return func


async def _await(awaitable):
    return await awaitable


_loop = None
_loop_lock = threading.Lock()


def _run_async(awaitable):
    """Run an awaitable on the one event loop every async target shares.

    The loop lives on its own thread for the life of the process. A fresh loop per task
    (asyncio.run) would close under the clients an application keeps between calls.
    """
    global _loop
    with _loop_lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, name="gatecheck-async-targets",
                             daemon=True).start()
    return asyncio.run_coroutine_threadsafe(_await(awaitable), _loop).result()


class PythonProvider(Provider):
    name = "python"

    # The function is the thing under test and its code changes between runs, which a
    # cache keyed on (model id, prompt) can't see. Never answer for it from the cache.
    cacheable = False

    def complete(self, model, messages, options=None):
        """For `gatecheck.complete("python:...")`: the function gets the user message."""
        system = next((m["content"] for m in messages if m["role"] == "system"), None)
        user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        return self._call(model, user, system)

    def complete_task(self, task, model, messages, options=None):
        """For a suite run: the function gets the task's input, structured or not."""
        value = task.input if task.input is not None else task.prompt
        return self._call(model, value, task.system)

    def _call(self, target, value, system):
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
                usage = rec.usage_since(mark)
                comp.prompt_tokens = usage.prompt_tokens
                comp.completion_tokens = usage.completion_tokens
                comp.cost_usd = usage.cost_usd
            elif comp is result:
                # A Completion handed straight back is priced by the model that made it.
                comp.cost_usd = cost_usd(f"{comp.provider}:{comp.model}",
                                         comp.prompt_tokens, comp.completion_tokens)
        return comp
