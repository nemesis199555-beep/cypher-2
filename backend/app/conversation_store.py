"""Encrypted owner-scoped short-term conversation history."""
from __future__ import annotations

import base64
import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class ConversationStoreError(RuntimeError):
    """Conversation data cannot be safely read or written."""


@dataclass(frozen=True)
class ConversationRecord:
    conversation_id: str
    owner_id: str
    messages: tuple[dict[str, str], ...]
    created_at: str
    updated_at: str


class EncryptedConversationStore:
    MAX_MESSAGES = 40
    MAX_MESSAGE_CHARS = 20_000

    def __init__(self, database_path: str, *, key_env: str = "CYPHER_MEMORY_KEY") -> None:
        key_text = os.getenv(key_env, "")
        try:
            key = base64.urlsafe_b64decode(key_text.encode("ascii"))
        except (ValueError, UnicodeEncodeError):
            raise ConversationStoreError("Conversation encryption key is invalid.") from None
        if len(key) != 32:
            raise ConversationStoreError("Conversation encryption key is invalid.")
        self._cipher = AESGCM(key)
        self._database_path = database_path

    def initialize(self) -> None:
        with self._connect() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    conversation_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    nonce BLOB NOT NULL,
                    ciphertext BLOB NOT NULL
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_conversations_owner "
                "ON conversations(owner_id, updated_at)"
            )

    def create(self, owner_id: str) -> ConversationRecord:
        self._validate_owner(owner_id)
        now = datetime.now(timezone.utc).isoformat()
        conversation_id = uuid4().hex
        messages: list[dict[str, str]] = []
        nonce, ciphertext = self._encrypt(owner_id, conversation_id, messages)
        self.initialize()
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO conversations
                    (conversation_id, owner_id, created_at, updated_at, nonce, ciphertext)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (conversation_id, owner_id, now, now, nonce, ciphertext),
            )
        return ConversationRecord(conversation_id, owner_id, (), now, now)

    def get(self, owner_id: str, conversation_id: str) -> ConversationRecord | None:
        self._validate_owner(owner_id)
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM conversations WHERE owner_id = ? AND conversation_id = ?",
                (owner_id, conversation_id),
            ).fetchone()
        return self._record(row) if row is not None else None

    def append_turn(
        self,
        owner_id: str,
        conversation_id: str,
        user_message: str,
        assistant_message: str,
    ) -> ConversationRecord:
        self._validate_owner(owner_id)
        self._validate_message(user_message)
        self._validate_message(assistant_message)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT * FROM conversations WHERE owner_id = ? AND conversation_id = ?",
                    (owner_id, conversation_id),
                ).fetchone()
                if row is None:
                    raise LookupError("Conversation not found.")
                current = self._decrypt(row["nonce"], row["ciphertext"], owner_id, conversation_id)
                current.extend(
                    [
                        {"role": "user", "content": user_message},
                        {"role": "assistant", "content": assistant_message},
                    ]
                )
                current = current[-self.MAX_MESSAGES :]
                nonce, ciphertext = self._encrypt(owner_id, conversation_id, current)
                now = datetime.now(timezone.utc).isoformat()
                db.execute(
                    """
                    UPDATE conversations SET updated_at = ?, nonce = ?, ciphertext = ?
                    WHERE owner_id = ? AND conversation_id = ?
                    """,
                    (now, nonce, ciphertext, owner_id, conversation_id),
                )
                created_at = row["created_at"]
                db.commit()
            except Exception:
                db.rollback()
                raise
        return ConversationRecord(
            conversation_id, owner_id, tuple(current), created_at, now
        )

    def delete(self, owner_id: str, conversation_id: str) -> bool:
        self._validate_owner(owner_id)
        with self._connect() as db:
            cursor = db.execute(
                "DELETE FROM conversations WHERE owner_id = ? AND conversation_id = ?",
                (owner_id, conversation_id),
            )
        return cursor.rowcount == 1

    def _record(self, row: sqlite3.Row) -> ConversationRecord:
        messages = self._decrypt(
            row["nonce"], row["ciphertext"], row["owner_id"], row["conversation_id"]
        )
        return ConversationRecord(
            row["conversation_id"],
            row["owner_id"],
            tuple(messages),
            row["created_at"],
            row["updated_at"],
        )

    def _encrypt(self, owner_id: str, conversation_id: str, messages: list[dict[str, str]]):
        nonce = os.urandom(12)
        plaintext = json.dumps(
            messages, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        ciphertext = self._cipher.encrypt(
            nonce, plaintext, self._aad(owner_id, conversation_id)
        )
        return nonce, ciphertext

    def _decrypt(self, nonce: bytes, ciphertext: bytes, owner_id: str, conversation_id: str):
        try:
            messages = json.loads(
                self._cipher.decrypt(
                    nonce, ciphertext, self._aad(owner_id, conversation_id)
                ).decode("utf-8")
            )
        except Exception:
            raise ConversationStoreError(
                "Conversation authentication failed; check the encryption key and stored data."
            ) from None
        if (
            not isinstance(messages, list)
            or len(messages) > self.MAX_MESSAGES
            or any(
                not isinstance(message, dict)
                or set(message) != {"role", "content"}
                or message["role"] not in {"user", "assistant"}
                or not isinstance(message["content"], str)
                for message in messages
            )
        ):
            raise ConversationStoreError("Stored conversation data is invalid.")
        return messages

    @staticmethod
    def _aad(owner_id: str, conversation_id: str) -> bytes:
        return f"cypher-conversation:v1:{owner_id}:{conversation_id}".encode("utf-8")

    @staticmethod
    def _validate_owner(owner_id: str) -> None:
        if (
            not isinstance(owner_id, str)
            or not owner_id
            or owner_id.strip() != owner_id
            or len(owner_id) > 128
        ):
            raise ValueError("A valid owner_id is required.")

    @classmethod
    def _validate_message(cls, message: str) -> None:
        if not isinstance(message, str) or not message.strip():
            raise ValueError("Conversation messages must be non-empty text.")
        if len(message) > cls.MAX_MESSAGE_CHARS:
            raise ValueError("Conversation message exceeds the size limit.")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if self._database_path != ":memory:":
            Path(self._database_path).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True
            )
        db = sqlite3.connect(self._database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()
