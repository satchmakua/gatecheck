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
