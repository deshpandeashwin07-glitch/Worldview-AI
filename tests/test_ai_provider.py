import httpx
import pytest

from worldview.ai import provider as prov
from worldview.ai.provider import AIUnavailable, NoneProvider, OllamaProvider, get_provider


def test_default_provider_is_none(cfg):
    p = get_provider(cfg)
    assert isinstance(p, NoneProvider)
    assert p.available()[0] is False
    with pytest.raises(AIUnavailable):
        p.generate("hello")


@pytest.mark.parametrize("url", ["https://api.openai.com", "http://10.0.0.5:11434", "https://example.com"])
def test_ollama_refuses_remote_hosts(url):
    with pytest.raises(ValueError, match="this computer"):
        OllamaProvider(url, "qwen2.5:3b")


def test_ollama_not_running_is_reported(monkeypatch):
    def boom(*a, **k):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(prov.httpx, "get", boom)
    ok, msg = OllamaProvider("http://localhost:11434", "qwen2.5:3b").available()
    assert not ok and "not reachable" in msg


def test_ollama_missing_model_is_reported(monkeypatch):
    monkeypatch.setattr(prov.httpx, "get", lambda *a, **k: httpx.Response(
        200, json={"models": [{"name": "llama3.2:1b"}]}, request=httpx.Request("GET", "http://x")))
    ok, msg = OllamaProvider("http://localhost:11434", "qwen2.5:3b").available()
    assert not ok and "ollama pull qwen2.5:3b" in msg


def test_ollama_generate_parses_response(monkeypatch):
    monkeypatch.setattr(prov.httpx, "post", lambda *a, **k: httpx.Response(
        200, json={"response": " Summary text ", "prompt_eval_count": 120, "eval_count": 50,
                   "eval_duration": 5_000_000_000}, request=httpx.Request("POST", "http://x")))
    gen = OllamaProvider("http://127.0.0.1:11434", "qwen2.5:3b").generate("prompt")
    assert gen.text == "Summary text"
    assert gen.tokens_per_second == pytest.approx(10.0)


def test_env_override_selects_ollama(cfg, monkeypatch):
    monkeypatch.setenv("WORLDVIEW_AI_PROVIDER", "ollama")
    assert isinstance(get_provider(cfg), OllamaProvider)
