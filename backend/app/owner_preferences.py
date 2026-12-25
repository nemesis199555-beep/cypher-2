"""Owner-controlled, versioned learning and response preferences for CYPHER."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone


class OwnerPreferenceStore:
    """Store owner-scoped preferences without granting tools or changing access controls."""

    ALLOWED_KEYS = {
        "response_style",
        "content_preferences",
        "learning_goals",
        "preferred_language",
        "autonomy_level",
    }
    MAX_TEXT = 2000
    MAX_LIST_ITEMS = 30

    def __init__(self, database_path: str) -> None:
        if not isinstance(database_path, str) or not database_path:
            raise ValueError("A database path is required.")
        self.database_path = database_path

    def initialize(self) -> None:
        with closing(self._connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS owner_preferences (
                owner_id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
                preferences_json TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS owner_preference_history (
                owner_id TEXT NOT NULL, revision INTEGER NOT NULL,
                preferences_json TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY(owner_id, revision))""")
            db.commit()

    def get(self, owner_id: str) -> dict:
        self._validate_owner(owner_id)
        self.initialize()
        with closing(self._connect()) as db:
            row = db.execute("SELECT revision, preferences_json, updated_at FROM owner_preferences WHERE owner_id=?", (owner_id,)).fetchone()
        if row is None:
            return {"revision": 0, "preferences": {}, "updated_at": None}
        return {"revision": row["revision"], "preferences": json.loads(row["preferences_json"]), "updated_at": row["updated_at"]}

    def update(self, owner_id: str, preferences: dict, expected_revision: int | None = None) -> dict:
        self._validate_owner(owner_id)
        normalized = self._validate_preferences(preferences)
        self.initialize()
        now = datetime.now(timezone.utc).isoformat()
        encoded = json.dumps(normalized, ensure_ascii=False, sort_keys=True)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision FROM owner_preferences WHERE owner_id=?", (owner_id,)).fetchone()
            current = row["revision"] if row else 0
            if expected_revision is not None and (isinstance(expected_revision, bool) or expected_revision != current):
                raise ValueError("Preference revision conflict; reload before updating.")
            revision = current + 1
            db.execute("INSERT INTO owner_preferences(owner_id, revision, preferences_json, updated_at) VALUES(?,?,?,?) ON CONFLICT(owner_id) DO UPDATE SET revision=excluded.revision, preferences_json=excluded.preferences_json, updated_at=excluded.updated_at", (owner_id, revision, encoded, now))
            db.execute("INSERT INTO owner_preference_history(owner_id, revision, preferences_json, created_at) VALUES(?,?,?,?)", (owner_id, revision, encoded, now))
            db.commit()
        return {"revision": revision, "preferences": normalized, "updated_at": now}

    def history(self, owner_id: str, limit: int = 20) -> list[dict]:
        self._validate_owner(owner_id)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be 1 to 100.")
        self.initialize()
        with closing(self._connect()) as db:
            rows = db.execute("SELECT revision, preferences_json, created_at FROM owner_preference_history WHERE owner_id=? ORDER BY revision DESC LIMIT ?", (owner_id, limit)).fetchall()
        return [{"revision": row["revision"], "preferences": json.loads(row["preferences_json"]), "created_at": row["created_at"]} for row in rows]

    def restore(self, owner_id: str, revision: int, expected_revision: int | None = None) -> dict:
        self._validate_owner(owner_id)
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("A valid historical revision is required.")
        self.initialize()
        with closing(self._connect()) as db:
            row = db.execute("SELECT preferences_json FROM owner_preference_history WHERE owner_id=? AND revision=?", (owner_id, revision)).fetchone()
        if row is None:
            raise LookupError("That preference revision does not exist for this owner.")
        return self.update(owner_id, json.loads(row["preferences_json"]), expected_revision=expected_revision)

    @classmethod
    def _validate_preferences(cls, preferences: dict) -> dict:
        if not isinstance(preferences, dict) or set(preferences) - cls.ALLOWED_KEYS:
            raise ValueError("Preferences must be an object containing only supported owner preference keys.")
        result = {}
        for key, value in preferences.items():
            if key == "autonomy_level":
                if value not in {"guided", "balanced", "high"}:
                    raise ValueError("autonomy_level must be guided, balanced, or high.")
                result[key] = value
            elif key in {"content_preferences", "learning_goals"}:
                if not isinstance(value, list) or len(value) > cls.MAX_LIST_ITEMS or any(not isinstance(item, str) or not item.strip() or len(item) > cls.MAX_TEXT for item in value):
                    raise ValueError(f"{key} must be a list of up to {cls.MAX_LIST_ITEMS} non-empty text items.")
                result[key] = [item.strip() for item in value]
            else:
                if not isinstance(value, str) or len(value) > cls.MAX_TEXT:
                    raise ValueError(f"{key} must be text of at most {cls.MAX_TEXT} characters.")
                result[key] = value.strip()
        return result

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _validate_owner(owner_id: str) -> None:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200:
            raise ValueError("A valid owner identifier is required.")
