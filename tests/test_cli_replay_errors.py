"""The command line when a replay can't be trusted or can't start."""

import json

import httpx
import pytest

kinescope = pytest.importorskip("kinescope", minversion="0.0.4")

from gatecheck import api, cli, set_client  # noqa: E402
from gatecheck.providers.openai import OpenAIProvider  # noqa: E402


def _reply(request: httpx.Request) -> httpx.Response:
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
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    provider = OpenAIProvider()
    real = api.get_provider
    monkeypatch.setattr(api, "get_provider",
                        lambda name: provider if name == "openai" else real(name))
    yield
    set_client(None)


def _suite_dir(tmp_path, prompt="say positive", target="ask_model", graders=True):
    d = tmp_path / "suites"
    d.mkdir(exist_ok=True)
    grader_lines = "    graders:\n      - {type: exact, value: positive}\n" if graders else "    graders: []\n"
    (d / "app.yaml").write_text(
        "name: app\n"
        f"models: ['python:targets_for_tests:{target}']\n"
        "tasks:\n"
        "  - id: t\n"
        f"    prompt: {prompt}\n" + grader_lines
    )
    return d


def _args(tmp_path, *extra):
    return ["--suites", str(tmp_path / "suites"), "--config", str(tmp_path / "none.yaml"), *extra]


def test_replay_of_a_missing_file_is_a_message_not_a_traceback(tmp_path, capsys):
    _suite_dir(tmp_path)
    rc = cli.main(["run", *_args(tmp_path), "--out", str(tmp_path / "out"),
                   "--replay", str(tmp_path / "nope.zip")])
    out = capsys.readouterr().out
    assert rc == 2
    assert "nope.zip" in out
    assert "no such recording" in out


def test_replay_of_a_file_that_is_not_a_recording_is_a_message(tmp_path, capsys):
    _suite_dir(tmp_path)
    bad = tmp_path / "bad.zip"
    bad.write_text("this is not a bundle")
    rc = cli.main(["run", *_args(tmp_path), "--out", str(tmp_path / "out"),
                   "--replay", str(bad)])
    out = capsys.readouterr().out
    assert rc == 2
    assert "bad.zip" in out
    assert "not a recording" in out


def test_a_diverged_gate_never_prints_pass(tmp_path, capsys):
    _suite_dir(tmp_path)
    bundle = tmp_path / "app.zip"
    baselines = tmp_path / "baselines"
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    assert cli.main(["baseline", *_args(tmp_path), "--baseline-dir", str(baselines),
                     "--record", str(bundle)]) == 0
    capsys.readouterr()

    # Same expected word, different prompt: the recorded answer still passes the grader,
    # but it is the answer to a question this code no longer asks.
    _suite_dir(tmp_path, prompt="please say positive")
    set_client(httpx.Client(transport=httpx.MockTransport(_forbidden)))
    rc = cli.main(["gate", *_args(tmp_path), "--baseline-dir", str(baselines),
                   "--out", str(tmp_path / "out"), "--replay", str(bundle)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "GATE: PASS" not in out
    assert "GATE: FAIL" in out
    assert "no longer matches" in out


def test_the_secret_message_only_offers_what_gatecheck_has(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_SERVICE_API_KEY", "sk-live-0123456789abcdef")
    _suite_dir(tmp_path, target="leaky", graders=False)
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    rc = cli.main(["run", *_args(tmp_path), "--out", str(tmp_path / "out"),
                   "--record", str(tmp_path / "app.zip")])
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAKE_SERVICE_API_KEY" in out
    assert "sk-live-0123456789abcdef" not in out
    assert "--no-secret-scan" not in out  # a flag gatecheck doesn't have
