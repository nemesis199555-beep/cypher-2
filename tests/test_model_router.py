"""Tests for provider-agnostic model routing and fallback."""
import pytest

from backend.app.model_router import ModelRequest, ModelRouter, ModelSpec


def test_routes_to_highest_priority_capable_model():
    router = ModelRouter()
    router.register(ModelSpec("provider-a", "fast", frozenset({"general"}), lambda _r: "fast", 1))
    router.register(ModelSpec("provider-b", "strong", frozenset({"general"}), lambda _r: "strong", 9))

    result = router.route(ModelRequest(task="general", prompt="Explain this"))

    assert (result.provider, result.model, result.content) == ("provider-b", "strong", "strong")
    assert result.attempts[-1].status == "success"


def test_falls_back_when_preferred_provider_fails():
    router = ModelRouter()

    def unavailable(_request):
        raise ConnectionError("provider offline")

    router.register(ModelSpec("primary", "reasoner", frozenset({"reasoning"}), unavailable, 10))
    router.register(ModelSpec("backup", "reasoner", frozenset({"reasoning"}), lambda _r: "answer", 1))

    result = router.route(ModelRequest(task="reasoning", prompt="Solve"))

    assert result.provider == "backup"
    assert [attempt.status for attempt in result.attempts] == ["failed", "success"]
    assert len(router.audit_log) == 2


def test_capability_filter_and_disabled_models():
    router = ModelRouter()
    router.register(ModelSpec("provider", "coder", frozenset({"coding"}), lambda _r: "code"))
    with pytest.raises(LookupError):
        router.route(ModelRequest(task="research", prompt="Find sources"))

    router.set_enabled("provider", "coder", False)
    with pytest.raises(LookupError):
        router.route(ModelRequest(task="coding", prompt="Write code"))


def test_all_provider_failures_are_reported_without_exception_details():
    router = ModelRouter()

    def leaks_sensitive_text(_request):
        raise RuntimeError("private prompt and API key must not appear")

    router.register(ModelSpec("provider", "bad", frozenset({"general"}), leaks_sensitive_text))
    with pytest.raises(RuntimeError, match="All eligible model providers failed") as error:
        router.route(ModelRequest(task="general", prompt="Hello"))

    assert router.audit_log[0].status == "failed"
    assert router.audit_log[0].error == "RuntimeError"
    assert "private prompt" not in str(error.value)
    assert "API key" not in str(error.value)


def test_duplicate_registration_is_rejected_and_replace_is_explicit():
    router = ModelRouter()
    original = ModelSpec("provider", "model", frozenset({"general"}), lambda _r: "old")
    replacement = ModelSpec("provider", "model", frozenset({"general"}), lambda _r: "new")
    router.register(original)

    with pytest.raises(ValueError):
        router.register(replacement)

    router.replace(replacement)
    assert router.route(ModelRequest(task="general", prompt="Hi")).content == "new"


def test_invalid_requests_and_model_specs_are_rejected():
    router = ModelRouter()
    with pytest.raises(ValueError):
        router.route(ModelRequest(task="", prompt="Hello"))
    with pytest.raises(ValueError):
        router.route(ModelRequest(task="general", prompt=" "))
    with pytest.raises(ValueError):
        router.register(ModelSpec("provider", "model", frozenset(), lambda _r: "ok"))
    with pytest.raises(ValueError):
        router.register(ModelSpec("provider name", "model", frozenset({"general"}), lambda _r: "ok"))


def test_model_router_rejects_malformed_or_oversized_history():
    router = ModelRouter()
    router.register(
        ModelSpec("provider", "model", frozenset({"general"}), lambda _r: "ok")
    )
    with pytest.raises(ValueError, match="history"):
        router.route(
            ModelRequest(
                task="general",
                prompt="hello",
                history=({"role": "system", "content": "not allowed"},),
            )
        )
    with pytest.raises(ValueError, match="history"):
        router.route(
            ModelRequest(
                task="general",
                prompt="hello",
                history=tuple({"role": "user", "content": "x"} for _ in range(41)),
            )
        )


def test_provider_safe_diagnostic_code_is_preserved_without_exception_text():
    router = ModelRouter()

    class SafeProviderError(RuntimeError):
        safe_error_code = "HTTP_401"

    def unauthorized(_request):
        raise SafeProviderError("secret response body and API key must stay hidden")

    router.register(ModelSpec("groq", "test-model", frozenset({"general"}), unauthorized))
    with pytest.raises(RuntimeError, match="groq/test-model: HTTP_401") as error:
        router.route(ModelRequest(task="general", prompt="Hello"))

    assert router.audit_log[0].error == "HTTP_401"
    assert "secret response body" not in str(error.value)
    assert "API key" not in str(error.value)


def test_provider_safe_diagnostic_code_rejects_untrusted_text():
    router = ModelRouter()

    class UnsafeProviderError(RuntimeError):
        safe_error_code = "HTTP_401: secret-key"

    def unauthorized(_request):
        raise UnsafeProviderError("private response body")

    router.register(ModelSpec("groq", "test-model", frozenset({"general"}), unauthorized))
    with pytest.raises(RuntimeError, match="groq/test-model: UnsafeProviderError"):
        router.route(ModelRequest(task="general", prompt="Hello"))


def test_model_router_rejects_oversized_task():
    router = ModelRouter()
    router.register(
        ModelSpec("provider", "model", frozenset({"general"}), lambda _r: "ok")
    )
    with pytest.raises(ValueError, match="Task"):
        router.route(ModelRequest(task="x" * 101, prompt="hello"))


def test_model_router_rejects_oversized_prompt_and_system_prompt():
    router = ModelRouter()
    router.register(
        ModelSpec("provider", "model", frozenset({"general"}), lambda _r: "ok")
    )
    with pytest.raises(ValueError, match="Prompt"):
        router.route(ModelRequest(task="general", prompt="x" * 50_001))
    with pytest.raises(ValueError, match="System prompt"):
        router.route(
            ModelRequest(task="general", prompt="hello", system_prompt="x" * 10_001)
        )


def test_model_router_enforces_combined_input_budget():
    router = ModelRouter()
    router.register(
        ModelSpec("provider", "model", frozenset({"general"}), lambda _r: "ok")
    )
    history = tuple(
        {"role": "user", "content": "x" * 20_000} for _ in range(5)
    )
    with pytest.raises(ValueError, match="Combined model input"):
        router.route(
            ModelRequest(
                task="general",
                prompt="hello",
                history=history,
            )
        )


def test_model_router_rejects_non_text_system_prompt():
    router = ModelRouter()
    router.register(
        ModelSpec("provider", "model", frozenset({"general"}), lambda _r: "ok")
    )
    with pytest.raises(ValueError, match="System prompt"):
        router.route(
            ModelRequest(task="general", prompt="hello", system_prompt=None)
        )
