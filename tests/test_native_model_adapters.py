"""Tests for native Anthropic and Gemini model adapters."""
import json

import pytest

from backend.app.model_router import ModelRequest
from backend.app.providers.anthropic import AnthropicMessagesAdapter
from backend.app.providers.gemini import GeminiGenerateContentAdapter


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size=-1):
        return self.payload[:size]


def test_anthropic_adapter_uses_messages_contract(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_TEST_KEY", "anthropic-secret")
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["body"] = json.loads(request.data.decode())
        return FakeResponse(
            json.dumps(
                {"content": [{"type": "text", "text": "Claude "}, {"type": "text", "text": "answer"}]}
            ).encode()
        )

    monkeypatch.setattr("backend.app.providers.anthropic.urlopen", fake_urlopen)
    adapter = AnthropicMessagesAdapter(
        base_url="https://api.anthropic.com",
        model="claude-test",
        api_key_env="ANTHROPIC_TEST_KEY",
    )
    result = adapter(
        ModelRequest(
            task="general",
            prompt="hello",
            system_prompt="Be concise",
            parameters={"max_tokens": 123, "temperature": 0.1},
        )
    )

    assert result == "Claude answer"
    assert captured["url"] == "https://api.anthropic.com/v1/messages"
    assert captured["headers"]["X-api-key"] == "anthropic-secret"
    assert captured["body"]["max_tokens"] == 123
    assert captured["body"]["system"] == "Be concise"
    assert "temperature" not in captured["body"]


def test_gemini_adapter_uses_generate_content_contract(monkeypatch):
    monkeypatch.setenv("GEMINI_TEST_KEY", "gemini-secret")
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["body"] = json.loads(request.data.decode())
        return FakeResponse(
            json.dumps(
                {"candidates": [{"content": {"parts": [{"text": "Gemini "}, {"text": "answer"}]}}]}
            ).encode()
        )

    monkeypatch.setattr("backend.app.providers.gemini.urlopen", fake_urlopen)
    adapter = GeminiGenerateContentAdapter(
        base_url="https://generativelanguage.googleapis.com/v1beta",
        model="gemini-test",
        api_key_env="GEMINI_TEST_KEY",
    )
    result = adapter(
        ModelRequest(
            task="general",
            prompt="hello",
            system_prompt="Be concise",
            parameters={"temperature": 0.2, "top_p": 0.8, "max_tokens": 500},
        )
    )

    assert result == "Gemini answer"
    assert captured["url"].endswith("/models/gemini-test:generateContent")
    assert captured["headers"]["X-goog-api-key"] == "gemini-secret"
    assert captured["body"]["systemInstruction"]["parts"][0]["text"] == "Be concise"
    assert captured["body"]["generationConfig"] == {
        "temperature": 0.2,
        "topP": 0.8,
        "maxOutputTokens": 500,
    }


@pytest.mark.parametrize(
    "adapter_type,base_url,model",
    [
        (AnthropicMessagesAdapter, "http://api.anthropic.com", "claude"),
        (AnthropicMessagesAdapter, "https://user:pass@api.anthropic.com", "claude"),
        (GeminiGenerateContentAdapter, "http://generativelanguage.googleapis.com", "gemini"),
        (GeminiGenerateContentAdapter, "https://generativelanguage.googleapis.com", "bad/model"),
    ],
)
def test_native_adapters_reject_unsafe_configuration(adapter_type, base_url, model):
    from backend.app.providers.openai_compatible import ProviderConfigurationError

    with pytest.raises(ProviderConfigurationError):
        adapter_type(base_url=base_url, model=model, api_key_env="API_KEY")
