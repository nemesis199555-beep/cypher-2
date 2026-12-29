"""CYPHER identity API — initial SQLite-backed implementation."""
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .auth import create_access_token, decode_access_token, hash_password, verify_password
from .api_rate_limit import ROUTE_LIMITS, consume_api_rate_limit, initialize_api_rate_limits
from .auth_rate_limit import (
    clear_account_login_failures,
    initialize_login_rate_limits,
    login_retry_after,
    record_login_failure,
)
from .config import load_settings
from .chat_api import create_chat_router
from .agent_api import create_agent_router
from .agent_jobs_api import create_agent_jobs_router
from .memory_api import create_memory_router
from .learning_api import create_learning_router
from .recovery import create_recovery_router, initialize_recovery_codes
from .worker_health import WorkerHealthStore
from .project_audit import build_project_audit

settings = load_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize persistent API state during the application lifespan."""
    initialize_database()
    initialize_api_rate_limits(settings.database_path)
    WorkerHealthStore(settings.database_path).initialize()
    yield


app = FastAPI(title="CYPHER API", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def enforce_owner_api_rate_limits(request: Request, call_next):
    """Throttle authenticated model, recovery-code, and background-job submissions."""
    rule = ROUTE_LIMITS.get((request.method.upper(), request.url.path))
    if rule is not None:
        authorization = request.headers.get("authorization", "")
        if authorization.startswith("Bearer "):
            try:
                claims = decode_access_token(authorization[7:].strip(), settings)
                owner_id = str(claims["sub"])
                retry_after = consume_api_rate_limit(
                    settings.database_path,
                    owner_id,
                    rule.bucket,
                    rule.limit,
                    rule.window_seconds,
                    settings.jwt_secret,
                )
            except (jwt.InvalidTokenError, KeyError, TypeError):
                retry_after = None
            except (sqlite3.Error, OSError, ValueError):
                return JSONResponse(
                    status_code=503,
                    content={"detail": "Request protection is temporarily unavailable."},
                    headers={"Retry-After": "30"},
                )
            if retry_after is not None:
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Too many requests. Try again later."},
                    headers={"Retry-After": str(retry_after)},
                )
    return await call_next(request)


_allowed_origins = [
    origin.strip()
    for origin in os.getenv("CYPHER_ALLOWED_ORIGINS", "").split(",")
    if origin.strip()
]
if _allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )


def connect_db() -> sqlite3.Connection:
    if settings.database_path != ":memory:":
        Path(settings.database_path).expanduser().resolve().parent.mkdir(
            parents=True, exist_ok=True
        )
    connection = sqlite3.connect(settings.database_path, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database() -> None:
    with closing(connect_db()) as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                token_version INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
        if "token_version" not in columns:
            db.execute("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0")
        db.commit()
        initialize_login_rate_limits(db)
        initialize_recovery_codes(db)


class Credentials(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=12, max_length=256)


def normalize_email(email: str) -> str:
    value = email.strip().lower()
    if value.count("@") != 1 or "." not in value.rsplit("@", 1)[-1]:
        raise HTTPException(status_code=422, detail="A valid email address is required.")
    return value


def bearer_user_id(authorization: Annotated[str | None, Header()] = None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer access token required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization[7:].strip()
    try:
        claims = decode_access_token(token, settings)
        user_id = str(claims["sub"])
        with closing(connect_db()) as db:
            user = db.execute(
                "SELECT token_version FROM users WHERE id = ?", (user_id,)
            ).fetchone()
        if user is None or int(claims.get("ver", 0)) != int(user["token_version"]):
            raise jwt.InvalidTokenError("Session has been revoked.")
        return user_id
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


app.include_router(create_recovery_router(
    current_user_dependency=bearer_user_id,
    database_path=lambda: settings.database_path,
    jwt_secret=lambda: settings.jwt_secret,
))
app.include_router(create_memory_router(
    current_user_dependency=bearer_user_id,
    database_path=lambda: settings.database_path,
))
app.include_router(create_chat_router(
    current_user_dependency=bearer_user_id,
    database_path=lambda: settings.database_path,
))
app.include_router(create_agent_router(
    current_user_dependency=bearer_user_id,
    database_path=lambda: settings.database_path,
))
app.include_router(create_agent_jobs_router(
    current_user_dependency=bearer_user_id,
    database_path=lambda: settings.database_path,
))
app.include_router(create_learning_router(
    current_user_dependency=bearer_user_id,
    database_path=lambda: settings.database_path,
))


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "cypher-api"}


@app.get("/v1/system/self-audit")
def self_audit(_user_id: Annotated[str, Depends(bearer_user_id)]) -> dict:
    """Return sanitized implementation/configuration facts for the authenticated owner."""
    return build_project_audit(database_path=settings.database_path, app=app)


@app.get("/health/worker")
def worker_health() -> dict:
    """Expose non-sensitive worker liveness and aggregate job counters."""
    return WorkerHealthStore(settings.database_path).snapshot()


@app.get("/health/ready")
def readiness() -> dict:
    """Return ready only when both the API and its background worker are alive."""
    snapshot = WorkerHealthStore(settings.database_path).snapshot()
    if snapshot.get("status") != "healthy":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "not_ready", "worker": snapshot},
        )
    return {"status": "ready", "service": "cypher-api", "worker": snapshot}


@app.post("/v1/auth/register", status_code=status.HTTP_201_CREATED)
def register(credentials: Credentials) -> dict:
    email = normalize_email(credentials.email)
    user_id = __import__("uuid").uuid4().hex
    password_hash = hash_password(credentials.password)
    created_at = datetime.now(timezone.utc).isoformat()

    try:
        with closing(connect_db()) as db:
            db.execute(
                "INSERT INTO users (id, email, password_hash, created_at, token_version) VALUES (?, ?, ?, ?, 0)",
                (user_id, email, password_hash, created_at),
            )
            db.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="An account with this email already exists.")

    return {
        "user_id": user_id,
        "email": email,
        "access_token": create_access_token(user_id, settings, 0),
        "token_type": "bearer",
        "expires_in": settings.access_token_minutes * 60,
    }


@app.post("/v1/auth/login")
def login(credentials: Credentials, request: Request) -> dict:
    email = normalize_email(credentials.email)
    client_ip = request.client.host if request.client else "unknown"
    with closing(connect_db()) as db:
        retry_after = login_retry_after(db, email, client_ip, settings.jwt_secret)
        if retry_after is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed login attempts. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )

        user = db.execute(
            "SELECT id, email, password_hash, token_version FROM users WHERE email = ?",
            (email,),
        ).fetchone()

        if user is None or not verify_password(user["password_hash"], credentials.password):
            record_login_failure(db, email, client_ip, settings.jwt_secret)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Email or password is incorrect.",
                headers={"WWW-Authenticate": "Bearer"},
            )

        clear_account_login_failures(db, email, client_ip, settings.jwt_secret)

    return {
        "user_id": user["id"],
        "email": user["email"],
        "access_token": create_access_token(user["id"], settings, user["token_version"]),
        "token_type": "bearer",
        "expires_in": settings.access_token_minutes * 60,
    }


@app.get("/v1/auth/me")
def me(user_id: Annotated[str, Depends(bearer_user_id)]) -> dict:
    with closing(connect_db()) as db:
        user = db.execute(
            "SELECT id, email, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()

    if user is None:
        raise HTTPException(status_code=404, detail="Account not found.")
    return {
        "user_id": user["id"],
        "email": user["email"],
        "created_at": user["created_at"],
    }


_FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
if _FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(_FRONTEND_DIR), html=True), name="frontend")
