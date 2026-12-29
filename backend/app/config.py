"""Environment-backed configuration for CYPHER."""
from dataclasses import dataclass
import os
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    jwt_secret: str
    jwt_issuer: str
    jwt_audience: str
    access_token_minutes: int
    database_path: str
    jwt_previous_secrets: tuple[str, ...] = ()


def load_settings() -> Settings:
    secret = os.getenv("JWT_SECRET", "")
    if len(secret) < 32 or secret.startswith("REPLACE_"):
        raise RuntimeError(
            "JWT_SECRET must be set to a unique random value of at least 32 characters."
        )

    previous_secrets = tuple(
        value.strip()
        for value in os.getenv("JWT_PREVIOUS_SECRETS", "").split(",")
        if value.strip()
    )
    if any(len(value) < 32 or value.startswith("REPLACE_") for value in previous_secrets):
        raise RuntimeError(
            "Every JWT_PREVIOUS_SECRETS entry must be a unique random value of at least 32 characters."
        )
    if secret in previous_secrets or len(set(previous_secrets)) != len(previous_secrets):
        raise RuntimeError("JWT signing secrets must not contain duplicates.")

    try:
        token_minutes = int(os.getenv("ACCESS_TOKEN_MINUTES", "20"))
    except ValueError as exc:
        raise RuntimeError("ACCESS_TOKEN_MINUTES must be an integer.") from exc

    if not 5 <= token_minutes <= 60:
        raise RuntimeError("ACCESS_TOKEN_MINUTES must be between 5 and 60.")

    return Settings(
        jwt_secret=secret,
        jwt_issuer=os.getenv("JWT_ISSUER", "cypher-api"),
        jwt_audience=os.getenv("JWT_AUDIENCE", "cypher-client"),
        access_token_minutes=token_minutes,
        database_path=os.getenv("DATABASE_PATH", "./cypher.db"),
        jwt_previous_secrets=previous_secrets,
    )
