# CYPHER


CYPHER is a personal AI assistant project owned and directed by its maintainer. Its architecture is intended to remain provider-agnostic and extensible.

## Account recovery codes

An authenticated owner can generate ten one-time recovery codes:

```http
POST /v1/auth/recovery-codes
Authorization: Bearer <access-token>
```

The plaintext codes are returned once. Store them offline in a password manager or another secure location. Generating a new set immediately invalidates every code from the previous set. The database stores only SHA-256 digests of the high-entropy random codes.

If the password is lost, submit one unused code:

```http
POST /v1/auth/recover
Content-Type: application/json

{
  "email": "owner@example.com",
  "code": "AB12CD34-EF56AB78-90CD12EF-34567890",
  "new_password": "a-new-password-with-12-chars"
}
```

A successful recovery consumes the entire set, changes the password, and increments the account token version so all existing access tokens are revoked. Sign in again with the new password, then generate and safely store a fresh set of recovery codes. Invalid attempts use the existing account/IP authentication throttling and return a generic error that does not reveal whether an email address exists.

These are offline recovery codes, not email-based password reset. CYPHER does not send email or rely on an unconfigured mail provider.

## Current backend capabilities

- Account registration and login.
- Argon2id password hashing and short-lived JWT access tokens.
- Authenticated current-user endpoint.
- Provider-agnostic model router with capability matching, priority, fallback, and redacted audit events.
- Native Anthropic Messages and Google Gemini adapters plus OpenAI-compatible cloud and owner-controlled loopback-local inference adapters. No external model is active until the owner supplies valid API credentials and provider model IDs.
- Dependency-aware task planner with cycle detection and partial-failure handling.
- Agent tool runtime with explicit capability grants, approval gates, and an audit log.
- Orchestrator that validates strict JSON plans from a model, dispatches only pre-registered tools, and synthesizes a final response grounded in tool results.
- Deterministic self-evaluator that scores execution completeness, identifies failed/blocked steps and empty research results, and proposes the next recovery action.
- Owner-scoped learning history that automatically stores minimal run-quality metrics (never prompts or model outputs), calculates overall/recent scores, identifies recurring failure categories, and surfaces deterministic improvement actions through the capability-gated `learning.summary` tool.
- Initial Evolution Engine: bounded public AI-research discovery, owner-scoped SQLite findings journal, source-backed improvement proposals, and explicit `pending_review` status. Research results are treated as untrusted data; this module does not modify or deploy application code.
- AES-256-GCM encrypted, owner-scoped persistent memory with search, expiry metadata, and deletion.
- Authenticated multi-provider chat API: `POST /v1/chat` accepts a prompt, task capability, system prompt, and bounded generation parameters; provider fallback is applied automatically. Conversation turns are encrypted at rest and owner-scoped.
- Authenticated goal-based agent API: `POST /v1/agent/run` asks a configured model to create a strict JSON plan, execute registered tools through the capability-checked runtime, and synthesize a final response grounded in tool results.
- Persistent background agent jobs: submit immediately or schedule a timezone-aware one-time run with `POST /v1/agent/jobs` (`run_at`), inspect with `GET /v1/agent/jobs` or `GET /v1/agent/jobs/{job_id}`, and cancel queued jobs with `DELETE /v1/agent/jobs/{job_id}`. Scheduled times must be within the next 365 days.
- Persistent recurring agent schedules: create with `POST /v1/agent/jobs/recurring`, list with `GET /v1/agent/jobs/recurring`, pause/resume with `PATCH /v1/agent/jobs/recurring/{schedule_id}`, and delete with `DELETE /v1/agent/jobs/recurring/{schedule_id}`. Intervals range from 60 seconds to one year; missed intervals produce one catch-up job rather than a burst. Schedule goals are encrypted at rest and dispatch is atomic with next-run advancement.
- Authenticated memory API:
  - `POST /v1/memory` — save a memory.
  - `GET /v1/memory` — search memories using `query`, `tags`, and `limit`.
  - `GET /v1/memory/{memory_id}` — retrieve one memory owned by the authenticated account.
  - `DELETE /v1/memory/{memory_id}` — delete one memory owned by the authenticated account.
- Installable Persian-language PWA served from the API origin, with chat, agent, memory, and background-job screens; a Capacitor Android wrapper and cloud debug-APK workflow are also included.
- Automated GitHub Actions test workflow.

## Local development

Python 3.11+ is recommended.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Set a unique `JWT_SECRET` of at least 32 characters. New access tokens are always signed with this active key. During a planned JWT signing-key rotation, set `JWT_PREVIOUS_SECRETS` to a comma-separated list of old random keys (each at least 32 characters) so existing short-lived tokens remain valid during the grace period. After the maximum access-token lifetime (default 20 minutes) plus clock-skew allowance, remove the old keys. Never keep previous keys indefinitely. Do not reuse the JWT signing key as the memory encryption key.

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

Open `http://127.0.0.1:8000/` for the PWA. On Android Chrome, use the browser menu and choose **Install app** or **Add to Home screen**. HTTPS is required for installation outside localhost. The Android workflow builds a debug-signed APK for device testing; a privately signed release build is not configured.

### Encrypted backup, verification, and restore

The full SQLite database (accounts, encrypted memories and conversations, jobs, checkpoints, and recurring schedules) can be snapshotted consistently and encrypted with AES-256-GCM using the existing `CYPHER_MEMORY_KEY`. The backup file contains authenticated format metadata and a SHA-256 integrity digest; it never contains the key.

Create and verify a backup:

```bash
python -m backend.app.backup create --output ./backups/cypher-$(date -u +%Y%m%dT%H%M%SZ).cypherbackup
python -m backend.app.backup verify --input ./backups/your-backup.cypherbackup
```

Restore to a new database path without overwriting an existing file:

```bash
python -m backend.app.backup restore --input ./backups/your-backup.cypherbackup --database ./recovered/cypher.db
```

To replace an existing database, stop **both API and worker first**, then explicitly add `--force`. The restore validates authenticated metadata, checksum, SQLite integrity, and the CYPHER `users` table before the atomic replacement. Keep the backup and encryption key in separate secure locations. A restore requires the original `CYPHER_MEMORY_KEY`; keep the same `JWT_SECRET` if you want existing access tokens to remain valid. The backup does not include environment secrets, provider API keys, or deployment configuration; re-enter those through the new host's secret manager. Store at least one encrypted copy off-host and periodically test a restore.

The backup command uses a consistent SQLite snapshot and limits database size to 512 MiB. It is a manual backup workflow, not yet an automatic off-site scheduler.

Run the background worker in a separate process (or deploy it as a continuously running worker service):

```bash
python -m backend.app.worker_main
```

The queue uses encrypted payloads, results, and versioned step-outcome checkpoints; owner-scoped access; worker leases and lease renewal; bounded retries; and capped exponential retry backoff. Each agent checkpoint includes the exact validated plan (including tool arguments and dependency edges) plus completed outcomes. On recovery, CYPHER validates and reuses that stored plan instead of asking a model to generate a potentially different plan. Legacy unversioned checkpoints are rejected rather than resumed against a newly generated plan; affected in-flight jobs must be resubmitted. An API process alone does not execute background jobs; at least one worker process must be running. For 24/7 operation, deploy the API and worker on an always-on host with persistent storage and process supervision.

Run tests:

```bash
python -m pytest -q
```

## Model provider integration

`OpenAICompatibleAdapter` accepts an HTTPS base URL, a model name, and the name of an environment variable containing the provider API key. The key itself is read at request time and is not stored in the repository.

For owner-controlled local inference, configure a provider with `PROTOCOL=local-openai-compatible`. This uses the same chat-completions adapter but permits unauthenticated HTTP only when the endpoint resolves to a loopback host (`localhost`, `127.0.0.1`, or `::1`). Example for a local Ollama server:

```dotenv
CYPHER_MODEL_PROVIDERS=LOCAL
CYPHER_MODEL_LOCAL_PROTOCOL=local-openai-compatible
CYPHER_MODEL_LOCAL_BASE_URL=http://127.0.0.1:11434/v1
CYPHER_MODEL_LOCAL_NAME=qwen3-local
CYPHER_MODEL_LOCAL_API_KEY_ENV=
CYPHER_MODEL_LOCAL_CAPABILITIES=general,planning,coding
CYPHER_MODEL_LOCAL_PRIORITY=100
```

For `llama.cpp`, use its loopback server URL (commonly `http://127.0.0.1:9931/v1`) and the exact model identifier accepted by that server. Keep the inference server bound to loopback; do not expose an unauthenticated local endpoint to a network. A remote self-hosted endpoint must use HTTPS and a configured API-key environment variable. CYPHER does not download, host, or train model weights automatically; the model runtime and weights must be installed on hardware controlled by the owner.

`build_model_router_from_env()` registers one or more providers from the `CYPHER_MODEL_PROVIDERS` environment setting. Each provider has its own protocol (`openai-compatible`, native `anthropic`, or native `gemini`), HTTPS base URL, model name, API-key environment-variable name, capability list, and priority. The router falls back to the next eligible provider when one fails. Keep the actual API-key values in deployment secrets; never put them in `.env.example` or source control. A compatible endpoint is not automatically equivalent to a provider's full native API.


## Local model runtime discovery

The runtime manager can inspect only endpoints explicitly listed by the owner in deployment environment variables. It performs a bounded `GET /v1/models` health/discovery request and reports loaded model identifiers plus optional context/parameter/size and modality metadata. It does not install runtimes, download weights, start or stop processes, or change provider selection.

Example for an Ollama server running on the same host as the CYPHER backend:

```dotenv
CYPHER_RUNTIME_ENDPOINTS=OLLAMA,LLAMA_CPP
CYPHER_RUNTIME_OLLAMA_NAME=Ollama
CYPHER_RUNTIME_OLLAMA_BASE_URL=http://127.0.0.1:11434/v1
CYPHER_RUNTIME_LLAMA_CPP_NAME=llama.cpp
CYPHER_RUNTIME_LLAMA_CPP_BASE_URL=http://127.0.0.1:9931/v1
CYPHER_AGENT_CAPABILITIES=memory.read,model.runtime.read
```

The `model.runtime.status` agent tool requires the explicit `model.runtime.read` capability. Runtime URLs are configuration-only (never supplied by the model or an agent goal), restricted to HTTP loopback hosts, and queried with short timeouts, redirect refusal, and a 64 KiB response limit. The `/v1/models` endpoint is supported by current Ollama and llama.cpp OpenAI-compatible servers. If CYPHER runs in a cloud container, `127.0.0.1` means that container—not the owner's Android phone or another computer. Do not expose an unauthenticated inference server to the public internet.

## API request throttling

Authenticated expensive routes use persistent, owner-scoped SQLite rate limits: chat 10 requests/minute, synchronous agent runs 5/minute, background job submissions 10/minute, and recurring schedule creation 3/minute. Exhausted buckets return HTTP 429 with `Retry-After`. Login failures retain their separate account/IP throttling. Rate-limit keys are HMAC-derived; raw owner IDs are not stored.

## Encrypted data-key rotation

`CYPHER_MEMORY_KEY` protects encrypted memories, conversations, agent-job payloads/results/checkpoints, recurring schedule payloads, feedback notes, and encrypted SQLite backups. Replacing the secret without migrating these records makes them unreadable.

The offline migration utility re-encrypts every supported encrypted database record with AES-256-GCM and preserves the existing per-record authenticated additional data (AAD). It runs a read-only preflight by default. An applying run creates and verifies a full encrypted backup with the old key first, then migrates all rows in one SQLite transaction; any authentication or schema error rolls the database transaction back.

**Do not run the applying command while the API or any worker can access the database.** Stop all writers first. Do not send either key through chat, command-line arguments, logs, or source control. Supply the new random URL-safe base64 32-byte key only through a secure environment/secret manager as `CYPHER_MEMORY_NEW_KEY`.

Read-only preflight:

```bash
python -m backend.app.memory_key_rotation --database /data/cypher.db
```

After reviewing the table counts and confirming a fresh, recoverable old-key backup exists, the offline applying command is:

```bash
python -m backend.app.memory_key_rotation \
  --database /data/cypher.db \
  --apply \
  --backup-output /data/backups/pre-key-rotation.cypherbackup
```

Only after the command reports success:
1. Change `CYPHER_MEMORY_KEY` to the new key in the deployment secret manager.
2. Remove `CYPHER_MEMORY_NEW_KEY` from the environment.
3. Restart the API and worker.
4. Verify memory, conversation, queued-job, and feedback reads; then create and verify a new backup with the new active key.
5. Keep the old key securely for as long as any pre-rotation backup must remain restorable. The migration does not rewrite existing backup files; each old backup still requires its original key.

The command does not change deployment secrets, stop services, delete old backups, or execute itself against production. A failed migration leaves the database unchanged; the verified pre-migration backup is retained for recovery.

## Automated encrypted backups

The always-on worker starts a backup scheduler alongside job processing. It creates an encrypted, authenticated SQLite snapshot immediately at worker startup and then every 24 hours by default. Each new backup is verified before retention runs. The scheduler retains the newest three verified backups by default and preserves corrupt/unreadable backup files for inspection. Files are stored with owner-only permissions in `/data/backups`, on the existing persistent Railway volume.

Configuration:
- `CYPHER_BACKUP_DIRECTORY` — backup directory (default `/data/backups`).
- `CYPHER_BACKUP_INTERVAL_SECONDS` — interval, minimum 60 seconds (default `86400`).
- `CYPHER_BACKUP_RETENTION_COUNT` — number of verified backups to retain (minimum 2; default `3`).

These are same-volume backups, not off-site disaster recovery. They protect against some database-level failures but do not protect against loss of the Railway volume/account or a regional incident. Keep a separately encrypted copy off-host and test restores periodically. No paid object-storage provider is configured.



This is an early, testable MVP foundation rather than a finished production assistant. Remaining work includes:
- A signed release APK and private signing-key management.
- A production host, domain, TLS termination, and persistent always-on deployment.
- Real model-provider credentials and valid model IDs supplied by the owner.
- More production tools and integrations; current agent tools are owner-scoped memory search/save plus optional Tavily web search.
- Off-site backup replication. Encrypted local backup, verification, restore, and scheduled local retention are implemented; off-site replication still requires a separately configured storage provider. Staged JWT signing-key rotation is supported through the active and previous-key settings. Offline, transactional migration tooling for `CYPHER_MEMORY_KEY` is implemented; the production key rotation itself remains an operator-controlled maintenance operation and has not been run.

By default, `CYPHER_AGENT_CAPABILITIES` grants only `memory.read`; add `memory.write` explicitly to permit autonomous memory creation. Add `web.search` only when `TAVILY_API_KEY` is configured and web research is wanted. The Evolution Engine tools are registered only when `TAVILY_API_KEY` is configured; explicitly grant `evolution.research`, `evolution.propose`, and/or `evolution.read` in `CYPHER_AGENT_CAPABILITIES` to enable discovery, review-only proposals, and journal access. These capabilities never authorize code changes or deployment. The owner controls the product direction. Each module must be configured, reviewed, and tested before production deployment.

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

The Compose stack runs the API and worker as separate restartable services and shares the encrypted SQLite database through the `cypher_data` volume. Put a TLS reverse proxy in front of the API before exposing it to the public internet; do not expose an unauthenticated plain-HTTP deployment directly. Keep `.env` and encryption-key backups private. Losing `CYPHER_MEMORY_KEY` makes encrypted memories, conversations, queued job data, feedback notes, and backups unreadable.


## Android APK

The Android wrapper uses Capacitor and bundles the same PWA assets. To build a debug APK without a local Android Studio installation:

1. Open the repository's **Actions** tab.
2. Run **CYPHER Android APK** using **Run workflow**.
3. Download the `cypher-android-debug-apk` artifact from the completed workflow.
4. Install the debug APK on the device.
5. On first launch, enter the HTTPS address of the deployed CYPHER API in the server-address field.

For the Capacitor WebView origin, allow `https://localhost` in `CYPHER_ALLOWED_ORIGINS`. The current workflow produces a debug-signed APK for testing, not a Play Store release. A production release still needs a private signing key and release validation.
