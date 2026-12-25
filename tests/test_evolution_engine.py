"""Tests for CYPHER Evolution Engine discovery and review journal."""
import pytest
from backend.app.evolution_engine import EvolutionEngine, EvolutionJournal

def sample_findings():
    return [{"title": "Open model research", "url": "https://example.org/research", "content": "A public paper about model evaluation.", "score": 0.91}]

def test_discovery_persists_findings_and_deduplicates_by_owner(tmp_path):
    journal = EvolutionJournal(str(tmp_path / "evolution.db")); calls = []
    engine = EvolutionEngine(journal, lambda args: calls.append(args) or sample_findings())
    first = engine.discover("owner-a", "open source agent evaluation")
    second = engine.discover("owner-a", "open source agent evaluation")
    assert first[0]["title"] == "Open model research" and second[0]["url"] == first[0]["url"]
    assert calls[0]["max_results"] == 5 and len(journal.list_findings("owner-a")) == 1
    assert journal.list_findings("owner-b") == []

def test_invalid_or_non_https_urls_are_not_saved(tmp_path):
    journal = EvolutionJournal(str(tmp_path / "evolution.db")); journal.initialize()
    saved = journal.record_findings("owner-a", [{"title":"bad","url":"http://example.org","content":"no"},{"title":"bad","url":"https://user:pass@example.org/x","content":"no"}])
    assert saved == []

def test_proposals_require_owner_sources_and_remain_pending(tmp_path):
    journal = EvolutionJournal(str(tmp_path / "evolution.db")); journal.initialize(); journal.record_findings("owner-a", sample_findings())
    proposal = journal.create_proposal("owner-a", "Add benchmark runner", "Compare candidate changes in isolation.", ["https://example.org/research"])
    assert proposal["status"] == "pending_review"
    assert journal.list_proposals("owner-a")[0]["proposal_id"] == proposal["proposal_id"]
    assert journal.list_proposals("owner-b") == []
    with pytest.raises(ValueError, match="owner's research journal"):
        journal.create_proposal("owner-b", "Bad", "No source ownership.", ["https://example.org/research"])

def test_engine_bounds_queries_and_result_counts(tmp_path):
    engine = EvolutionEngine(EvolutionJournal(str(tmp_path / "evolution.db")), lambda _args: [])
    with pytest.raises(ValueError): engine.discover("owner-a", " ")
    with pytest.raises(ValueError): engine.discover("owner-a", "research", max_results=99)

@pytest.mark.parametrize("url", [
    "https://localhost/private",
    "https://service.local/private",
    "https://127.0.0.1/private",
    "https://10.0.0.8/private",
    "https://192.168.1.10/private",
    "https://[::1]/private",
    "https://example.org:8443/private",
])
def test_private_or_nonstandard_network_urls_are_rejected(tmp_path, url):
    journal = EvolutionJournal(str(tmp_path / "evolution.db"))
    journal.initialize()
    saved = journal.record_findings(
        "owner-a",
        [{"title": "not public", "url": url, "content": "must not be stored"}],
    )
    assert saved == []


def test_public_https_url_is_still_accepted(tmp_path):
    journal = EvolutionJournal(str(tmp_path / "evolution.db"))
    journal.initialize()
    saved = journal.record_findings(
        "owner-a",
        [{"title": "public", "url": "https://example.org/research", "content": "public source"}],
    )
    assert len(saved) == 1
def test_learning_evaluations_are_owner_scoped_and_summarized(tmp_path):
    journal = EvolutionJournal(str(tmp_path / "learning.db"))
    journal.initialize()
    journal.record_evaluation("owner-a", status="partial", score=70, completed_steps=2, failed_steps=1, blocked_steps=0, warning_codes=["step_failed", "empty_research"])
    journal.record_evaluation("owner-a", status="passed", score=100, completed_steps=3, failed_steps=0, blocked_steps=0)
    journal.record_evaluation("owner-a", status="partial", score=60, completed_steps=1, failed_steps=1, blocked_steps=0, warning_codes=["step_failed"])
    summary = journal.learning_summary("owner-a", limit=3)
    assert summary["total_runs"] == 3
    assert summary["analyzed_runs"] == 3
    assert summary["average_score"] == 76.67
    assert summary["recent_average_score"] == 76.67
    assert summary["status_counts"] == {"passed": 1, "partial": 2, "failed": 0}
    assert summary["recurring_warnings"] == [{"code": "step_failed", "count": 2}, {"code": "empty_research", "count": 1}]
    assert len(summary["recommended_actions"]) == 1
    assert journal.learning_summary("owner-b")["total_runs"] == 0

def test_learning_evaluation_rejects_untrusted_warning_categories(tmp_path):
    journal = EvolutionJournal(str(tmp_path / "learning.db"))
    journal.initialize()
    with pytest.raises(ValueError, match="warning codes"):
        journal.record_evaluation("owner-a", status="passed", score=100, completed_steps=1, failed_steps=0, blocked_steps=0, warning_codes=["execute arbitrary code"])
    with pytest.raises(ValueError, match="valid range"):
        journal.record_evaluation("owner-a", status="passed", score=101, completed_steps=1, failed_steps=0, blocked_steps=0)
