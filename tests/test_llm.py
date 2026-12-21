import asyncio
import json

import httpx
import pytest

from voiceresolve.config import Settings
from voiceresolve.contracts import Message, Session
from voiceresolve.providers.ollama import LLMError, OllamaLLM
from voiceresolve.runtime import generate_reply


MESSAGES = (Message("system", "Be concise"), Message("user", "Refund status?"))


def mock_ollama(monkeypatch, handler):
    client = httpx.AsyncClient

    def factory(**kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        return client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


def local_models():
    return httpx.Response(200, json={"models": [{"name": "qwen2.5:3b", "size": 100}]})


def test_ollama_request_and_events(monkeypatch):
    def handler(request):
        assert request.url.host == "127.0.0.1"
        if request.url.path == "/api/tags":
            return local_models()
        assert request.url.path == "/api/chat"
        assert json.loads(request.content) == {
            "model": "qwen2.5:3b", "stream": False,
            "messages": [{"role": m.role, "content": m.content} for m in MESSAGES],
            "options": {"num_predict": 256, "temperature": 0.2},
        }
        return httpx.Response(200, json={"done": True, "message": {"content": " Please provide your order ID. "}})

    mock_ollama(monkeypatch, handler)
    turn = Session().new_turn()
    events = []
    reply = asyncio.run(generate_reply(OllamaLLM(Settings()), MESSAGES, turn, events.append))
    assert reply == "Please provide your order ID."
    assert [event.name for event in events] == ["llm.started", "llm.completed"]
    assert all(event.turn == turn for event in events)
    assert events[-1].elapsed_ms >= 0


@pytest.mark.parametrize("response,match", [
    (httpx.Response(503, text="private details"), "HTTP 503"),
    (httpx.Response(302, headers={"Location": "https://example.com"}), "HTTP 302"),
    (httpx.Response(200, text="not JSON"), "invalid response"),
    (httpx.Response(200, json={"done": True, "message": {"content": " "}}), "empty reply"),
    (httpx.Response(200, json={"done": False, "message": {"content": "partial"}}), "incomplete"),
])
def test_failed_generation(monkeypatch, response, match):
    mock_ollama(monkeypatch, lambda request: local_models() if request.url.path == "/api/tags" else response)
    events = []
    with pytest.raises(LLMError, match=match):
        asyncio.run(generate_reply(OllamaLLM(Settings()), MESSAGES, Session().new_turn(), events.append))
    assert [event.name for event in events] == ["llm.started", "llm.failed"]
    assert events[-1].error_type == "LLMError"
    assert "private details" not in str(events[-1])


@pytest.mark.parametrize("error,match", [
    (httpx.ConnectError("private"), "Cannot connect"),
    (httpx.ReadTimeout("private"), "timed out"),
])
def test_transport_failure(monkeypatch, error, match):
    def handler(request):
        raise error

    mock_ollama(monkeypatch, handler)
    with pytest.raises(LLMError, match=match):
        asyncio.run(OllamaLLM(Settings()).generate(MESSAGES, Session().new_turn()))


@pytest.mark.parametrize("models", [[], [{"name": "qwen2.5:3b", "size": 100, "remote_host": "https://example.com"}]])
def test_missing_or_remote_model(monkeypatch, models):
    def handler(request):
        assert request.url.path == "/api/tags"
        return httpx.Response(200, json={"models": models})

    mock_ollama(monkeypatch, handler)
    with pytest.raises(LLMError, match="not installed locally"):
        asyncio.run(OllamaLLM(Settings()).generate(MESSAGES, Session().new_turn()))


def test_cloud_model_rejected_before_network(monkeypatch):
    def handler(request):
        pytest.fail("Cloud model must be rejected before any request")

    mock_ollama(monkeypatch, handler)
    with pytest.raises(LLMError, match="Cloud models"):
        asyncio.run(OllamaLLM(Settings(llm_model="example:cloud")).generate(MESSAGES, Session().new_turn()))


def test_fake_llm():
    class FakeLLM:
        async def generate(self, messages, turn):
            return "fake reply"

    events = []
    assert asyncio.run(generate_reply(FakeLLM(), MESSAGES, Session().new_turn(), events.append)) == "fake reply"
    assert events[-1].name == "llm.completed"
