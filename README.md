# CYPHER

CYPHER is a personal AI assistant project designed for Android-first use, with an online-capable backend and modular tools.

## Product principles
- User-configurable assistant behavior and transparent capability boundaries.
- Broad support for legitimate research, software development, learning, and task automation.
- No false claims of unrestricted capability; safety, privacy, and applicable law remain explicit system constraints.
- Secrets stay in environment variables or a secret manager, never in source control.
- Build one module at a time: review, implement, test, fix, then proceed.

## Current implementation
**Module 1 — Identity and API security**
- Account registration and login.
- Argon2id password hashing through `argon2-cffi`.
- Short-lived signed JWT access tokens.
- Authenticated `/v1/auth/me` endpoint.
- SQLite persistence for the initial development stage.

## Run locally
Python 3.11+ is recommended.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Set a unique `JWT_SECRET` of at least 32 characters in `.env`, then run:

```bash
uvicorn backend.app.main:app --reload
```

API docs: `http://127.0.0.1:8000/docs`

Run tests:

```bash
pytest -q
```

Do not deploy the development SQLite configuration as a production service without adding managed database backups, rate limiting, TLS termination, secret rotation, monitoring, and an operational deployment configuration.
