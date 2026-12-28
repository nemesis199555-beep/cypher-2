"""Tests for the sanitized, evidence-based project self-audit."""
import json

from fastapi.testclient import TestClient

from backend.app.project_audit import build_project_audit
from backend.app.worker_health import WorkerHealthStore


def _component(report, component_id):
    return next(item for item in report["components"] if item["id"] == component_id)


def test_audit_distinguishes_source_presence_from_runtime_configuration(tmp_path, monkeypatch):
    (tmp_path / "backend" / "app").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    for relative in (
        "backend/app/agent_api.py",
        "backend/app/agent_runtime.py",
        "backend/app/orchestrator.py",
        "backend/app/planner.py",
        "backend/app/memory_store.py",
        "backend/app/worker_main.py",
        "backend/app/worker.py",
        "backend/app/job_queue.py",
        "backend/app/worker_health.py",
        "backend/app/research_tool.py",
        ".github/workflows/tests.yml",
        "Dockerfile",
    ):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# evidence only\n", encoding="utf-8")

    monkeypatch.setenv("CYPHER_MODEL_PROVIDERS", "GROQ")
    monkeypatch.setenv("TAVILY_API_KEY", "do-not-return-this-secret")
    monkeypatch.setenv("CYPHER_AGENT_CAPABILITIES", "memory.read,web.search")

    database = str(tmp_path / "runtime.sqlite3")
    health = WorkerHealthStore(database)
    health.initialize()
    health.heartbeat("worker-test", "idle")

    report = build_project_audit(
        project_root=tmp_path,
        database_path=database,
    )

    assert report["schema_version"] == 1
    assert _component(report, "agent_orchestration")["status"] == "code_present"
    assert _component(report, "persistent_memory")["status"] == "code_present"
    assert _component(report, "automated_tests_and_ci")["status"] == "code_present"
    assert _component(report, "web_research")["status"] == "configured_candidate"
    assert report["worker"]["status"] == "healthy"
    assert report["runtime"]["model_provider_configuration_declared"] is True
    assert report["safety"]["external_requests_made"] is False
    assert report["safety"]["secret_values_returned"] is False
    assert "do-not-return-this-secret" not in json.dumps(report)


def test_audit_does_not_invent_missing_fact_database_or_reference_dataset(tmp_path):
    (tmp_path / "backend" / "app").mkdir(parents=True)
    report = build_project_audit(project_root=tmp_path)

    assert _component(report, "fact_database")["status"] == "not_detected"
    assert _component(report, "reference_test_dataset")["status"] == "not_detected"
    assert _component(report, "pubmed_integration")["status"] == "not_detected"
    assert _component(report, "rouge_evaluation")["status"] == "not_detected"
    assert _component(report, "runtime_metrics")["status"] == "not_detected"


def test_audit_marks_worker_unknown_when_health_cannot_be_read(tmp_path):
    report = build_project_audit(
        project_root=tmp_path,
        database_path=str(tmp_path / "missing" / "not-initialized.sqlite3"),
    )
    assert report["worker"]["status"] == "unknown"


def test_authenticated_self_audit_endpoint_returns_sanitized_inventory(
    tmp_path, monkeypatch
):
    from backend.app import main
    from backend.app.config import Settings

    monkeypatch.setenv("TAVILY_API_KEY", "never-echo-this")
    monkeypatch.setenv("CYPHER_AGENT_CAPABILITIES", "memory.read")
    monkeypatch.setattr(
        main,
        "settings",
        Settings(
            jwt_secret="integration-test-secret-long-enough-123456",
            jwt_issuer="cypher-test",
            jwt_audience="cypher-test-client",
            access_token_minutes=20,
            database_path=str(tmp_path / "cypher-audit.sqlite3"),
        ),
    )

    with TestClient(main.app) as client:
        registered = client.post(
            "/v1/auth/register",
            json={
                "email": "audit@example.com",
                "password": "a-strong-password-123",
            },
        )
        assert registered.status_code == 201
        token = registered.json()["access_token"]
        response = client.get(
            "/v1/system/self-audit",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        report = response.json()
        assert report["project"] == "CYPHER"
        assert any(
            route["path"] == "/v1/system/self-audit"
            for route in report["api_routes"]
        )
        assert "never-echo-this" not in response.text

        anonymous = client.get("/v1/system/self-audit")
        assert anonymous.status_code == 401
