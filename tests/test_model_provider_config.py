"""Tests for environment-driven multi-provider model registration."""
import json

import pytest

from backend.app.providers.openai_compatible import ProviderConfigurationError
from backend.app.model_provider_config import (
    ModelProviderConfigError,
    build_model_router_from_env,
)
from backend.app.model_router import ModelRequest


class FakeResponse:
    def __init__(self, content):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size=-1):
        return self.content[:size]


def provider_env(provider_id, *, model, key_env, priority, base_url="https://models.example.test/v1"):
    prefix = f"CYPHER_MODEL_{provider_id}_"
    return {
        prefix + "BASE_URL": base_url,
        prefix + "NAME": model,
        prefix + "API_KEY_ENV": key_env,
        prefix + "PRIORITY": str(priority),
        prefix + "CAPABILITIES": "general,planning",
    }


def test_empty_provider_configuration_returns_empty_router():
    router = build_model_router_from_env({})
    with pytest.raises(LookupError):
        router.route(ModelRequest(task="general", prompt="hello"))


def test_registers_multiple_providers_and_falls_back(monkeypatch):
    values = {"CYPHER_MODEL_PROVIDERS": "PRIMARY,BACKUP"}
    values.update(provider_env("PRIMARY", model="primary-model", key_env="MISSING_PRIMARY_KEY", priority=10))
    values.update(provider_env("BACKUP", model="backup-model", key_env="BACKUP_KEY", priority=1))
    monkeypatch.setenv("BACKUP_KEY", "test-backup-secret")

    def fake_urlopen(request, timeout):
        body = json.dumps(
            {"choices": [{"message": {"content": "backup answer"}}]}
        ).encode()
        return FakeResponse(body)

    monkeypatch.setattr(
        "backend.app.providers.openai_compatible.urlopen", fake_urlopen
    )
    router = build_model_router_from_env(values)
    result = router.route(ModelRequest(task="general", prompt="hello"))

    assert result.provider == "backup"
    assert result.model == "backup-model"
    assert result.content == "backup answer"
    assert [attempt.status for attempt in result.attempts] == ["failed", "success"]


def test_invalid_or_duplicate_provider_ids_are_rejected():
    with pytest.raises(ModelProviderConfigError):
        build_model_router_from_env({"CYPHER_MODEL_PROVIDERS": "primary, bad id"})
    with pytest.raises(ModelProviderConfigError):
        build_model_router_from_env({"CYPHER_MODEL_PROVIDERS": "PRIMARY,primary"})


def test_missing_provider_configuration_is_rejected():
    with pytest.raises(ModelProviderConfigError, match="BASE_URL and NAME are required"):
        build_model_router_from_env({"CYPHER_MODEL_PROVIDERS": "PRIMARY"})


def test_invalid_capability_and_priority_are_rejected():
    values = {"CYPHER_MODEL_PROVIDERS": "PRIMARY"}
    values.update(provider_env("PRIMARY", model="model", key_env="KEY", priority="not-an-int"))
    with pytest.raises(ModelProviderConfigError, match="PRIORITY"):
        build_model_router_from_env(values)

    values["CYPHER_MODEL_PRIMARY_PRIORITY"] = "1"
    values["CYPHER_MODEL_PRIMARY_CAPABILITIES"] = "planning,invalid capability"
    with pytest.raises(ModelProviderConfigError, match="CAPABILITIES"):
        build_model_router_from_env(values)


def test_provider_registry_supports_native_anthropic_protocol(monkeypatch):
    values = {"CYPHER_MODEL_PROVIDERS": "CLAUDE"}
    values.update(provider_env("CLAUDE", model="claude-test", key_env="CLAUDE_KEY", priority=5,
                              base_url="https://api.anthropic.com"))
    values["CYPHER_MODEL_CLAUDE_PROTOCOL"] = "anthropic"
    monkeypatch.setenv("CLAUDE_KEY", "claude-secret")

    def fake_urlopen(_request, timeout):
        return FakeResponse(
            json.dumps({"content": [{"type": "text", "text": "native Claude"}]}).encode()
        )

    monkeypatch.setattr("backend.app.providers.anthropic.urlopen", fake_urlopen)
    router = build_model_router_from_env(values)
    result = router.route(ModelRequest(task="general", prompt="hello"))

    assert result.provider == "claude"
    assert result.content == "native Claude"


def test_unknown_provider_protocol_is_rejected():
    values = {"CYPHER_MODEL_PROVIDERS": "PRIMARY"}
    values.update(provider_env("PRIMARY", model="model", key_env="KEY", priority=1))
    values["CYPHER_MODEL_PRIMARY_PROTOCOL"] = "unknown"
    with pytest.raises(ModelProviderConfigError, match="PROTOCOL"):
        build_model_router_from_env(values)


def test_local_openai_compatible_provider_works_without_cloud_api_key(monkeypatch):
    values = {"CYPHER_MODEL_PROVIDERS": "LOCAL"}
    values.update(provider_env(
        "LOCAL", model="qwen3-local", key_env="", priority=20,
        base_url="http://127.0.0.1:11434/v1",
    ))
    values["CYPHER_MODEL_LOCAL_PROTOCOL"] = "local-openai-compatible"
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["body"] = json.loads(request.data.decode())
        return FakeResponse(json.dumps({
            "choices": [{"message": {"content": "local model answer"}}]
        }).encode())

    monkeypatch.setattr(
        "backend.app.providers.openai_compatible.urlopen", fake_urlopen
    )
    router = build_model_router_from_env(values)
    result = router.route(ModelRequest(task="general", prompt="hello"))

    assert result.provider == "local"
    assert result.model == "qwen3-local"
    assert result.content == "local model answer"
    assert captured["url"] == "http://127.0.0.1:11434/v1/chat/completions"
    assert "Authorization" not in captured["headers"]
    assert captured["body"]["model"] == "qwen3-local"


def test_local_provider_rejects_plain_http_non_loopback_hosts():
    values = {"CYPHER_MODEL_PROVIDERS": "LOCAL"}
    values.update(provider_env(
        "LOCAL", model="model", key_env="", priority=1,
        base_url="http://192.0.2.10:11434/v1",
    ))
    values["CYPHER_MODEL_LOCAL_PROTOCOL"] = "local-openai-compatible"

    with pytest.raises(ProviderConfigurationError, match="HTTPS"):
        build_model_router_from_env(values)



def test_huggingface_token_does_not_enable_cloud_inference_by_default():
    router = build_model_router_from_env({"HF_TOKEN": "test-token"})
    with pytest.raises(LookupError, match="No enabled model"):
        router.route(ModelRequest(task="general", prompt="hello"))


def test_huggingface_token_and_legacy_enable_flag_never_assume_free_quota():
    router = build_model_router_from_env({
        "HF_TOKEN": "test-token",
        "CYPHER_MODEL_HUGGINGFACE_ENABLED": "true",
    })
    with pytest.raises(LookupError):
        router.route(ModelRequest(task="general", prompt="hello"))


def test_huggingface_requires_explicit_billing_acknowledgement():
    with pytest.raises(ModelProviderConfigError, match="may incur charges"):
        build_model_router_from_env({
            "CYPHER_MODEL_PROVIDERS": "HUGGINGFACE",
            "HF_TOKEN": "test-token",
        })


def test_huggingface_can_only_be_registered_after_explicit_billing_ack(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "test-token")

    def fake_urlopen(request, timeout):
        body = json.dumps(
            {"choices": [{"message": {"content": "test response"}}]}
        ).encode()
        return FakeResponse(body)

    monkeypatch.setattr(
        "backend.app.providers.openai_compatible.urlopen", fake_urlopen
    )
    router = build_model_router_from_env({
        "CYPHER_MODEL_PROVIDERS": "HUGGINGFACE",
        "CYPHER_MODEL_HUGGINGFACE_ALLOW_PAID": "true",
        "HF_TOKEN": "test-token",
    })
    result = router.route(ModelRequest(task="general", prompt="hello"))

    assert result.provider == "huggingface"
    assert result.model == "deepseek-ai/DeepSeek-V4.1-Flash-1214"
    assert result.content == "test response"



def test_sambanova_requires_explicit_free_tier_confirmation():
    with pytest.raises(ModelProviderConfigError, match="no payment method"):
        build_model_router_from_env({
            "CYPHER_MODEL_PROVIDERS": "SAMBANOVA",
            "SAMBANOVA_API_KEY": "test-key",
        })


def test_sambanova_free_tier_provider_uses_official_endpoint_and_model(monkeypatch):
    monkeypatch.setenv("SAMBANOVA_API_KEY", "test-sambanova-secret")
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["body"] = json.loads(request.data.decode())
        return FakeResponse(json.dumps({
            "choices": [{"message": {"content": "SambaNova test response"}}]
        }).encode())

    monkeypatch.setattr(
        "backend.app.providers.openai_compatible.urlopen", fake_urlopen
    )
    router = build_model_router_from_env({
        "CYPHER_MODEL_PROVIDERS": "SAMBANOVA",
        "CYPHER_MODEL_SAMBANOVA_FREE_TIER_CONFIRMED": "true",
        "SAMBANOVA_API_KEY": "test-sambanova-secret",
    })
    result = router.route(ModelRequest(task="general", prompt="hello"))

    assert result.provider == "sambanova"
    assert result.model == "gpt-oss-120b"
    assert result.content == "SambaNova test response"
    assert captured["url"] == "https://api.sambanova.ai/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer test-sambanova-secret"
    assert captured["body"]["model"] == "gpt-oss-120b"
