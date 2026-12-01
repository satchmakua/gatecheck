"""What a replay sends, costs and uses: nothing, nothing, and never the cache."""

import json

import httpx
import pytest

kinescope = pytest.importorskip("kinescope", minversion="0.0.4")

import targets_for_tests as targets  # noqa: E402

from gatecheck import api, recording, set_client  # noqa: E402
from gatecheck import runner as runner_mod  # noqa: E402
from gatecheck.providers.openai import OpenAIProvider  # noqa: E402
from gatecheck.runner import run_suites  # noqa: E402
from gatecheck.types import Suite, Task  # noqa: E402

CONFIG = {"default_provider": "ollama", "model_options": {}}


def _reply(request: httpx.Request) -> httpx.Response:
    asked = json.loads(request.content)["messages"][-1]["content"]
    return httpx.Response(200, json={
        "model": "gpt-4o-mini",
        "choices": [{"message": {"role": "assistant", "content": asked.split()[-1]}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 3},
    })


def _judge_reply(request: httpx.Request) -> httpx.Response:
    """Answers a judge prompt with a score, and anything else by echoing its last word."""
    asked = json.loads(request.content)["messages"][-1]["content"]
    text = '{"score": 5, "reason": "fine"}' if "score" in asked.lower() else asked.split()[-1]
    return httpx.Response(200, json={
        "model": "gpt-4o-mini",
        "choices": [{"message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 3},
    })


def _forbidden(request: httpx.Request) -> httpx.Response:
    raise AssertionError("replay touched the network")


@pytest.fixture(autouse=True)
def openai_through_a_mock(monkeypatch):
    """Both the application's calls and the runner's own go to OpenAI through a mock."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    provider = OpenAIProvider()
    real_api, real_runner = api.get_provider, runner_mod.get_provider
    monkeypatch.setattr(api, "get_provider",
                        lambda name: provider if name == "openai" else real_api(name))
    monkeypatch.setattr(runner_mod, "get_provider",
                        lambda name, **kw: provider if name == "openai" else real_runner(name, **kw))
    targets.CALLS.clear()
    yield
    set_client(None)


def _model_suite(prompts):
    tasks = [Task(id=f"t{i}", prompt=p, graders=[{"type": "exact", "value": p.split()[-1]}])
             for i, p in enumerate(prompts)]
    return Suite(name="models", tasks=tasks, models=["openai:gpt-4o-mini"])


def test_replay_stays_offline_for_a_bundle_recorded_without_httpx_capture(tmp_path):
    """A bundle made with kinescope.http_client() carries no httpx capture kind. Replaying
    it must still answer from the recording, not send the request for real."""
    from kinescope.store.local import LocalStore

    suite = _model_suite(["say positive"])
    store = LocalStore(tmp_path / "store")
    with kinescope.record("by-hand", store=store) as rec:
        set_client(kinescope.http_client(inner=httpx.MockTransport(_reply)))
        (recorded,) = run_suites([suite], CONFIG)
    path = tmp_path / "by-hand.zip"
    kinescope.export_bundle(rec.run_id, path, store)

    set_client(httpx.Client(transport=httpx.MockTransport(_forbidden)))
    with recording.replay(path) as rep:
        (replayed,) = run_suites([suite], CONFIG)
    assert replayed.error is None
    assert replayed.output == recorded.output == "positive"
    assert rep.divergences == []


def test_a_replayed_model_target_reports_no_tokens_or_cost(tmp_path):
    path = tmp_path / "models.zip"
    suite = _model_suite(["say positive", "say negative"])
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    with recording.record(path):
        recorded = run_suites([suite], CONFIG)
    assert all(r.cost_usd > 0 for r in recorded)  # the real run was priced

    set_client(httpx.Client(transport=httpx.MockTransport(_forbidden)))
    with recording.replay(path) as rep:
        replayed = run_suites([suite], CONFIG, max_cost=0.0000001)  # a budget can't stop it
    assert len(replayed) == 2
    assert [(r.prompt_tokens, r.completion_tokens, r.cost_usd) for r in replayed] == [(0, 0, 0)] * 2
    assert rep.divergences == []


def test_a_replayed_judge_costs_nothing(tmp_path):
    path = tmp_path / "judged.zip"
    task = Task(id="t", prompt="say positive", graders=[
        {"type": "llm_judge", "rubric": "is it a word?", "threshold": 1,
         "judge_model": "openai:gpt-4o-mini"}])
    suite = Suite(name="app", tasks=[task], models=["python:targets_for_tests:ask_model"])
    set_client(httpx.Client(transport=httpx.MockTransport(_judge_reply)))
    with recording.record(path):
        (recorded,) = run_suites([suite], CONFIG)
    assert recorded.error is None
    assert recorded.judge_cost_usd > 0

    set_client(httpx.Client(transport=httpx.MockTransport(_forbidden)))
    with recording.replay(path) as rep:
        (replayed,) = run_suites([suite], CONFIG)
    assert replayed.error is None
    assert (replayed.cost_usd, replayed.judge_cost_usd) == (0, 0)
    assert rep.divergences == []


def test_the_cache_is_not_used_while_recording(tmp_path):
    """A task answered from the cache makes no call, so it would be missing from the
    recording and the replay could never match."""
    cache_dir = tmp_path / "cache"
    suite = _model_suite(["say positive"])
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    run_suites([suite], CONFIG, cache_dir=str(cache_dir))  # warm the cache

    path = tmp_path / "models.zip"
    with recording.record(path):
        (recorded,) = run_suites([suite], CONFIG, cache_dir=str(cache_dir))
    assert recorded.cached is False

    set_client(httpx.Client(transport=httpx.MockTransport(_forbidden)))
    with recording.replay(path) as rep:
        (replayed,) = run_suites([suite], CONFIG, cache_dir=str(cache_dir))
    assert replayed.cached is False
    assert replayed.output == "positive"
    assert rep.divergences == []


def test_a_refused_recording_does_not_pass_off_an_older_one(tmp_path, monkeypatch):
    """If a new recording is refused, the file from an earlier run must not be left looking
    like the result of this one."""
    path = tmp_path / "app.zip"
    good = Suite(name="app", tasks=[Task(id="t", prompt="say positive", graders=[])],
                 models=["python:targets_for_tests:ask_model"])
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    with recording.record(path):
        run_suites([good], CONFIG)
    assert path.exists()

    monkeypatch.setenv("FAKE_SERVICE_API_KEY", "sk-live-0123456789abcdef")
    leaky = Suite(name="app", tasks=[Task(id="t", prompt="say positive", graders=[])],
                  models=["python:targets_for_tests:leaky"])
    with pytest.raises(kinescope.SecretLeakError):
        with recording.record(path):
            run_suites([leaky], CONFIG)
    assert not path.exists()
