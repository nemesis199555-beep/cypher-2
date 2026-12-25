# CYPHER

CYPHER is a personal AI assistant project owned and directed by its maintainer. Its architecture is intended to remain provider-agnostic and extensible.

## Current backend capabilities

- Account registration and login.
- Argon2id password hashing and short-lived JWT access tokens.
- Authenticated current-user endpoint.
- Provider-agnostic model router with capability matching, priority, fallback, and redacted audit events.
- OpenAI Chat Completions-compatible HTTP adapter. It can connect to compatible providers when configured; no external model is active until the owner supplies credentials and registers it.
- Dependency-aware task planner with cycle detection and partial-failure handling.
- Agent tool runtime with explicit capability grants, approval gates, and an audit log.
- Orchestrator that validates strict JSON plans from a model and dispatches only pre-registered tools.
- AES-256-GCM encrypted, owner-scoped persistent memory with search, expiry metadata, and deletion.
- Authenticated memory API:
  - `POST /v1/memory` — save a memory.
  - `GET /v1/memory` — search memories using `query`, `tags`, and `limit`.
  - `GET /v1/memory/{memory_id}` — retrieve one memory owned by the authenticated account.
  - `DELETE /v1/memory/{memory_id}` — delete one memory owned by the authenticated account.
- Automated GitHub Actions test workflow.

## Local development

Python 3.11+ is recommended.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Set a unique `JWT_SECRET` of at least 32 characters.

Generate the memory encryption key using:

```bash
python -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

Put the result in `CYPHER_MEMORY_KEY`. Back it up securely. If this key is lost, encrypted memories cannot be recovered. Never commit either secret or send it in chat.

Run the API:

```bash
uvicorn backend.app.main:app --reload
```

API documentation: `http://127.0.0.1:8000/docs`

Run tests:

```bash
python -m pytest -q
```

## Model provider integration

`OpenAICompatibleAdapter` accepts an HTTPS base URL, a model name, and the name of an environment variable containing the provider API key. The key itself is read at request time and is not stored in the repository.

`ModelRouter` supports multiple registered adapters and falls back to the next eligible model when one fails. Provider registration and deployment-specific secrets still need to be configured by the deployment owner. A compatible endpoint is not automatically equivalent to a provider's full native API.

## Current limitations

This repository is an early backend foundation, not a finished Android assistant. It does not yet include:
- An Android application or user interface.
- A production deployment or always-on worker.
- A live model provider configured with real credentials.
- A production tool catalog, research integrations, or scheduled autonomous jobs.
- A persistent orchestration/job queue or cross-process runtime state.
- Key rotation and a managed backup/recovery workflow for encrypted memory.

The owner controls the product direction. Each module must be configured, reviewed, and tested before production deployment.

## Licensing

No open-source license has been selected. All rights not expressly granted remain with the respective rights holder.
