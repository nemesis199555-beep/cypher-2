# CYPHER secure first-install secrets

This procedure creates the initial JWT and memory-encryption keys on the deployment host. It does not create secrets in GitHub and does not print secret values.

1. Clone the private deployment copy of the repository onto the host.
2. Run: `python scripts/generate_secrets.py`
3. The script creates `.env.secrets` with filesystem mode 0600 and refuses to overwrite an existing file.
4. Import both values into the host's secret manager as `JWT_SECRET` and `CYPHER_MEMORY_KEY`.
5. Store an encrypted offline recovery copy in a password manager. The memory key is required to decrypt encrypted memories, conversations, and backups.
6. Keep `.env.secrets` out of Git and delete the host-side temporary file only after confirming the secret manager values are saved and readable by both API and worker.
7. Do not rotate `CYPHER_MEMORY_KEY` after data is encrypted unless a migration/re-encryption plan has been tested. Keep the same `JWT_SECRET` if existing access tokens must remain valid.

The script only creates these two foundational secrets. Provider API keys, server credentials, account credentials, and Android signing keys are separate and must be added only when their corresponding services are selected.
