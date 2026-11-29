"""Awkward targets: ones that exit, keep an async client, or speak in more than ASCII."""

import datetime
import json
from unittest import mock

import httpx
import pytest

import targets_for_tests as targets
from gatecheck import api, cli, recording, set_client
from gatecheck.pricing import cost_usd
from gatecheck.providers.openai import OpenAIProvider
from gatecheck.runner import run_suites
from gatecheck.suite import load_suites
from gatecheck.types import Completion, Suite, Task

CONFIG = {"default_provider": "ollama", "model_options": {}}


def _run(tasks, model, **kwargs):
    return run_suites([Suite(name="app", tasks=tasks, models=[model])], CONFIG, **kwargs)


def test_a_target_that_calls_sys_exit_is_a_failed_task():
    """sys.exit(0) inside a target must not end the run, least of all with exit code 0."""
    tasks = [Task(id="quit", prompt="x", graders=[{"type": "exact", "value": "X"}]),
             Task(id="after", prompt="x", graders=[{"type": "exact", "value": "X"}])]
    first = _run(tasks[:1], "python:targets_for_tests:quits")
    second = _run(tasks[1:], "python:targets_for_tests:shout")
    assert first[0].verdict is False
    assert "sys.exit" in first[0].error
    assert second[0].verdict is True


def test_gate_does_not_pass_because_a_target_exited(tmp_path):
    d = tmp_path / "suites"
    d.mkdir()
    (d / "app.yaml").write_text(
        "name: app\nmodels: ['python:targets_for_tests:quits']\n"
        "tasks:\n  - id: t\n    prompt: x\n    graders:\n      - {type: exact, value: X}\n"
    )
    rc = cli.main(["gate", "--suites", str(d), "--config", str(tmp_path / "none.yaml"),
                   "--baseline-dir", str(tmp_path / "b"), "--out", str(tmp_path / "out"),
                   "--min-pass-rate", "1.0"])
    assert rc == 1


def test_async_target_keeps_its_client_across_tasks():
    tasks = [Task(id=f"t{i}", prompt=f"p{i}", graders=[{"type": "exact", "value": f"p{i}:True"}])
             for i in range(3)]
    results = _run(tasks, "python:targets_for_tests:async_with_shared_client")
    assert [r.error for r in results] == [None, None, None]
    assert [r.verdict for r in results] == [True, True, True]


def test_async_targets_share_one_event_loop():
    """An async application keeps clients and locks that belong to one event loop. A new
    loop per task breaks them on the second task ("Event loop is closed")."""
    targets.LOOPS.clear()
    tasks = [Task(id=f"t{i}", prompt="p", graders=[]) for i in range(3)]
    results = _run(tasks, "python:targets_for_tests:which_loop", workers=3)
    assert [r.error for r in results] == [None, None, None]
    assert len(targets.LOOPS) == 3
    assert all(loop is targets.LOOPS[0] for loop in targets.LOOPS)
    assert not targets.LOOPS[0].is_closed()


def test_non_ascii_output_is_not_escaped():
    task = Task(id="t", prompt="where?", graders=[{"type": "contains", "any_of": ["Zürich"]}])
    (r,) = _run([task], "python:targets_for_tests:city")
    assert "Zürich" in r.output
    assert r.verdict is True


def test_yaml_dates_in_an_input_load(tmp_path):
    (tmp_path / "app.yaml").write_text(
        "name: app\nmodels: ['python:targets_for_tests:shout']\n"
        "tasks:\n  - id: t\n    input: {closes: 2026-12-01, city: Zürich}\n    graders: []\n",
        encoding="utf-8",
    )
    (suite,) = load_suites(tmp_path)
    task = suite.tasks[0]
    assert task.input == {"closes": datetime.date(2026, 12, 1), "city": "Zürich"}
    assert json.loads(task.prompt) == {"closes": "2026-12-01", "city": "Zürich"}
    assert "Zürich" in task.prompt


def test_a_returned_completion_is_priced_by_its_own_model(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    provider = OpenAIProvider()
    real = api.get_provider
    monkeypatch.setattr(api, "get_provider",
                        lambda name: provider if name == "openai" else real(name))

    def reply(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "positive"}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 3}})

    set_client(httpx.Client(transport=httpx.MockTransport(reply)))
    try:
        task = Task(id="t", prompt="say positive", graders=[])
        (r,) = _run([task], "python:targets_for_tests:returns_completion")
    finally:
        set_client(None)
    assert r.output == "positive"
    assert (r.prompt_tokens, r.completion_tokens) == (11, 3)
    assert r.cost_usd == cost_usd("openai:gpt-4o-mini", 11, 3) > 0


def test_a_mock_provider_is_still_called_through_complete(monkeypatch):
    """A test double built with unittest.mock answers to any attribute name. The runner's
    optional hooks must not mistake that for a provider that defines them."""
    from gatecheck import runner as runner_mod

    fake = mock.Mock()
    fake.complete.return_value = Completion(text="ok", model="m", provider="openai")
    monkeypatch.setattr(runner_mod, "get_provider", lambda name, **kw: fake)
    task = Task(id="t", prompt="x", graders=[{"type": "exact", "value": "ok"}])
    (r,) = _run([task], "openai:gpt-x", cache=True)
    assert r.verdict is True
    fake.complete.assert_called_once()
    fake.complete_task.assert_not_called()


def test_a_pairwise_judge_error_names_the_grader_family():
    task = Task(id="t", prompt="hello",
                graders=[{"type": "pairwise", "baseline": "hi", "criteria": "louder"}])
    (r,) = _run([task], "python:targets_for_tests:shout")
    assert "judge_model" in r.error
    assert "pairwise" in r.error


def test_record_without_kinescope_is_a_clear_error(tmp_path, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "kinescope", None)  # makes `import kinescope` fail
    with pytest.raises(recording.RecordingUnavailable, match=r"gatecheck\[record\]"):
        with recording.record(tmp_path / "app.zip"):
            pass


def test_cli_record_without_kinescope_explains_how_to_get_it(tmp_path, monkeypatch, capsys):
    import sys

    d = tmp_path / "suites"
    d.mkdir()
    (d / "app.yaml").write_text(
        "name: app\nmodels: ['python:targets_for_tests:shout']\n"
        "tasks:\n  - id: t\n    prompt: x\n    graders: []\n"
    )
    monkeypatch.setitem(sys.modules, "kinescope", None)
    rc = cli.main(["run", "--suites", str(d), "--config", str(tmp_path / "none.yaml"),
                   "--out", str(tmp_path / "out"), "--record", str(tmp_path / "app.zip")])
    assert rc == 2
    assert "gatecheck[record]" in capsys.readouterr().out


def test_suite_files_are_read_as_utf8(tmp_path):
    (tmp_path / "app.yaml").write_bytes(
        "name: app\ntasks:\n  - id: t\n    prompt: Où est Zürich ?\n    graders: []\n"
        .encode("utf-8")
    )
    (suite,) = load_suites(tmp_path)
    assert suite.tasks[0].prompt == "Où est Zürich ?"
