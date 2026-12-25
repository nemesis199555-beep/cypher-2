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
- Deterministic self-evaluator that scores execution completeness, identifies failed/blocked steps and empty research results, and proposes the next recovery action.
- AES-256-GCM encrypted, owner-scoped persistent memory with search, expiry metadata, and deletion.
- Authenticated multi-provider chat API: `POST /v1/chat` accepts a prompt, task capability, system prompt, and bounded generation parameters; provider fallback is applied automatically. Conversation turns are encrypted at rest and owner-scoped.
- Authenticated goal-based agent API: `POST /v1/agent/run` asks a configured model to create a strict JSON plan, execute registered tools through the capability-checked runtime, and synthesize a final response grounded in tool results.
- Persistent background agent jobs: submit with `POST /v1/agent/jobs`, inspect with `GET /v1/agent/jobs` or `GET /v1/agent/jobs/{job_id}`, and cancel queued jobs with `DELETE /v1/agent/jobs/{job_id}`.
- Authenticated memory API:
  - `POST /v1/memory` — save a memory.
  - `GET /v1/memory` — search memories using `query`, `tags`, and `limit`.
  - `GET /v1/memory/{memory_id}` — retrieve one memory owned by the authenticated account.
  - `DELETE /v1/memory/{memory_id}` — delete one memory owned by the authenticated account.
- Installable Persian-language progressive web app (PWA) served from the API origin, with chat, agent, memory, and background-job screens.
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

Open `http://127.0.0.1:8000/` for the PWA. On Android Chrome, use the browser menu and choose **Install app** or **Add to Home screen**. HTTPS is required for installation outside localhost. This PWA is not yet a signed native APK.

Run the background worker in a separate process (or deploy it as a continuously running worker service):

```bash
python -m backend.app.worker_main
```

The queue uses encrypted payloads/results, owner-scoped access, worker leases, lease renewal, and bounded retries. An API process alone does not execute background jobs; at least one worker process must be running. For 24/7 operation, deploy the API and worker on an always-on host with persistent storage and process supervision.

Run tests:

```bash
python -m pytest -q
```

## Model provider integration

`OpenAICompatibleAdapter` accepts an HTTPS base URL, a model name, and the name of an environment variable containing the provider API key. The key itself is read at request time and is not stored in the repository.

`build_model_router_from_env()` registers one or more providers from the `CYPHER_MODEL_PROVIDERS` environment setting. Each provider has its own protocol (`openai-compatible`, native `anthropic`, or native `gemini`), HTTPS base URL, model name, API-key environment-variable name, capability list, and priority. The router falls back to the next eligible provider when one fails. Keep the actual API-key values in deployment secrets; never put them in `.env.example` or source control. A compatible endpoint is not automatically equivalent to a provider's full native API.

## Current limitations

This repository is an early backend foundation, not a finished Android assistant. It does not yet include:
- An Android application or user interface.
- A production deployment or always-on worker.
- A live model provider configured with real credentials.
- A production tool catalog, research integrations, or scheduled autonomous jobs.
- A persistent orchestration/job queue or cross-process runtime state.
- Key rotation and a managed backup/recovery workflow for encrypted memory.

The agent's memory tools are owner-scoped. By default, `CYPHER_AGENT_CAPABILITIES` grants only `memory.read`; add `memory.write` explicitly to permit autonomous memory creation. The current agent tool catalog contains memory search and save only. The owner controls the product direction. Each module must be configured, reviewed, and tested before production deployment.

## Licensing

No open-source license has been selected. All rights not expressly granted remain with the respective rights holder.


## Docker deployment

For a persistent API plus background worker:

```bash
cp .env.example .env
# Edit .env and set JWT_SECRET, CYPHER_MEMORY_KEY, and model provider secrets.
docker compose up -d --build
docker compose ps
docker compose logs -f api worker
```

The Compose stack runs the API and worker as separate restartable services and shares the encrypted SQLite database through the `cypher_data` volume. Put a TLS reverse proxy in front of the API before exposing it to the public internet; do not expose an unauthenticated plain-HTTP deployment directly. Keep `.env` and encryption-key backups private. Losing `CYPHER_MEMORY_KEY` makes encrypted memories, conversations, and queued job data unreadable.


## Android APK

The Android wrapper uses Capacitor and bundles the same PWA assets. To build a debug APK without a local Android Studio installation:

1. Open the repository's **Actions** tab.
2. Run **CYPHER Android APK** using **Run workflow**.
3. Download the `cypher-android-debug-apk` artifact from the completed workflow.
4. Install the debug APK on the device.
5. On first launch, enter the HTTPS address of the deployed CYPHER API in the server-address field.

For the Capacitor WebView origin, allow `https://localhost` in `CYPHER_ALLOWED_ORIGINS`. The current workflow produces an unsigned debug APK for testing, not a Play Store release. A production release still needs a private signing key and release validation.
