"""Record the model calls an application makes during a run, and replay them offline."""

import json
import sys

import httpx
import pytest

kinescope = pytest.importorskip("kinescope", minversion="0.0.4")

import targets_for_tests as targets  # noqa: E402
from gatecheck import api, recording, set_client  # noqa: E402
from gatecheck.pricing import cost_usd  # noqa: E402
from gatecheck.providers.openai import OpenAIProvider  # noqa: E402
from gatecheck.runner import run_suites  # noqa: E402
from gatecheck.types import Suite, Task  # noqa: E402

CONFIG = {"default_provider": "ollama", "model_options": {}}


def _reply(request: httpx.Request) -> httpx.Response:
    """An OpenAI-shaped answer that echoes the last word of the prompt it was sent."""
    asked = json.loads(request.content)["messages"][-1]["content"]
    return httpx.Response(200, json={
        "model": "gpt-4o-mini",
        "choices": [{"message": {"role": "assistant", "content": asked.split()[-1]}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 3},
    })


def _forbidden(request: httpx.Request) -> httpx.Response:
    raise AssertionError("replay touched the network")


@pytest.fixture(autouse=True)
def openai_through_a_mock(monkeypatch):
    """The application's model calls go to api.openai.com through a mock transport."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    provider = OpenAIProvider()
    real = api.get_provider
    monkeypatch.setattr(api, "get_provider",
                        lambda name: provider if name == "openai" else real(name))
    targets.CALLS.clear()
    targets.ACTIVE.update(now=0, max=0)
    yield
    set_client(None)


def _suite(prompts, target="ask_model"):
    tasks = [Task(id=f"t{i}", prompt=p, graders=[{"type": "exact", "value": p.split()[-1]}])
             for i, p in enumerate(prompts)]
    return Suite(name="app", tasks=tasks, models=[f"python:targets_for_tests:{target}"])


def test_recorded_target_is_priced_from_its_calls(tmp_path):
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    path = tmp_path / "runs" / "app.zip"
    with recording.record(path) as rec:
        (r,) = run_suites([_suite(["say positive"])], CONFIG)
        assert rec.divergences == []

    assert r.output == "positive"
    assert r.verdict is True
    assert (r.prompt_tokens, r.completion_tokens) == (11, 3)
    assert r.cost_usd == cost_usd("openai:gpt-4o-mini", 11, 3) > 0
    assert path.exists()
    assert recording.current() is None


def test_replay_answers_from_the_bundle_with_the_server_gone(tmp_path):
    path = tmp_path / "app.zip"
    suite = _suite(["say positive", "say negative"])
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    with recording.record(path):
        recorded = run_suites([suite], CONFIG)

    set_client(httpx.Client(transport=httpx.MockTransport(_forbidden)))
    with recording.replay(path) as rep:
        replayed = run_suites([suite], CONFIG)

    assert [r.output for r in replayed] == [r.output for r in recorded] == ["positive", "negative"]
    assert [r.verdict for r in replayed] == [True, True]
    assert [r.cost_usd for r in replayed] == [0, 0]  # nothing was called, so nothing was spent
    assert [r.prompt_tokens for r in replayed] == [0, 0]
    assert rep.divergences == []


def test_recording_runs_one_task_at_a_time(tmp_path):
    """A recording replays by position, so recorded and replayed runs go one task at a time
    whatever --concurrency says."""
    path = tmp_path / "app.zip"
    suite = _suite([f"say w{i}" for i in range(6)], target="slow_ask")
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    with recording.record(path):
        recorded = run_suites([suite], CONFIG, workers=4)
    assert targets.ACTIVE["max"] == 1

    set_client(httpx.Client(transport=httpx.MockTransport(_forbidden)))
    with recording.replay(path) as rep:
        replayed = run_suites([suite], CONFIG, workers=4)
    assert [r.output for r in replayed] == [r.output for r in recorded]
    assert rep.divergences == []


def test_a_changed_prompt_shows_as_a_divergence(tmp_path):
    path = tmp_path / "app.zip"
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    with recording.record(path):
        run_suites([_suite(["say positive"])], CONFIG)

    set_client(httpx.Client(transport=httpx.MockTransport(_forbidden)))
    with recording.replay(path) as rep:
        run_suites([_suite(["now say something else"])], CONFIG)
    assert rep.divergences, "a different request must not pass as a faithful replay"
    assert rep.divergences[0]["reason"] == "input-mismatch"


def test_bundle_is_not_written_when_it_holds_a_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_SERVICE_API_KEY", "sk-live-0123456789abcdef")
    path = tmp_path / "app.zip"
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    with pytest.raises(kinescope.SecretLeakError, match="FAKE_SERVICE_API_KEY"):
        with recording.record(path):
            run_suites([_suite(["say positive"], target="leaky")], CONFIG)
    assert not path.exists()
    assert recording.current() is None


def test_an_error_in_the_block_writes_no_bundle(tmp_path):
    path = tmp_path / "app.zip"
    with pytest.raises(RuntimeError, match="stop"), recording.record(path):
        raise RuntimeError("stop")
    assert not path.exists()
    assert recording.current() is None


def test_missing_kinescope_is_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "kinescope", None)  # makes `import kinescope` fail
    with pytest.raises(recording.RecordingUnavailable, match=r"gatecheck\[record\]"):
        with recording.record(tmp_path / "app.zip"):
            pass


def test_replay_needs_no_api_key(tmp_path, monkeypatch):
    """The point of a replay is a gate that runs where there are no secrets. Gatecheck's own
    providers refuse to send without a key, so a replay must not ask them for one."""
    path = tmp_path / "app.zip"
    suite = _suite(["say positive"])
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    with recording.record(path):
        (recorded,) = run_suites([suite], CONFIG)

    monkeypatch.delenv("OPENAI_API_KEY")
    keyless = OpenAIProvider()  # built with no key, as it would be in CI
    monkeypatch.setattr(api, "get_provider", lambda name: keyless)
    set_client(httpx.Client(transport=httpx.MockTransport(_forbidden)))
    with recording.replay(path) as rep:
        (replayed,) = run_suites([suite], CONFIG)

    assert replayed.error is None
    assert replayed.output == recorded.output
    assert rep.divergences == []


def test_a_missing_key_still_fails_outside_a_replay(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY is not set"):
        OpenAIProvider().complete("gpt-4o-mini", [{"role": "user", "content": "hi"}])
