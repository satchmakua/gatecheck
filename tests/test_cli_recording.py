"""`--record` and `--replay` on the command line: record once with a key, gate offline after."""

import json
import sys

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


def _suite_dir(tmp_path, prompt="say positive", expect="positive"):
    d = tmp_path / "suites"
    d.mkdir(exist_ok=True)
    (d / "app.yaml").write_text(
        "name: app\n"
        "models: ['python:targets_for_tests:ask_model']\n"
        "tasks:\n"
        "  - id: t\n"
        f"    prompt: {prompt}\n"
        "    graders:\n"
        f"      - {{type: exact, value: {expect}}}\n"
    )
    return d


def _args(tmp_path, *extra):
    return ["--suites", str(tmp_path / "suites"), "--config", str(tmp_path / "none.yaml"), *extra]


def test_record_then_gate_offline(tmp_path, capsys):
    _suite_dir(tmp_path)
    bundle = tmp_path / "runs" / "app.zip"
    baselines = tmp_path / "baselines"

    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    rc = cli.main(["baseline", *_args(tmp_path), "--baseline-dir", str(baselines),
                   "--record", str(bundle)])
    out = capsys.readouterr().out
    assert rc == 0
    assert bundle.exists()
    assert "recorded" in out and str(bundle) in out

    set_client(httpx.Client(transport=httpx.MockTransport(_forbidden)))  # no network, no key
    rc = cli.main(["gate", *_args(tmp_path), "--baseline-dir", str(baselines),
                   "--out", str(tmp_path / "out"), "--replay", str(bundle)])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "replayed with 0 divergences" in out
    assert "GATE: PASS" in out


def test_replay_that_no_longer_matches_fails_the_command(tmp_path, capsys):
    _suite_dir(tmp_path)
    bundle = tmp_path / "app.zip"
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    assert cli.main(["run", *_args(tmp_path), "--out", str(tmp_path / "out"),
                     "--record", str(bundle)]) == 0
    capsys.readouterr()

    _suite_dir(tmp_path, prompt="now say positive")  # the prompt changed: a different request
    set_client(httpx.Client(transport=httpx.MockTransport(_forbidden)))
    rc = cli.main(["run", *_args(tmp_path), "--out", str(tmp_path / "out"),
                   "--replay", str(bundle)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "no longer matches" in out
    assert "input-mismatch" in out


def test_record_and_replay_together_is_refused(tmp_path):
    _suite_dir(tmp_path)
    with pytest.raises(SystemExit):
        cli.main(["run", *_args(tmp_path), "--record", "a.zip", "--replay", "b.zip"])


def test_record_without_kinescope_explains_how_to_get_it(tmp_path, monkeypatch, capsys):
    _suite_dir(tmp_path)
    monkeypatch.setitem(sys.modules, "kinescope", None)
    rc = cli.main(["run", *_args(tmp_path), "--out", str(tmp_path / "out"),
                   "--record", str(tmp_path / "app.zip")])
    assert rc == 2
    assert "gatecheck[record]" in capsys.readouterr().out


def test_a_secret_in_the_recording_fails_but_keeps_the_results(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_SERVICE_API_KEY", "sk-live-0123456789abcdef")
    d = tmp_path / "suites"
    d.mkdir()
    (d / "app.yaml").write_text(
        "name: app\n"
        "models: ['python:targets_for_tests:leaky']\n"
        "tasks:\n  - id: t\n    prompt: say positive\n    graders: []\n"
    )
    bundle = tmp_path / "app.zip"
    out_dir = tmp_path / "out"
    set_client(httpx.Client(transport=httpx.MockTransport(_reply)))
    rc = cli.main(["run", *_args(tmp_path), "--out", str(out_dir), "--record", str(bundle)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAKE_SERVICE_API_KEY" in out
    assert "sk-live-0123456789abcdef" not in out
    assert not bundle.exists()
    assert list(out_dir.glob("run-*.json"))  # the results were still written
