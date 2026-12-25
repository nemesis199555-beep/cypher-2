"""Tests for the OpenAI-compatible HTTP model adapter."""
import json
from io import BytesIO
from urllib.error import HTTPError

import pytest

from backend.app.model_router import ModelRequest
from backend.app.providers.openai_compatible import (
    OpenAICompatibleAdapter,
    ProviderConfigurationError,
)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size=-1):
        return self.payload[:size]


def test_adapter_sends_chat_request_and_parses_response(monkeypatch):
    monkeypatch.setenv("CYPHER_TEST_MODEL_KEY", "secret-test-key")
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResponse(
            json.dumps({"choices": [{"message": {"content": "hello from model"}}]}).encode()
        )

    monkeypatch.setattr("backend.app.providers.openai_compatible.urlopen", fake_urlopen)
    adapter = OpenAICompatibleAdapter(
        base_url="https://api.example.test/v1",
        model="example-model",
        api_key_env="CYPHER_TEST_MODEL_KEY",
        timeout_seconds=12,
    )

    result = adapter(
        ModelRequest(
            task="general",
            prompt="Say hello",
            system_prompt="Be concise",
            parameters={"temperature": 0.2, "ignored": "value"},
        )
    )

    assert result == "hello from model"
    assert captured["url"] == "https://api.example.test/v1/chat/completions"
    assert captured["payload"]["model"] == "example-model"
    assert captured["payload"]["messages"] == [
        {"role": "system", "content": "Be concise"},
        {"role": "user", "content": "Say hello"},
    ]
    assert captured["payload"]["temperature"] == 0.2
    assert "ignored" not in captured["payload"]
    assert captured["timeout"] == 12


def test_adapter_requires_secret_without_revealing_it(monkeypatch):
    monkeypatch.delenv("CYPHER_MISSING_MODEL_KEY", raising=False)
    adapter = OpenAICompatibleAdapter(
        base_url="https://api.example.test/v1",
        model="example-model",
        api_key_env="CYPHER_MISSING_MODEL_KEY",
    )

    with pytest.raises(ProviderConfigurationError, match="CYPHER_MISSING_MODEL_KEY"):
        adapter(ModelRequest(task="general", prompt="hello"))


@pytest.mark.parametrize(
    "base_url",
    ["http://api.example.test/v1", "not-a-url", "https://example.test/v1?token=x"],
)
def test_adapter_rejects_unsafe_or_malformed_base_urls(base_url):
    with pytest.raises(ProviderConfigurationError):
        OpenAICompatibleAdapter(
            base_url=base_url,
            model="example-model",
            api_key_env="MODEL_KEY",
        )


def test_adapter_hides_http_error_body(monkeypatch):
    monkeypatch.setenv("CYPHER_TEST_MODEL_KEY", "secret-test-key")

    def fail(_request, timeout):
        raise HTTPError(
            "https://api.example.test/v1/chat/completions",
            401,
            "Unauthorized",
            {},
            BytesIO(b"secret response body"),
        )

    monkeypatch.setattr("backend.app.providers.openai_compatible.urlopen", fail)
    adapter = OpenAICompatibleAdapter(
        base_url="https://api.example.test/v1",
        model="example-model",
        api_key_env="CYPHER_TEST_MODEL_KEY",
    )

    with pytest.raises(RuntimeError, match="HTTP 401") as error:
        adapter(ModelRequest(task="general", prompt="hello"))
    assert "secret response body" not in str(error.value)
