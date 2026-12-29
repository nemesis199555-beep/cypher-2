"""Unit tests for CYPHER authentication primitives."""
import pytest
import jwt

from backend.app.auth import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from backend.app.config import Settings


@pytest.fixture
def settings():
    return Settings(
        jwt_secret="test-only-secret-that-is-long-enough-123456",
        jwt_issuer="cypher-test",
        jwt_audience="cypher-test-client",
        access_token_minutes=20,
        database_path=":memory:",
    )


def test_password_hash_is_not_plaintext():
    hashed = hash_password("a-strong-password-123")
    assert hashed != "a-strong-password-123"
    assert verify_password(hashed, "a-strong-password-123")
    assert not verify_password(hashed, "wrong-password-123")


def test_password_policy_rejects_short_password():
    with pytest.raises(ValueError):
        hash_password("short")


def test_token_contains_expected_subject(settings):
    token = create_access_token("user-123", settings)
    claims = decode_access_token(token, settings)
    assert claims["sub"] == "user-123"
    assert claims["iss"] == "cypher-test"
    assert claims["aud"] == "cypher-test-client"


def test_token_rejects_wrong_secret(settings):
    token = create_access_token("user-123", settings)
    wrong = Settings(
        jwt_secret="a-different-test-secret-that-is-long-12345",
        jwt_issuer=settings.jwt_issuer,
        jwt_audience=settings.jwt_audience,
        access_token_minutes=20,
        database_path=":memory:",
    )
    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(token, wrong)


def test_previous_signing_key_accepts_existing_token_during_rotation(settings):
    old_token = create_access_token("user-123", settings)
    rotated = Settings(
        jwt_secret="new-active-signing-secret-long-enough-987654",
        jwt_issuer=settings.jwt_issuer,
        jwt_audience=settings.jwt_audience,
        access_token_minutes=20,
        database_path=":memory:",
        jwt_previous_secrets=(settings.jwt_secret,),
    )

    assert decode_access_token(old_token, rotated)["sub"] == "user-123"


def test_new_tokens_always_use_active_signing_key(settings):
    rotated = Settings(
        jwt_secret="new-active-signing-secret-long-enough-987654",
        jwt_issuer=settings.jwt_issuer,
        jwt_audience=settings.jwt_audience,
        access_token_minutes=20,
        database_path=":memory:",
        jwt_previous_secrets=(settings.jwt_secret,),
    )
    token = create_access_token("user-123", rotated)

    assert decode_access_token(token, rotated)["sub"] == "user-123"
    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(token, settings)


def test_previous_key_removal_revokes_tokens_signed_by_old_key(settings):
    old_token = create_access_token("user-123", settings)
    rotated_without_grace = Settings(
        jwt_secret="new-active-signing-secret-long-enough-987654",
        jwt_issuer=settings.jwt_issuer,
        jwt_audience=settings.jwt_audience,
        access_token_minutes=20,
        database_path=":memory:",
    )

    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(old_token, rotated_without_grace)
