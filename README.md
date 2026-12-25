# CYPHER

CYPHER is a personal AI assistant project owned and directed by its maintainer.

## Project direction

The maintainer and the AI system developed within CYPHER determine the product's goals, behavior, capabilities, priorities, and future architecture. This repository does not prescribe a fixed personality, roadmap, or feature policy.

Design decisions should be documented transparently and remain changeable by the project owner.

## Current repository contents

The current initial backend includes:
- Account registration and login endpoints.
- Argon2id password hashing.
- Short-lived JWT access tokens.
- An authenticated current-user endpoint.
- SQLite storage for initial development.
- Initial authentication unit tests.
- A GitHub Actions workflow for automated test execution.

## Local development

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

## Project status

This is an early development repository. The presence of code or tests does not by itself mean the system is production-ready. Review, test, and configure each component before deployment.

## Licensing

No open-source license has been selected yet. All rights not expressly granted remain with the respective rights holder.
