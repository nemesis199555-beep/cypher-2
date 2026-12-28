"""Owner-scoped discovery journal for CYPHER self-improvement research."""
import hashlib, ipaddress, json, sqlite3
from contextlib import closing
from datetime import datetime, timezone
from urllib.parse import urlsplit

class EvolutionJournal:
    """Persist public research findings and review-only capability proposals."""
    def __init__(self, database_path: str) -> None:
        if not isinstance(database_path, str) or not database_path: raise ValueError("A database path is required.")
        self.database_path = database_path
    def initialize(self) -> None:
        with closing(self._connect()) as db:
            db.execute("CREATE TABLE IF NOT EXISTS evolution_findings (owner_id TEXT NOT NULL, fingerprint TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL, content TEXT NOT NULL, score REAL, created_at TEXT NOT NULL, PRIMARY KEY(owner_id, fingerprint))")
            db.execute("CREATE TABLE IF NOT EXISTS evolution_proposals (proposal_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, title TEXT NOT NULL, rationale TEXT NOT NULL, source_urls TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending_review', created_at TEXT NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_evolution_findings_owner ON evolution_findings(owner_id, created_at)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_evolution_proposals_owner ON evolution_proposals(owner_id, created_at)")
            db.execute("""CREATE TABLE IF NOT EXISTS learning_evaluations (
                run_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, status TEXT NOT NULL,
                score INTEGER NOT NULL, completed_steps INTEGER NOT NULL,
                failed_steps INTEGER NOT NULL, blocked_steps INTEGER NOT NULL,
                warning_codes TEXT NOT NULL, created_at TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_learning_evaluations_owner ON learning_evaluations(owner_id, created_at)")
            db.commit()
    def record_findings(self, owner_id: str, findings: list[dict]) -> list[dict]:
        self._validate_owner(owner_id)
        if not isinstance(findings, list) or len(findings) > 8: raise ValueError("Findings must contain at most 8 items.")
        now, saved = datetime.now(timezone.utc).isoformat(), []
        with closing(self._connect()) as db:
            for item in findings:
                if not isinstance(item, dict): continue
                title, url, body = item.get("title"), item.get("url"), item.get("content")
                if not all(isinstance(v, str) and v.strip() for v in (title, url, body)): continue
                if not self._is_public_https_url(url): continue
                title, url, body = title.strip()[:300], url.strip()[:2000], body.strip()[:3000]
                fingerprint = hashlib.sha256(url.encode("utf-8")).hexdigest()
                score = item.get("score")
                if isinstance(score, bool) or not isinstance(score, (int, float)): score = None
                db.execute("INSERT OR IGNORE INTO evolution_findings VALUES (?, ?, ?, ?, ?, ?, ?)", (owner_id, fingerprint, title, url, body, score, now))
                row = db.execute("SELECT title, url, content, score, created_at FROM evolution_findings WHERE owner_id=? AND fingerprint=?", (owner_id, fingerprint)).fetchone()
                saved.append(dict(row))
            db.commit()
        return saved
    def list_findings(self, owner_id: str, limit: int = 20) -> list[dict]:
        self._validate_owner(owner_id)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100: raise ValueError("limit must be 1 to 100.")
        with closing(self._connect()) as db:
            rows = db.execute("SELECT title, url, content, score, created_at FROM evolution_findings WHERE owner_id=? ORDER BY created_at DESC LIMIT ?", (owner_id, limit)).fetchall()
        return [dict(row) for row in rows]
    def create_proposal(self, owner_id: str, title: str, rationale: str, source_urls: list[str]) -> dict:
        self._validate_owner(owner_id)
        if not isinstance(title, str) or not title.strip() or len(title) > 200: raise ValueError("Proposal title must contain 1 to 200 characters.")
        if not isinstance(rationale, str) or not rationale.strip() or len(rationale) > 4000: raise ValueError("Proposal rationale must contain 1 to 4000 characters.")
        if not isinstance(source_urls, list) or not 1 <= len(source_urls) <= 8: raise ValueError("A proposal must cite 1 to 8 research URLs.")
        normalized = list(dict.fromkeys(url.strip() for url in source_urls if isinstance(url, str)))
        if len(normalized) != len(source_urls) or any(not self._is_public_https_url(url) for url in normalized): raise ValueError("Proposal sources must be public HTTPS URLs.")
        with closing(self._connect()) as db:
            marks = ",".join("?" for _ in normalized)
            rows = db.execute("SELECT url FROM evolution_findings WHERE owner_id=? AND url IN (" + marks + ")", [owner_id, *normalized]).fetchall()
            if {row["url"] for row in rows} != set(normalized): raise ValueError("Every proposal source must exist in this owner's research journal.")
            proposal_id, created_at = __import__("uuid").uuid4().hex, datetime.now(timezone.utc).isoformat()
            db.execute("INSERT INTO evolution_proposals (proposal_id, owner_id, title, rationale, source_urls, status, created_at) VALUES (?, ?, ?, ?, ?, 'pending_review', ?)", (proposal_id, owner_id, title.strip(), rationale.strip(), json.dumps(normalized), created_at))
            db.commit()
        return {"proposal_id": proposal_id, "title": title.strip(), "rationale": rationale.strip(), "source_urls": normalized, "status": "pending_review", "created_at": created_at}
    def list_proposals(self, owner_id: str, limit: int = 20) -> list[dict]:
        self._validate_owner(owner_id)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100: raise ValueError("limit must be 1 to 100.")
        with closing(self._connect()) as db:
            rows = db.execute("SELECT proposal_id, title, rationale, source_urls, status, created_at FROM evolution_proposals WHERE owner_id=? ORDER BY created_at DESC LIMIT ?", (owner_id, limit)).fetchall()
        result = []
        for row in rows:
            item = dict(row); item["source_urls"] = json.loads(item["source_urls"]); result.append(item)
        return result
    def record_evaluation(self, owner_id: str, *, status: str, score: int,
                         completed_steps: int, failed_steps: int, blocked_steps: int,
                         warning_codes: list[str] | None = None) -> dict:
        """Persist minimal owner-scoped metrics; never store prompts or model outputs."""
        self._validate_owner(owner_id)
        if status not in {"passed", "partial", "failed"}:
            raise ValueError("Invalid evaluation status.")
        metrics = (score, completed_steps, failed_steps, blocked_steps)
        if any(isinstance(value, bool) or not isinstance(value, int) for value in metrics):
            raise ValueError("Evaluation metrics must be integers.")
        if not 0 <= score <= 100 or any(value < 0 for value in metrics[1:]):
            raise ValueError("Evaluation metrics are outside their valid range.")
        allowed = {"step_failed", "step_blocked", "empty_research", "empty_text"}
        codes = warning_codes or []
        if not isinstance(codes, list) or len(codes) > 100 or any(code not in allowed for code in codes):
            raise ValueError("Evaluation warning codes are invalid.")
        run_id = __import__("uuid").uuid4().hex
        created_at = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db:
            db.execute("INSERT INTO learning_evaluations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (run_id, owner_id, status, score, completed_steps, failed_steps,
                        blocked_steps, json.dumps(codes), created_at))
            db.commit()
        return {"run_id": run_id, "status": status, "score": score, "created_at": created_at}

    def learning_summary(self, owner_id: str, limit: int = 30) -> dict:
        """Summarize recent outcomes and recurring failure classes for this owner only."""
        self._validate_owner(owner_id)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be 1 to 100.")
        with closing(self._connect()) as db:
            total_runs = db.execute("SELECT COUNT(*) FROM learning_evaluations WHERE owner_id=?", (owner_id,)).fetchone()[0]
            rows = db.execute("SELECT status, score, warning_codes, created_at FROM learning_evaluations WHERE owner_id=? ORDER BY created_at DESC LIMIT ?",
                              (owner_id, limit)).fetchall()
        if not rows:
            return {"total_runs": total_runs, "analyzed_runs": 0, "average_score": None, "recent_average_score": None,
                    "status_counts": {"passed": 0, "partial": 0, "failed": 0},
                    "recurring_warnings": [], "recommended_actions": [], "last_run_at": None}
        scores = [row["score"] for row in rows]
        status_counts = {key: sum(row["status"] == key for row in rows) for key in ("passed", "partial", "failed")}
        warning_counts = {}
        for row in rows:
            for code in json.loads(row["warning_codes"]):
                warning_counts[code] = warning_counts.get(code, 0) + 1
        recurring = sorted(warning_counts.items(), key=lambda item: (-item[1], item[0]))
        action_map = {
            "step_failed": "Review provider and tool error categories; add bounded retries only for transient failures.",
            "step_blocked": "Inspect dependency chains and split long plans into smaller independently verifiable steps.",
            "empty_research": "Improve research query specificity and verify search-provider configuration before synthesis.",
            "empty_text": "Require non-empty tool outputs and add a focused recovery step before final synthesis.",
        }
        actions = [action_map[code] for code, count in recurring if count >= 2]
        recent_count = min(5, len(scores))
        return {"total_runs": total_runs, "analyzed_runs": len(rows),
                "average_score": round(sum(scores) / len(scores), 2),
                "recent_average_score": round(sum(scores[:recent_count]) / recent_count, 2),
                "status_counts": status_counts,
                "recurring_warnings": [{"code": code, "count": count} for code, count in recurring],
                "recommended_actions": actions,
                "last_run_at": rows[0]["created_at"]}

    def learning_history(self, owner_id: str, limit: int = 30) -> list[dict]:
        """Return recent minimal metrics for the authenticated owner's progress view."""
        self._validate_owner(owner_id)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be 1 to 100.")
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT run_id, status, score, completed_steps, failed_steps, blocked_steps, warning_codes, created_at "
                "FROM learning_evaluations WHERE owner_id=? ORDER BY created_at DESC LIMIT ?",
                (owner_id, limit),
            ).fetchall()
        return [
            {
                "run_id": row["run_id"],
                "status": row["status"],
                "score": row["score"],
                "completed_steps": row["completed_steps"],
                "failed_steps": row["failed_steps"],
                "blocked_steps": row["blocked_steps"],
                "warning_codes": json.loads(row["warning_codes"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=10); db.row_factory = sqlite3.Row; return db
    @staticmethod
    def _validate_owner(owner_id: str) -> None:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200: raise ValueError("A valid owner identifier is required.")
    @staticmethod
    def _is_public_https_url(url: str) -> bool:
        """Accept HTTPS web URLs while rejecting local/private network targets."""
        if not isinstance(url, str) or not url or any(ord(char) < 32 for char in url):
            return False
        try:
            parsed = urlsplit(url)
            host = parsed.hostname
            if (
                parsed.scheme.lower() != "https"
                or not host
                or parsed.username is not None
                or parsed.password is not None
                or parsed.port not in (None, 443)
            ):
                return False
            normalized_host = host.rstrip(".").lower()
            if normalized_host == "localhost" or normalized_host.endswith(
                (".localhost", ".local", ".internal")
            ):
                return False
            try:
                address = ipaddress.ip_address(normalized_host)
            except ValueError:
                # The journal stores links but never fetches them.
                return "." in normalized_host
            return address.is_global
        except ValueError:
            return False

class EvolutionEngine:
    """Run bounded discovery and persist results; never executes proposed changes."""
    def __init__(self, journal: EvolutionJournal, researcher) -> None:
        if not callable(researcher): raise TypeError("researcher must be callable.")
        self.journal, self.researcher = journal, researcher
    def discover(self, owner_id: str, query: str, max_results: int = 5) -> list[dict]:
        if not isinstance(query, str) or not query.strip() or len(query) > 1500: raise ValueError("Research query must contain 1 to 1500 characters.")
        if isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= 8: raise ValueError("max_results must be 1 to 8.")
        self.journal.initialize()
        findings = self.researcher({"query": query.strip(), "topic": "general", "max_results": max_results})
        return self.journal.record_findings(owner_id, findings)