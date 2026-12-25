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


def test_all_provider_failures_are_reported():
    router = ModelRouter()
    router.register(ModelSpec("provider", "bad", frozenset({"general"}), lambda _r: "  "))
    with pytest.raises(RuntimeError, match="All eligible model providers failed"):
        router.route(ModelRequest(task="general", prompt="Hello"))
    assert router.audit_log[0].status == "failed"


def test_invalid_requests_and_model_specs_are_rejected():
    router = ModelRouter()
    with pytest.raises(ValueError):
        router.route(ModelRequest(task="", prompt="Hello"))
    with pytest.raises(ValueError):
        router.register(ModelSpec("provider", "model", frozenset(), lambda _r: "ok"))
