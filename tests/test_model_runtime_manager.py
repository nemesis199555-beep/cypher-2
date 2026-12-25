"""Tests for safe local model runtime discovery."""
import json
import pytest

from backend.app.model_runtime_manager import ModelRuntimeManager, RuntimeConfigurationError


class FakeResponse:
    status = 200
    def __init__(self, payload): self.payload = payload
    def __enter__(self): return self
    def __exit__(self, *_args): return False
    def read(self, size=-1): return self.payload[:size]


class FakeOpener:
    def __init__(self, response): self.response = response
    def open(self, request, timeout):
        assert request.full_url.endswith("/v1/models")
        assert timeout <= 5
        return self.response


def test_discovers_loaded_models_and_safe_metadata():
    payload = {"data": [{
        "id": "qwen-local", "owned_by": "ollama",
        "meta": {"n_ctx_train": 32768, "n_params": 800000000, "size": 500000000},
        "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
    }]}
    env = {
        "CYPHER_RUNTIME_ENDPOINTS": "OLLAMA",
        "CYPHER_RUNTIME_OLLAMA_NAME": "Ollama on this host",
        "CYPHER_RUNTIME_OLLAMA_BASE_URL": "http://127.0.0.1:11434/v1",
    }
    manager = ModelRuntimeManager(env, opener_factory=lambda: FakeOpener(FakeResponse(json.dumps(payload).encode())))
    result = manager.status()
    assert result["configured"] == 1
    assert result["healthy"] == 1
    assert result["runtimes"][0]["models"][0]["id"] == "qwen-local"
    assert result["runtimes"][0]["models"][0]["n_ctx_train"] == 32768


@pytest.mark.parametrize("url", [
    "https://127.0.0.1:11434/v1",
    "http://192.0.2.1:11434/v1",
    "http://127.0.0.1:11434/v1?x=1",
    "http://user:pass@127.0.0.1:11434/v1",
    "http://localhost:11434/v1",
    "http://localhost.evil.test:11434/v1",
])
def test_rejects_non_loopback_or_malformed_endpoints(url):
    env = {"CYPHER_RUNTIME_ENDPOINTS": "LOCAL", "CYPHER_RUNTIME_LOCAL_BASE_URL": url}
    with pytest.raises(RuntimeConfigurationError):
        ModelRuntimeManager(env).configured()


def test_accepts_ipv6_loopback_address():
    env = {
        "CYPHER_RUNTIME_ENDPOINTS": "LOCAL",
        "CYPHER_RUNTIME_LOCAL_BASE_URL": "http://[::1]:11434/v1",
    }
    assert ModelRuntimeManager(env).configured()[0]["base_url"] == "http://[::1]:11434/v1"


def test_empty_configuration_is_empty_and_never_probes_network():
    assert ModelRuntimeManager({}).status() == {"configured": 0, "healthy": 0, "runtimes": []}


def test_invalid_or_duplicate_runtime_ids_are_rejected():
    with pytest.raises(RuntimeConfigurationError):
        ModelRuntimeManager({"CYPHER_RUNTIME_ENDPOINTS": "OLLAMA,ollama"}).configured()


def test_unavailable_runtime_is_reported_without_crashing():
    class BrokenOpener:
        def open(self, *_args, **_kwargs): raise OSError("offline")
    env = {"CYPHER_RUNTIME_ENDPOINTS": "LOCAL", "CYPHER_RUNTIME_LOCAL_BASE_URL": "http://127.0.0.1:11434/v1"}
    result = ModelRuntimeManager(env, opener_factory=BrokenOpener).status()
    assert result["healthy"] == 0
    assert result["runtimes"][0]["status"] == "unavailable_or_invalid_response"
