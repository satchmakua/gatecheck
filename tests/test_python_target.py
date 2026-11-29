"""`python:module:function` targets: a suite evaluates an application, not just a model."""

import json

import pytest

import gatecheck
import targets_for_tests as targets
from gatecheck.runner import run_suites
from gatecheck.suite import load_suites
from gatecheck.types import Suite, Task

CONFIG = {"default_provider": "ollama", "model_options": {}}


@pytest.fixture(autouse=True)
def _fresh_calls():
    targets.CALLS.clear()


def _run(tasks, model, **kwargs):
    suite = Suite(name="app", tasks=tasks, models=[model])
    return run_suites([suite], CONFIG, **kwargs)


def test_python_target_runs_a_function():
    task = Task(id="t", prompt="hello", graders=[{"type": "exact", "value": "HELLO"}])
    (r,) = _run([task], "python:targets_for_tests:shout")
    assert r.output == "HELLO"
    assert r.verdict is True
    assert r.model == "python:targets_for_tests:shout"
    assert r.error is None


def test_structured_input_reaches_the_function():
    item = {"question": "refund window?", "answer": "30 days"}
    schema = {"type": "object", "required": ["days", "ok"],
              "properties": {"days": {"const": 30}, "ok": {"const": True}}}
    task = Task(id="t", prompt=json.dumps(item), input=item,
                graders=[{"type": "json_schema", "schema": schema}])
    (r,) = _run([task], "python:targets_for_tests:grade")
    assert targets.CALLS == [item]  # the function got the mapping, not its JSON text
    assert json.loads(r.output) == {"question": "refund window?", "days": 30, "ok": True}
    assert r.verdict is True
    assert json.loads(r.prompt) == item


def test_target_receives_system_when_it_asks_for_it():
    task = Task(id="t", prompt="hi", system="be terse", graders=[])
    (r,) = _run([task], "python:targets_for_tests:with_system")
    assert r.output == "be terse|hi"


def test_async_target_is_awaited():
    task = Task(id="t", prompt="hi", graders=[{"type": "exact", "value": "HI"}])
    (r,) = _run([task], "python:targets_for_tests:async_shout")
    assert r.verdict is True


def test_target_that_raises_is_one_failed_task():
    bad = Task(id="bad", prompt="x", graders=[{"type": "exact", "value": "X"}])
    results = _run([bad], "python:targets_for_tests:boom") + _run(
        [Task(id="good", prompt="x", graders=[{"type": "exact", "value": "X"}])],
        "python:targets_for_tests:shout")
    assert "the application fell over" in results[0].error
    assert results[0].verdict is False
    assert results[1].verdict is True


@pytest.mark.parametrize("model, names", [
    ("python:no_such_module_anywhere:f", "no_such_module_anywhere"),
    ("python:targets_for_tests:no_such_function", "no_such_function"),
    ("python:targets_for_tests", "module:function"),
])
def test_unknown_module_or_function_is_a_clear_error(model, names):
    (r,) = _run([Task(id="t", prompt="x", graders=[])], model)
    assert r.verdict is False
    assert names in r.error


def test_target_in_the_working_directory_is_importable(tmp_path, monkeypatch):
    (tmp_path / "my_local_app.py").write_text("def run(prompt):\n    return prompt[::-1]\n")
    monkeypatch.chdir(tmp_path)
    task = Task(id="t", prompt="abc", graders=[{"type": "exact", "value": "cba"}])
    (r,) = _run([task], "python:my_local_app:run")
    assert r.error is None
    assert r.verdict is True


def test_cache_is_bypassed_for_python_targets():
    task = Task(id="t", prompt="hello", graders=[])
    suite = Suite(name="app", tasks=[task, task], models=["python:targets_for_tests:shout"])
    results = run_suites([suite], CONFIG, cache=True)
    assert targets.CALLS == ["hello", "hello"]  # an application is never answered from cache
    assert [r.cached for r in results] == [False, False]


def test_target_can_report_its_own_cost():
    (r,) = _run([Task(id="t", prompt="x", graders=[])], "python:targets_for_tests:priced")
    assert r.output == "x"
    assert (r.prompt_tokens, r.completion_tokens) == (10, 5)
    assert r.cost_usd == 0.25


def test_complete_calls_a_python_target():
    assert gatecheck.complete("python:targets_for_tests:shout", None, "hi").text == "HI"


def test_yaml_task_with_input_loads(tmp_path):
    (tmp_path / "app.yaml").write_text(
        "name: app\n"
        "models: ['python:targets_for_tests:grade']\n"
        "tasks:\n"
        "  - id: refund\n"
        "    input: {question: 'refund window?', answer: '14 days'}\n"
        "    graders:\n"
        "      - {type: contains, any_of: ['\"days\": 14']}\n"
    )
    (suite,) = load_suites(tmp_path)
    (task,) = suite.tasks
    assert task.input == {"question": "refund window?", "answer": "14 days"}
    assert json.loads(task.prompt) == task.input
    (r,) = run_suites([suite], CONFIG)
    assert r.verdict is True


def test_a_judge_needs_its_own_model_when_the_target_is_a_function():
    """An llm_judge defaults to the model under test. A function can't judge itself."""
    task = Task(id="t", prompt="hello",
                graders=[{"type": "llm_judge", "rubric": "is it loud?", "threshold": 3}])
    (r,) = _run([task], "python:targets_for_tests:shout")
    assert r.verdict is False
    assert "judge_model" in r.error
