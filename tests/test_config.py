"""Configuration validation for staged JWT signing-key rotation."""
import pytest

from backend.app.config import load_settings


def _base_env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "active-signing-secret-that-is-long-enough-123")
    monkeypatch.delenv("JWT_PREVIOUS_SECRETS", raising=False)


def test_load_settings_accepts_multiple_previous_keys(monkeypatch):
    _base_env(monkeypatch)
    monkeypatch.setenv(
        "JWT_PREVIOUS_SECRETS",
        "old-signing-secret-that-is-long-enough-123456, older-signing-secret-that-is-long-enough-987",
    )

    settings = load_settings()

    assert settings.jwt_previous_secrets == (
        "old-signing-secret-that-is-long-enough-123456",
        "older-signing-secret-that-is-long-enough-987",
    )


def test_load_settings_rejects_short_previous_key(monkeypatch):
    _base_env(monkeypatch)
    monkeypatch.setenv("JWT_PREVIOUS_SECRETS", "too-short")

    with pytest.raises(RuntimeError, match="JWT_PREVIOUS_SECRETS"):
        load_settings()


def test_load_settings_rejects_duplicate_active_or_previous_keys(monkeypatch):
    _base_env(monkeypatch)
    monkeypatch.setenv(
        "JWT_PREVIOUS_SECRETS",
        "active-signing-secret-that-is-long-enough-123",
    )

    with pytest.raises(RuntimeError, match="duplicates"):
        load_settings()
