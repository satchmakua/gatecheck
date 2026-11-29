"""Target functions for the `python:` provider tests: stand-ins for a real application."""

import gatecheck
from gatecheck.types import Completion

CALLS = []  # every call, in order, so a test can see what a target was given


def shout(prompt):
    CALLS.append(prompt)
    return prompt.upper()


def grade(item):
    """Takes structured input, returns structured output, like an application would."""
    CALLS.append(item)
    days = "".join(ch for ch in item["answer"] if ch.isdigit())
    return {"question": item["question"], "days": int(days), "ok": int(days) <= 30}


def forecast(item):
    """A forecaster that answers with the task's own guess: stands in for a pipeline."""
    return {"probability": item["guess"], "reasoning": "fixed for the test"}


def with_system(prompt, system=None):
    return f"{system}|{prompt}"


async def async_shout(prompt):
    return prompt.upper()


def boom(prompt):
    raise ValueError("the application fell over")


def priced(prompt):
    return Completion(text="x", model="m", provider="p", prompt_tokens=10,
                      completion_tokens=5, cost_usd=0.25)


def ask_model(prompt):
    """An application that makes one model call of its own."""
    CALLS.append(prompt)
    return gatecheck.complete("openai:gpt-4o-mini", "one word", prompt).text


ACTIVE = {"now": 0, "max": 0}


def slow_ask(prompt):
    """Like ask_model, but notes how many calls were in flight at once."""
    import time

    ACTIVE["now"] += 1
    ACTIVE["max"] = max(ACTIVE["max"], ACTIVE["now"])
    try:
        time.sleep(0.02)
        return gatecheck.complete("openai:gpt-4o-mini", "one word", prompt).text
    finally:
        ACTIVE["now"] -= 1


def leaky(prompt):
    """Sends a credential in the request body, where header redaction can't see it."""
    import os

    secret = os.environ["FAKE_SERVICE_API_KEY"]
    return gatecheck.complete("openai:gpt-4o-mini", "one word", f"{prompt} {secret}").text


def quits(prompt):
    """An application that calls sys.exit, as a script's main() often does."""
    import sys

    sys.exit(0)


import httpx  # noqa: E402

_SHARED = httpx.AsyncClient(
    transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))
)


async def async_with_shared_client(prompt):
    """Keeps one async client for the whole run, as real async applications do."""
    reply = await _SHARED.get("https://api.example.test/ping")
    return f"{prompt}:{reply.json()['ok']}"


def returns_completion(prompt):
    """Hands back the model's Completion itself, tokens and all."""
    return gatecheck.complete("openai:gpt-4o-mini", "one word", prompt)


def city(prompt):
    return {"city": "Zürich"}


LOOPS = []


async def which_loop(prompt):
    """Notes the event loop it ran on. A client kept between tasks only works if every
    task runs on the same one."""
    import asyncio

    LOOPS.append(asyncio.get_running_loop())
    return prompt
