"""A gatecheck run recorded by Kinescope replays offline, with the server gone.

This is what lets a recorded eval gate CI with no API key: every provider call goes through
`set_client()`'s client, Kinescope records the exchange, and replay answers from the
recording instead of the network.
"""

import pytest

kinescope = pytest.importorskip("kinescope")

# gatecheck runs tasks on a thread pool. Kinescope's store only accepts writes from worker
# threads from 0.0.3 on, so older versions can't record a run at all.
if tuple(int(x) for x in kinescope.__version__.split(".")[:3]) < (0, 0, 3):
    pytest.skip("recording a threaded run needs kinescope >= 0.0.3", allow_module_level=True)

from gatecheck import runner as runner_mod  # noqa: E402
from gatecheck import set_client  # noqa: E402
from gatecheck.providers.openai import OpenAIProvider  # noqa: E402
from gatecheck.report import summarize  # noqa: E402
from gatecheck.runner import run_suites  # noqa: E402
from gatecheck.types import Suite, Task  # noqa: E402

from test_e2e import StubServer, _openai_body  # noqa: E402

CONFIG = {"default_provider": "ollama", "model_options": {}}


def _suite():
    task = Task(id="sentiment", prompt="classify: great!", system="one word",
                graders=[{"type": "exact", "value": "positive"}])
    return Suite(name="s", tasks=[task], models=["openai:gpt-x"])


def _run(monkeypatch, base_url):
    provider = OpenAIProvider(base_url=base_url)
    monkeypatch.setattr(runner_mod, "get_provider", lambda name, **kw: provider)
    set_client(kinescope.http_client())
    return run_suites([_suite()], CONFIG)


def _key(results):
    return [(r.task_id, r.output, r.prompt_tokens, r.completion_tokens, r.verdict)
            for r in results]


def test_recorded_run_replays_offline(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    try:
        with StubServer([(200, _openai_body("positive"))]) as stub:
            base_url = stub.base_url
            with kinescope.record("gatecheck") as rec:
                recorded = _run(monkeypatch, base_url)
        # The stub is shut down: anything that reaches the network now fails.
        with kinescope.replay(rec.run_id) as rep:
            replayed = _run(monkeypatch, base_url)
    finally:
        set_client(None)

    assert not rep.divergences
    assert recorded[0].verdict is True
    assert _key(replayed) == _key(recorded)
    # Latency is wall-clock time, which isn't part of the recording, so the summaries match
    # on everything else.
    wall_clock = {"p50_latency_s", "p95_latency_s"}

    def without_latency(rows):
        return [{k: v for k, v in row.items() if k not in wall_clock} for row in rows]

    assert without_latency(summarize(replayed)) == without_latency(summarize(recorded))
