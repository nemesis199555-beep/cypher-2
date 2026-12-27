"""Safe diagnostic behavior for OpenAI-compatible provider HTTP failures."""
from urllib.error import HTTPError

import pytest

from backend.app.model_router import ModelRequest
from backend.app.providers import openai_compatible


def test_http_error_exposes_only_status_code(monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_API_KEY", "never-print-this-secret")

    def reject_request(_request, timeout):
        assert timeout == 30.0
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
