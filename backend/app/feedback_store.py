"""Encrypted, owner-scoped feedback about assistant responses."""
from __future__ import annotations

import base64
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class FeedbackStoreError(RuntimeError):
    """Feedback cannot be safely read or written."""


class EncryptedFeedbackStore:
    """Persist feedback metadata and encrypt optional free-text notes."""

    CATEGORIES = {"accuracy", "clarity", "detail", "tone", "relevance", "other"}

    def __init__(self, database_path: str, *, key_env: str = "CYPHER_MEMORY_KEY") -> None:
        key_text = os.getenv(key_env, "")
        try:
            key = base64.urlsafe_b64decode(key_text.encode("ascii"))
        except (ValueError, UnicodeEncodeError):
            raise FeedbackStoreError("Feedback encryption key is invalid.") from None
        if len(key) != 32:
            raise FeedbackStoreError("Feedback encryption key is invalid.")
        self._cipher = AESGCM(key)
        self.database_path = database_path

    def initialize(self) -> None:
        with self._connection() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS response_feedback (
                    feedback_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    response_hash TEXT NOT NULL,
                    rating TEXT NOT NULL CHECK(rating IN ('up','down')),
                    category TEXT,
                    nonce BLOB NOT NULL,
                    ciphertext BLOB NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(owner_id, conversation_id, response_hash)
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_feedback_owner_created ON response_feedback(owner_id, created_at)")

    def record(self, owner_id: str, conversation_id: str, response_hash: str,
               rating: str, category: str | None = None, note: str = "") -> dict:
        self._validate_owner(owner_id)
        if not isinstance(conversation_id, str) or not conversation_id or len(conversation_id) > 64:
            raise ValueError("Invalid conversation identifier.")
        if not isinstance(response_hash, str) or len(response_hash) != 64 or any(c not in "0123456789abcdef" for c in response_hash):
            raise ValueError("Invalid response reference.")
        if rating not in {"up", "down"}:
            raise ValueError("rating must be up or down.")
        if category is not None and category not in self.CATEGORIES:
            raise ValueError("Unsupported feedback category.")
        if not isinstance(note, str) or len(note) > 1000:
            raise ValueError("Feedback note must be at most 1000 characters.")
        self.initialize()
        feedback_id = uuid4().hex
        created_at = datetime.now(timezone.utc).isoformat()
        nonce = os.urandom(12)
        aad = self._aad(owner_id, feedback_id)
        ciphertext = self._cipher.encrypt(nonce, json.dumps({"note": note.strip()}, ensure_ascii=False).encode(), aad)
        try:
            with self._connect() as db:
                db.execute(
                    "INSERT INTO response_feedback(feedback_id,owner_id,conversation_id,response_hash,rating,category,nonce,ciphertext,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (feedback_id, owner_id, conversation_id, response_hash, rating, category, nonce, ciphertext, created_at),
                )
        except sqlite3.IntegrityError:
            raise LookupError("Feedback for this response was already submitted.") from None
        return {"feedback_id": feedback_id, "rating": rating, "category": category, "created_at": created_at}

    def recent_context(self, owner_id: str, limit: int = 5) -> dict:
        self._validate_owner(owner_id)
        self.initialize()
        with self._connect() as db:
            rows = db.execute(
                "SELECT feedback_id, rating, category, nonce, ciphertext, created_at FROM response_feedback WHERE owner_id=? ORDER BY created_at DESC LIMIT ?",
                (owner_id, limit),
            ).fetchall()
            counts = db.execute(
                "SELECT rating, COUNT(*) AS count FROM response_feedback WHERE owner_id=? GROUP BY rating",
                (owner_id,),
            ).fetchall()
        items = []
        for row in rows:
            try:
                payload = json.loads(self._cipher.decrypt(row["nonce"], row["ciphertext"], self._aad(owner_id, row["feedback_id"])).decode())
            except Exception:
                raise FeedbackStoreError("Feedback authentication failed; check the encryption key and stored data.") from None
            items.append({"rating": row["rating"], "category": row["category"], "note": payload.get("note", ""), "created_at": row["created_at"]})
        return {"counts": {row["rating"]: row["count"] for row in counts}, "recent": items}

    @staticmethod
    def _aad(owner_id: str, feedback_id: str) -> bytes:
        return f"cypher-feedback:v1:{owner_id}:{feedback_id}".encode()

    @staticmethod
    def _validate_owner(owner_id: str) -> None:
        if not isinstance(owner_id, str) or not owner_id or owner_id.strip() != owner_id or len(owner_id) > 128:
            raise ValueError("A valid owner identifier is required.")

    @contextmanager
    def _connection(self):
        db = self._connect()
        try:
            with db:
                yield db
        finally:
            db.close()

    def _connect(self):
        if self.database_path != ":memory:":
            Path(self.database_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.database_path, timeout=10)
        db.row_factory = sqlite3.Row
        return db
