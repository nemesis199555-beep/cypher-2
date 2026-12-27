"""Safe diagnostic behavior for OpenAI-compatible provider HTTP failures."""
from urllib.error import HTTPError

import pytest

from backend.app.model_router import ModelRequest
from backend.app.providers import openai_compatible


def test_http_error_exposes_only_status_code(monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_API_KEY", "never-print-this-secret")

    def reject_request(_request, timeout):
        assert timeout == 30.0
        assert _request.get_header("User-agent") == "CYPHER/1.0 (OpenAI-compatible client)"
        raise HTTPError(
            "https://provider.invalid/chat/completions",
            401,
            "Unauthorized",
            hdrs=None,
            fp=None,
        )

    monkeypatch.setattr(openai_compatible, "urlopen", reject_request)
    adapter = openai_compatible.OpenAICompatibleAdapter(
        base_url="https://provider.invalid/v1",
        model="example-model",
        api_key_env="TEST_PROVIDER_API_KEY",
    )

    with pytest.raises(openai_compatible.ProviderHTTPError) as error:
        adapter(ModelRequest(task="general", prompt="hello"))

    assert error.value.safe_error_code == "HTTP_401"
    assert "never-print-this-secret" not in str(error.value)


def test_http_error_preserves_allowlisted_provider_code_without_message(monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_API_KEY", "test-only-key")
    def reject_request(_request, timeout):
        raise HTTPError(
            "https://api.groq.com/openai/v1/chat/completions",
            403,
            "Forbidden",
            hdrs=None,
            fp=__import__("io").BytesIO(
                b'{"error":{"message":"private detail","type":"permissions_error","code":"model_permission_blocked_org"}}'
            ),
        )

    monkeypatch.setattr(openai_compatible, "urlopen", reject_request)
    adapter = openai_compatible.OpenAICompatibleAdapter(
        base_url="https://api.groq.com/openai/v1",
        model="openai/gpt-oss-120b",
        api_key_env="TEST_PROVIDER_API_KEY",
    )

    with pytest.raises(openai_compatible.ProviderHTTPError) as error:
        adapter(ModelRequest(task="general", prompt="hello"))

    assert error.value.safe_error_code == "model_permission_blocked_org"
    assert "private detail" not in str(error.value)


def test_http_error_rejects_unrecognized_provider_code(monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_API_KEY", "test-only-key")
    def reject_request(_request, timeout):
        raise HTTPError(
            "https://provider.invalid/chat/completions",
            403,
            "Forbidden",
            hdrs=None,
            fp=__import__("io").BytesIO(
                b'{"error":{"message":"do not leak","code":"sensitive_arbitrary_text"}}'
            ),
        )

    monkeypatch.setattr(openai_compatible, "urlopen", reject_request)
    adapter = openai_compatible.OpenAICompatibleAdapter(
        base_url="https://provider.invalid/v1",
        model="example-model",
        api_key_env="TEST_PROVIDER_API_KEY",
    )

    with pytest.raises(openai_compatible.ProviderHTTPError) as error:
        adapter(ModelRequest(task="general", prompt="hello"))

    assert error.value.safe_error_code == "HTTP_403"
    assert "do not leak" not in str(error.value)
