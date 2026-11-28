import gatecheck
from gatecheck import api
from gatecheck.types import Completion


class _Recorder:
    def __init__(self):
        self.calls = []

    def complete(self, model, messages, options=None):
        self.calls.append((model, messages, options))
        return Completion(text="ok", model=model, provider="openai")


def _install(monkeypatch):
    fake = _Recorder()
    monkeypatch.setattr(api, "get_provider", lambda name: fake if name == "openai" else None)
    return fake


def test_complete_routes_by_model_id(monkeypatch):
    fake = _install(monkeypatch)
    out = gatecheck.complete("openai:gpt-x", "be brief", "hi", temperature=0)
    assert out.text == "ok"
    assert fake.calls == [(
        "gpt-x",
        [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}],
        {"temperature": 0},
    )]


def test_complete_without_system_sends_user_only(monkeypatch):
    fake = _install(monkeypatch)
    gatecheck.complete("openai:gpt-x", None, "hi")
    assert fake.calls == [("gpt-x", [{"role": "user", "content": "hi"}], None)]


def test_top_level_exports():
    from gatecheck import Completion as C, complete, set_client  # noqa: F401

    assert C is Completion
    assert gatecheck.__version__ == "0.2.0"
