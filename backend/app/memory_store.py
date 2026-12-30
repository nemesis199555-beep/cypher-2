"""Encrypted, owner-scoped persistent memory storage for CYPHER."""
from __future__ import annotations

import base64
import hashlib
import math
import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class MemoryConfigurationError(RuntimeError):
    """Memory encryption is not configured correctly."""


@dataclass(frozen=True)
class MemoryRecord:
    memory_id: str
    content: str
    tags: tuple[str, ...]
    created_at: str
    expires_at: str | None


class EncryptedMemoryStore:
    """SQLite persistence with AES-256-GCM encryption and strict owner scoping.

    The encryption key must be a URL-safe base64-encoded 32-byte value supplied
    through CYPHER_MEMORY_KEY. It is never generated or persisted by this class.
    """

    MAX_CONTENT_CHARS = 16_000
    MAX_TAGS = 20
    MAX_SCAN_ROWS = 5_000

    def __init__(self, database_path: str, *, key_env: str = "CYPHER_MEMORY_KEY") -> None:
        key_text = os.getenv(key_env, "")
        try:
            key = base64.urlsafe_b64decode(key_text.encode("ascii"))
        except (ValueError, UnicodeEncodeError):
            raise MemoryConfigurationError(
                f"{key_env} must be a URL-safe base64-encoded 32-byte key."
            ) from None
        if len(key) != 32:
            raise MemoryConfigurationError(
                f"{key_env} must be a URL-safe base64-encoded 32-byte key."
            )
        self._cipher = AESGCM(key)
        self._database_path = database_path

    def initialize(self) -> None:
        self._ensure_parent()
        with self._connect() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    memory_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT,
                    nonce BLOB NOT NULL,
                    ciphertext BLOB NOT NULL
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_owner_created "
                "ON memories(owner_id, created_at)"
            )

    def add(
        self,
        owner_id: str,
        content: str,
        *,
        tags: Iterable[str] = (),
        expires_at: datetime | None = None,
    ) -> MemoryRecord:
        self._validate_owner(owner_id)
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Memory content must be a non-empty string.")
        if len(content) > self.MAX_CONTENT_CHARS:
            raise ValueError("Memory content exceeds the size limit.")

        normalized_tags = self._normalize_tags(tags)
        now = datetime.now(timezone.utc).isoformat()
        expiry = self._format_expiry(expires_at)
        if expiry and expiry <= now:
            raise ValueError("expires_at must be in the future.")

        memory_id = uuid4().hex
        plaintext = json.dumps(
            {"content": content, "tags": normalized_tags},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        nonce = os.urandom(12)
        ciphertext = self._cipher.encrypt(
            nonce, plaintext, self._aad(owner_id, memory_id)
        )

        self.initialize()
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO memories
                    (memory_id, owner_id, created_at, expires_at, nonce, ciphertext)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (memory_id, owner_id, now, expiry, nonce, ciphertext),
            )
        return MemoryRecord(memory_id, content, tuple(normalized_tags), now, expiry)

    def get(self, owner_id: str, memory_id: str) -> MemoryRecord | None:
        self._validate_owner(owner_id)
        with self._connect() as db:
            row = db.execute(
                """
                SELECT memory_id, owner_id, created_at, expires_at, nonce, ciphertext
                FROM memories
                WHERE owner_id = ? AND memory_id = ?
                """,
                (owner_id, memory_id),
            ).fetchone()
        if row is None or self._is_expired(row[3]):
            return None
        return self._decrypt_row(row)

    def search(
        self,
        owner_id: str,
        *,
        query: str = "",
        tags: Iterable[str] = (),
        limit: int = 50,
    ) -> tuple[MemoryRecord, ...]:
        self._validate_owner(owner_id)
        if not isinstance(query, str):
            raise ValueError("query must be a string.")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        required_tags = set(self._normalize_tags(tags))
        needle = query.casefold().strip()

        with self._connect() as db:
            rows = db.execute(
                """
                SELECT memory_id, owner_id, created_at, expires_at, nonce, ciphertext
                FROM memories
                WHERE owner_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (owner_id, self.MAX_SCAN_ROWS),
            ).fetchall()

        matches: list[MemoryRecord] = []
        now = datetime.now(timezone.utc).isoformat()
        for row in rows:
            if row[3] and row[3] <= now:
                continue
            record = self._decrypt_row(row)
            if needle and needle not in record.content.casefold():
                continue
            if required_tags and not required_tags.issubset(record.tags):
                continue
            matches.append(record)
            if len(matches) >= limit:
                break
        return tuple(matches)

    def search_relevant(
        self,
        owner_id: str,
        *,
        query: str,
        limit: int = 5,
    ) -> tuple[MemoryRecord, ...]:
        """Rank owner memories by lexical relevance, tags, and recency.

        Broad prompts with no discriminative terms fall back to recent memories
        so general project context remains available.
        """
        self._validate_owner(owner_id)
        if not isinstance(query, str):
            raise ValueError("query must be a string.")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")

        stop_words = {
            "the", "a", "an", "and", "or", "to", "of", "in", "on", "for",
            "with", "is", "are", "was", "were", "be", "it", "this", "that",
            "i", "me", "my", "you", "your", "we", "our", "please", "help",
            "can", "could", "would", "should", "want", "need", "about", "plan", "planning",
            "what", "how", "when", "where", "why", "who", "which",
            "سلام", "لطفا", "لطفاً", "میخواهم", "می‌خواهم", "میخوام",
            "می‌خوام", "برای", "از", "به", "در", "با", "را", "این", "آن",
            "من", "تو", "شما", "ما", "یک", "چی", "چطور", "چگونه", "چه",
            "کمک", "بده", "کن", "کنید", "میشه", "میشود", "است", "هست",
        }

        def terms(value: str) -> set[str]:
            import re
            return {
                token.casefold()
                for token in re.findall(r"[^\W_]+", value, flags=re.UNICODE)
                if len(token) > 1 and token.casefold() not in stop_words
            }

        query_terms = terms(query)
        records = self.search(owner_id, limit=100)
        if not query_terms:
            return records[:limit]

        def vectorize(value: str) -> dict[int, float]:
            # Deterministic signed feature hashing over multilingual character
            # n-grams. This is lightweight fuzzy matching, not a learned embedding.
            vector: dict[int, float] = {}
            normalized = " ".join(terms(value))
            for token in normalized.split():
                padded = "^" + token + "$"
                features = [token]
                features.extend(padded[i:i + 3] for i in range(max(0, len(padded) - 2)))
                for feature in features:
                    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=4).digest()
                    index = int.from_bytes(digest[:2], "big") % 512
                    sign = 1.0 if digest[2] & 1 else -1.0
                    vector[index] = vector.get(index, 0.0) + sign
            norm = math.sqrt(sum(value * value for value in vector.values()))
            if norm:
                for index in vector:
                    vector[index] /= norm
            return vector

        query_vector = vectorize(query)

        def cosine(left: dict[int, float], right: dict[int, float]) -> float:
            if len(left) > len(right):
                left, right = right, left
            return sum(value * right.get(index, 0.0) for index, value in left.items())

        scored = []
        for record in records:
            content_terms = terms(record.content)
            tag_terms = terms(" ".join(record.tags))
            overlap = query_terms & content_terms
            tag_overlap = query_terms & tag_terms
            similarity = cosine(query_vector, vectorize(record.content + " " + " ".join(record.tags)))
            lexical_score = (
                (len(overlap) / max(1, len(query_terms)))
                + 0.45 * (len(tag_overlap) / max(1, len(query_terms)))
            )
            # Require a modest minimum signal to avoid returning unrelated notes.
            if not overlap and not tag_overlap and similarity < 0.12:
                continue
            score = lexical_score + 0.65 * similarity
            if query.casefold().strip() and query.casefold().strip() in record.content.casefold():
                score += 1.0
            scored.append((score, record.created_at, record))

        if not scored:
            return ()
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return tuple(item[2] for item in scored[:limit])

    def search_related(
        self,
        owner_id: str,
        *,
        query: str,
        seed_limit: int = 3,
        related_limit: int = 3,
    ) -> tuple[dict, ...]:
        """Expand relevant memories through shared tags and topic terms.

        Relationships are derived at read time; no memory is changed and no
        relationship is persisted. Every scan remains owner-scoped.
        """
        self._validate_owner(owner_id)
        if not isinstance(query, str):
            raise ValueError("query must be a string.")
        if not 1 <= seed_limit <= 10 or not 1 <= related_limit <= 10:
            raise ValueError("seed_limit and related_limit must be between 1 and 10.")

        seeds = self.search_relevant(owner_id, query=query, limit=seed_limit)
        if not seeds or related_limit == 0:
            return ()

        stop_words = {
            "the", "and", "for", "with", "from", "that", "this", "about",
            "into", "your", "you", "are", "was", "were", "have", "has",
            "من", "تو", "ما", "شما", "این", "آن", "برای", "از", "به",
            "در", "با", "را", "یک", "است", "هست", "می", "شود", "کرد",
        }

        def topic_terms(value: str) -> set[str]:
            import re
            return {
                token.casefold()
                for token in re.findall(r"[^\W_]+", value, flags=re.UNICODE)
                if len(token) > 2 and token.casefold() not in stop_words
            }

        seed_ids = {item.memory_id for item in seeds}
        all_records = self.search(owner_id, limit=100)
        candidates = []
        for record in all_records:
            if record.memory_id in seed_ids:
                continue
            record_terms = topic_terms(record.content)
            record_tags = set(record.tags)
            best = None
            for seed in seeds:
                shared_terms = topic_terms(seed.content) & record_terms
                shared_tags = set(seed.tags) & record_tags
                # Require a meaningful topical overlap or an explicit shared tag.
                if not shared_tags and len(shared_terms) < 2:
                    continue
                term_score = min(1.0, len(shared_terms) / 5.0)
                tag_score = min(1.0, len(shared_tags) / 2.0)
                score = round(0.55 * tag_score + 0.45 * term_score, 3)
                if best is None or score > best["score"]:
                    reasons = []
                    if shared_tags:
                        reasons.append("shared_tags")
                    if shared_terms:
                        reasons.append("shared_topics")
                    best = {
                        "record": record,
                        "related_to": seed.memory_id,
                        "relation": "related_context",
                        "score": score,
                        "reasons": reasons,
                        "shared_tags": sorted(shared_tags)[:5],
                        "shared_topics": sorted(shared_terms)[:8],
                    }
            if best is not None:
                candidates.append(best)

        candidates.sort(
            key=lambda item: (item["score"], item["record"].created_at),
            reverse=True,
        )
        return tuple(candidates[:related_limit])

    def lifecycle_candidates(
        self,
        owner_id: str,
        *,
        stale_after_days: int = 180,
        expiring_within_days: int = 30,
        limit: int = 30,
    ) -> tuple[dict, ...]:
        """Suggest stale or soon-to-expire memories; never mutate stored data."""
        self._validate_owner(owner_id)
        if not 1 <= stale_after_days <= 3650:
            raise ValueError("stale_after_days must be between 1 and 3650.")
        if not 1 <= expiring_within_days <= 3650:
            raise ValueError("expiring_within_days must be between 1 and 3650.")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")

        now = datetime.now(timezone.utc)
        stale_before = now.timestamp() - stale_after_days * 86400
        expiring_before = now.timestamp() + expiring_within_days * 86400
        candidates = []
        for record in self.search(owner_id, limit=100):
            try:
                created = datetime.fromisoformat(record.created_at.replace("Z", "+00:00"))
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                created = created.astimezone(timezone.utc)
                expires = (
                    datetime.fromisoformat(record.expires_at.replace("Z", "+00:00"))
                    if record.expires_at else None
                )
                if expires and expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)
                if expires:
                    expires = expires.astimezone(timezone.utc)
            except (TypeError, ValueError):
                continue

            if expires and now < expires <= datetime.fromtimestamp(expiring_before, timezone.utc):
                candidates.append({
                    "reason": "expiring_soon",
                    "days_remaining": max(0, (expires - now).days),
                    "record": record,
                })
            elif created.timestamp() <= stale_before:
                candidates.append({
                    "reason": "possibly_stale",
                    "age_days": max(0, (now - created).days),
                    "record": record,
                })

        candidates.sort(
            key=lambda item: (
                0 if item["reason"] == "expiring_soon" else 1,
                item.get("days_remaining", -item.get("age_days", 0)),
            )
        )
        return tuple(candidates[:limit])

    def review_candidates(
        self,
        owner_id: str,
        *,
        limit: int = 20,
    ) -> tuple[dict, ...]:
        """Suggest possible duplicates or conflicts; never mutate stored memories."""
        self._validate_owner(owner_id)
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")

        records = self.search(owner_id, limit=100)
        stop_words = {
            "the", "a", "an", "and", "or", "to", "of", "in", "on", "for",
            "with", "is", "are", "was", "were", "be", "it", "this", "that",
            "من", "تو", "ما", "شما", "این", "آن", "برای", "از", "به", "در",
            "با", "را", "یک", "است", "هست", "می", "شود", "کرد",
        }
        negations = {"not", "no", "never", "without", "نمی", "نیست", "نبود", "ندارد", "نکن", "نه"}

        def tokens(record: MemoryRecord) -> tuple[set[str], bool]:
            import re
            raw = {
                token.casefold()
                for token in re.findall(r"[^\W_]+", record.content, flags=re.UNICODE)
                if len(token) > 1
            }
            return raw - stop_words - negations, bool(raw & negations)

        analyzed = [tokens(record) for record in records]
        token_sets = [item[0] for item in analyzed]
        suggestions = []
        for left_index, left in enumerate(records):
            left_terms = token_sets[left_index]
            if len(left_terms) < 2:
                continue
            left_tags = set(left.tags)
            left_negative = analyzed[left_index][1]
            for right_index in range(left_index + 1, len(records)):
                right = records[right_index]
                right_terms = token_sets[right_index]
                if len(right_terms) < 2:
                    continue
                union = left_terms | right_terms
                overlap = left_terms & right_terms
                similarity = len(overlap) / max(1, len(union))
                tag_similarity = len(left_tags & set(right.tags)) / max(
                    1, len(left_tags | set(right.tags))
                )
                score = min(1.0, 0.85 * similarity + 0.15 * tag_similarity)
                right_negative = analyzed[right_index][1]
                if similarity >= 0.80 and left_negative != right_negative:
                    relation = "possible_conflict"
                elif similarity >= 0.72:
                    relation = "possible_duplicate"
                else:
                    continue
                suggestions.append({
                    "relation": relation,
                    "similarity": round(score, 3),
                    "left": left,
                    "right": right,
                })
        suggestions.sort(
            key=lambda item: (item["similarity"], item["left"].created_at),
            reverse=True,
        )
        return tuple(suggestions[:limit])

    def update(
        self,
        owner_id: str,
        memory_id: str,
        content: str,
        *,
        tags: Iterable[str] = (),
    ) -> MemoryRecord | None:
        """Replace an owner's memory while preserving its identity and expiry."""
        self._validate_owner(owner_id)
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Memory content must be a non-empty string.")
        if len(content) > self.MAX_CONTENT_CHARS:
            raise ValueError("Memory content exceeds the size limit.")
        normalized_tags = self._normalize_tags(tags)
        with self._connect() as db:
            row = db.execute(
                """
                SELECT memory_id, owner_id, created_at, expires_at, nonce, ciphertext
                FROM memories WHERE owner_id = ? AND memory_id = ?
                """,
                (owner_id, memory_id),
            ).fetchone()
            if row is None or self._is_expired(row[3]):
                return None
            plaintext = json.dumps(
                {"content": content, "tags": normalized_tags},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            nonce = os.urandom(12)
            ciphertext = self._cipher.encrypt(
                nonce, plaintext, self._aad(owner_id, memory_id)
            )
            db.execute(
                "UPDATE memories SET nonce = ?, ciphertext = ? "
                "WHERE owner_id = ? AND memory_id = ?",
                (nonce, ciphertext, owner_id, memory_id),
            )
        return MemoryRecord(
            memory_id, content, tuple(normalized_tags), row[2], row[3]
        )

    def delete(self, owner_id: str, memory_id: str) -> bool:
        self._validate_owner(owner_id)
        with self._connect() as db:
            cursor = db.execute(
                "DELETE FROM memories WHERE owner_id = ? AND memory_id = ?",
                (owner_id, memory_id),
            )
        return cursor.rowcount > 0

    def prune_expired(self) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            cursor = db.execute(
                "DELETE FROM memories WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (now,),
            )
        return cursor.rowcount

    def _decrypt_row(self, row: tuple) -> MemoryRecord:
        memory_id, owner_id, created_at, expires_at, nonce, ciphertext = row
        try:
            plaintext = self._cipher.decrypt(
                nonce, ciphertext, self._aad(owner_id, memory_id)
            )
            payload = json.loads(plaintext.decode("utf-8"))
            content = payload["content"]
            tags = payload["tags"]
        except Exception:
            # Do not expose ciphertext, keys, or decrypted payload in exceptions.
            raise MemoryConfigurationError(
                "Memory authentication failed; check the encryption key and stored data."
            ) from None
        if not isinstance(content, str) or not isinstance(tags, list):
            raise MemoryConfigurationError("Stored memory payload is invalid.")
        return MemoryRecord(
            memory_id, content, tuple(tags), created_at, expires_at
        )

    @staticmethod
    def _aad(owner_id: str, memory_id: str) -> bytes:
        return f"cypher-memory:v1:{owner_id}:{memory_id}".encode("utf-8")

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
    def _normalize_tags(cls, tags: Iterable[str]) -> list[str]:
        values = list(tags)
        if len(values) > cls.MAX_TAGS:
            raise ValueError("Too many memory tags.")
        normalized = []
        for tag in values:
            if not isinstance(tag, str) or not tag or tag.strip() != tag or len(tag) > 48:
                raise ValueError("Memory tags must be non-empty strings up to 48 characters.")
            normalized.append(tag.casefold())
        if len(set(normalized)) != len(normalized):
            raise ValueError("Memory tags must be unique.")
        return normalized

    @staticmethod
    def _format_expiry(value: datetime | None) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("expires_at must be timezone-aware.")
        return value.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _is_expired(value: str | None) -> bool:
        return bool(value and value <= datetime.now(timezone.utc).isoformat())

    def _ensure_parent(self) -> None:
        if self._database_path != ":memory:":
            Path(self._database_path).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True
            )

    def _connect(self) -> sqlite3.Connection:
        self._ensure_parent()
        connection = sqlite3.connect(self._database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection
