"""Current Claude models reject `temperature`; older ones still take it.

The llm_judge grader always asks for temperature 0, so without this rule every
judge call to a current Claude model fails with a 400.
"""

import pytest

from gatecheck.pricing import cost_usd
from gatecheck.providers._claude import accepts_sampling
from gatecheck.providers.anthropic import AnthropicProvider
from gatecheck.providers.bedrock import BedrockProvider
from test_e2e import StubServer, _anthropic_body, _bedrock_body


@pytest.mark.parametrize("model", [
    "claude-opus-5-5", "claude-opus-5", "claude-opus-4-8", "claude-opus-4-7",
    "claude-sonnet-5-5", "claude-sonnet-5", "claude-haiku-5-5",
    "claude-fable-5-2", "claude-mythos-5-2",
    "anthropic.claude-opus-4-8", "us.anthropic.claude-sonnet-5-5",
])
def test_current_models_reject_sampling(model):
    assert accepts_sampling(model) is False


@pytest.mark.parametrize("model", [
    "claude-haiku-4-5", "claude-sonnet-4-6", "claude-opus-4-6",
    "anthropic.claude-haiku-4-5", "gpt-4o",
])
def test_older_models_accept_sampling(model):
    assert accepts_sampling(model) is True


def _anthropic_request(monkeypatch, model):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    with StubServer([(200, _anthropic_body("5"))]) as stub:
        provider = AnthropicProvider(base_url=stub.base_url)
        comp = provider.complete(model, [{"role": "user", "content": "grade"}],
                                 options={"temperature": 0})
    assert comp.text == "5"
    return stub.requests[0]["body"]


def test_anthropic_drops_temperature_for_current_models(monkeypatch):
    body = _anthropic_request(monkeypatch, "claude-haiku-5-5")
    assert "temperature" not in body
    assert body["model"] == "claude-haiku-5-5"


def test_anthropic_keeps_temperature_for_older_models(monkeypatch):
    body = _anthropic_request(monkeypatch, "claude-haiku-4-5")
    assert body["temperature"] == 0


def test_bedrock_drops_temperature_for_current_models(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    with StubServer([(200, _bedrock_body("5"))]) as stub:
        provider = BedrockProvider(base_url=stub.base_url)
        provider.complete("anthropic.claude-opus-4-8",
                          [{"role": "user", "content": "grade"}],
                          options={"temperature": 0})
    assert "temperature" not in stub.requests[0]["body"]


@pytest.mark.parametrize("model", [
    "anthropic:claude-fable-5-2", "anthropic:claude-opus-5-5",
    "anthropic:claude-sonnet-5-5", "anthropic:claude-haiku-5-5",
])
def test_current_claude_models_are_priced(model):
    assert cost_usd(model, 1_000_000, 1_000_000) > 0
