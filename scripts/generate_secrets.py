"""Generate first-install CYPHER secrets locally on the deployment host.

Creates .env.secrets with restrictive permissions and refuses to overwrite it.
Never commit or share the generated file.
"""
from __future__ import annotations

import base64
import os
import secrets
from pathlib import Path

TARGET = Path(".env.secrets")

def main() -> None:
    if TARGET.exists():
        raise SystemExit(".env.secrets already exists; refusing to overwrite existing keys.")

    jwt_secret = secrets.token_urlsafe(48)
    memory_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(TARGET, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write("# PRIVATE CYPHER secrets. Never commit or share this file.\n")
            stream.write(f"JWT_SECRET={jwt_secret}\n")
            stream.write(f"CYPHER_MEMORY_KEY={memory_key}\n")
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        try:
            TARGET.unlink()
        except OSError:
            pass
        raise

    print("Created .env.secrets with mode 0600.")
    print("Two secrets were generated. Their values were not printed.")
    print("Store an encrypted offline copy in a password manager before deployment.")
    print("Load these values into the host's secret manager; do not upload this file to GitHub.")

if __name__ == "__main__":
    main()
