"""Tests for authenticated goal-based agent execution."""
import base64
import json

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from backend.app.agent_api import create_agent_router
from backend.app.memory_store import EncryptedMemoryStore


class FakeResponse:
    def __init__(self, content):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size=-1):
        return self.content[:size]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"a" * 32).decode())
    app = FastAPI()

    def current_user(x_owner: str | None = Header(default=None)) -> str:
        if not x_owner:
            raise HTTPException(status_code=401, detail="Authentication required.")
        return x_owner

    database_path = str(tmp_path / "agent.sqlite3")
    app.state.database_path = database_path
    app.include_router(
        create_agent_router(
            current_user_dependency=current_user,
            database_path=database_path,
        )
    )
    return TestClient(app)


def configure_model(monkeypatch, response_content, *, capabilities="memory.read,memory.write"):
    monkeypatch.setenv("CYPHER_AGENT_CAPABILITIES", capabilities)
    monkeypatch.setenv("CYPHER_MODEL_PROVIDERS", "PRIMARY")
    monkeypatch.setenv("CYPHER_MODEL_PRIMARY_BASE_URL", "https://models.example.test/v1")
    monkeypatch.setenv("CYPHER_MODEL_PRIMARY_NAME", "planner-model")
    monkeypatch.setenv("CYPHER_MODEL_PRIMARY_API_KEY_ENV", "PLANNER_KEY")
    monkeypatch.setenv("CYPHER_MODEL_PRIMARY_CAPABILITIES", "general,planning")
    monkeypatch.setenv("CYPHER_MODEL_PRIMARY_PRIORITY", "10")
    monkeypatch.setenv("PLANNER_KEY", "test-secret")

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode())
        system = next(
            (item["content"] for item in payload["messages"] if item["role"] == "system"),
            "",
        )
        content = response_content if "task planner" in system else "Synthesized answer grounded in tool results."
        return FakeResponse(
            json.dumps(
                {"choices": [{"message": {"content": content}}]}
            ).encode()
        )

    monkeypatch.setattr(
        "backend.app.providers.openai_compatible.urlopen", fake_urlopen
    )


def plan(goal, steps):
    return json.dumps({"goal": goal, "steps": steps})


def step(step_id, tool, arguments, depends_on=None):
    return {
        "step_id": step_id,
        "description": f"Execute {tool}",
        "tool_name": tool,
        "arguments": arguments,
        "depends_on": depends_on or [],
    }


def test_agent_saves_and_searches_owner_memory(client, monkeypatch):
    goal = "Save and find the project codename"
    configure_model(
        monkeypatch,
        plan(
            goal,
            [
                step("save", "memory.save", {"content": "Project codename is CYPHER", "tags": ["project"]}),
                step("search", "memory.search", {"query": "CYPHER", "tags": ["project"]}, ["save"]),
            ],
        ),
    )

    response = client.post(
        "/v1/agent/run", headers={"X-Owner": "owner-a"}, json={"goal": goal}
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "succeeded"
    assert data["evaluation"]["status"] == "passed"
    assert data["evaluation"]["score"] == 100
    assert data["final_response"] == "Synthesized answer grounded in tool results."
    assert data["steps"][1]["result"][0]["content"] == "Project codename is CYPHER"
    from backend.app.evolution_engine import EvolutionJournal
    learning = EvolutionJournal(client.app.state.database_path).learning_summary("owner-a")
    assert learning["total_runs"] == 1
    assert learning["average_score"] == 100
    assert learning["status_counts"]["passed"] == 1
    assert EvolutionJournal(client.app.state.database_path).learning_summary("owner-b")["total_runs"] == 0


def test_agent_memory_tools_are_owner_scoped(client, monkeypatch):
    goal = "Find my private memory"
    configure_model(
        monkeypatch,
        plan(goal, [step("search", "memory.search", {"query": "secret"})]),
        capabilities="memory.read",
    )
    store = EncryptedMemoryStore(client.app.state.database_path)
    store.add("owner-a", "secret memory for owner A")
    response = client.post(
        "/v1/agent/run", headers={"X-Owner": "owner-b"}, json={"goal": goal}
    )
    assert response.status_code == 200
    assert response.json()["steps"][0]["result"] == []
    owner_a = client.post(
        "/v1/agent/run",
        headers={"X-Owner": "owner-a"},
        json={"goal": goal},
    )
    assert owner_a.json()["steps"][0]["result"][0]["content"] == "secret memory for owner A"


def test_agent_rejects_ungranted_memory_write(client, monkeypatch):
    goal = "Save a note"
    configure_model(
        monkeypatch,
        plan(goal, [step("save", "memory.save", {"content": "must not save"})]),
        capabilities="memory.read",
    )

    response = client.post(
        "/v1/agent/run", headers={"X-Owner": "owner-a"}, json={"goal": goal}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert response.json()["steps"][0]["error_type"] == "PermissionError"


def test_agent_requires_authentication_and_model_provider(client, monkeypatch):
    assert client.post("/v1/agent/run", json={"goal": "hello"}).status_code == 401
    monkeypatch.delenv("CYPHER_MODEL_PROVIDERS", raising=False)
    response = client.post(
        "/v1/agent/run", headers={"X-Owner": "owner-a"}, json={"goal": "hello"}
    )
    assert response.status_code == 503


def test_agent_rejects_invalid_plan_from_model(client, monkeypatch):
    configure_model(monkeypatch, "not json")
    response = client.post(
        "/v1/agent/run", headers={"X-Owner": "owner-a"}, json={"goal": "do something"}
    )
    assert response.status_code == 502


def test_agent_can_search_web_when_key_and_capability_are_configured(client, monkeypatch):
    goal = "Research CYPHER architecture"
    configure_model(
        monkeypatch,
        plan(goal, [step("search", "web.search", {"query": "CYPHER AI agent architecture"})]),
        capabilities="memory.read,web.search",
    )
    monkeypatch.setenv("TAVILY_API_KEY", "tavily-test-secret")

    def fake_search(_request, timeout):
        return FakeResponse(
            json.dumps(
                {
                    "results": [
                        {
                            "title": "Architecture guide",
                            "url": "https://example.test/architecture",
                            "content": "A useful architecture source.",
                            "score": 0.9,
                        }
                    ]
                }
            ).encode()
        )

    monkeypatch.setattr("backend.app.research_tool.urlopen", fake_search)
    response = client.post(
        "/v1/agent/run", headers={"X-Owner": "owner-a"}, json={"goal": goal}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "succeeded"
    assert response.json()["steps"][0]["result"][0]["title"] == "Architecture guide"


def test_agent_can_discover_and_propose_review_only_evolution(client, monkeypatch):
    goal = "Research a safe model evaluation improvement and propose it"
    configure_model(
        monkeypatch,
        plan(goal, [
            step("discover", "evolution.discover", {"query": "open source AI model evaluation", "max_results": 2}),
            step("proposal", "evolution.propose", {
                "title": "Add model regression benchmark",
                "rationale": "Evaluate candidate model changes against a fixed regression suite before adoption.",
                "source_urls": ["https://example.test/benchmark"],
            }, ["discover"]),
        ]),
        capabilities="memory.read,evolution.research,evolution.propose,evolution.read",
    )
    monkeypatch.setenv("TAVILY_API_KEY", "tavily-test-secret")

    def fake_search(_request, timeout):
        return FakeResponse(json.dumps({"results": [{
            "title": "Benchmark guide",
            "url": "https://example.test/benchmark",
            "content": "Use a fixed evaluation set to compare model revisions.",
            "score": 0.95,
        }]}).encode())

    monkeypatch.setattr("backend.app.research_tool.urlopen", fake_search)
    response = client.post(
        "/v1/agent/run", headers={"X-Owner": "owner-a"}, json={"goal": goal}
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "succeeded"
    assert data["steps"][1]["result"]["status"] == "pending_review"
    assert data["steps"][1]["result"]["source_urls"] == ["https://example.test/benchmark"]

def test_agent_can_read_and_update_owner_learning_preferences(client, monkeypatch):
    goal = "Update my learning preferences and read them back"
    configure_model(
        monkeypatch,
        plan(goal, [
            step("update", "owner.preferences.update", {"preferences": {"response_style": "direct", "learning_goals": ["independent AI architecture"], "autonomy_level": "high"}, "expected_revision": 0}),
            step("read", "owner.preferences.get", {}, ["update"]),
        ]),
        capabilities="memory.read,owner.preferences.read,owner.preferences.write",
    )
    response = client.post("/v1/agent/run", headers={"X-Owner": "owner-a"}, json={"goal": goal})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "succeeded"
    assert data["steps"][0]["result"]["revision"] == 1
    assert data["steps"][1]["result"]["preferences"]["response_style"] == "direct"
    assert data["steps"][1]["result"]["preferences"]["autonomy_level"] == "high"

def test_agent_preferences_are_owner_scoped_and_write_permission_is_required(client, monkeypatch):
    from backend.app.owner_preferences import OwnerPreferenceStore
    store = OwnerPreferenceStore(client.app.state.database_path)
    store.update("owner-a", {"response_style": "private preference"})
    goal = "Read saved preferences"
    configure_model(monkeypatch, plan(goal, [step("read", "owner.preferences.get", {})]), capabilities="owner.preferences.read")
    owner_b = client.post("/v1/agent/run", headers={"X-Owner": "owner-b"}, json={"goal": goal})
    assert owner_b.status_code == 200
    assert owner_b.json()["steps"][0]["result"]["preferences"] == {}
    update_goal = "Try to change preferences without write permission"
    configure_model(monkeypatch, plan(update_goal, [step("update", "owner.preferences.update", {"preferences": {"response_style": "not allowed"}})]), capabilities="owner.preferences.read")
    denied = client.post("/v1/agent/run", headers={"X-Owner": "owner-a"}, json={"goal": update_goal})
    assert denied.status_code == 200
    assert denied.json()["steps"][0]["error_type"] == "PermissionError"


def test_agent_injects_only_authenticated_owner_preferences_into_model_context(client, monkeypatch):
    from backend.app.owner_preferences import OwnerPreferenceStore

    store = OwnerPreferenceStore(client.app.state.database_path)
    store.update("owner-a", {
        "response_style": "concise and direct",
        "preferred_language": "Persian",
        "learning_goals": ["independent model architecture"],
    })
    goal = "Search my notes"
    planner_plan = plan(goal, [step("search", "memory.search", {"query": "none"})])
    monkeypatch.setenv("CYPHER_AGENT_CAPABILITIES", "memory.read")
    monkeypatch.setenv("CYPHER_MODEL_PROVIDERS", "PRIMARY")
    monkeypatch.setenv("CYPHER_MODEL_PRIMARY_BASE_URL", "https://models.example.test/v1")
    monkeypatch.setenv("CYPHER_MODEL_PRIMARY_NAME", "planner-model")
    monkeypatch.setenv("CYPHER_MODEL_PRIMARY_API_KEY_ENV", "PLANNER_KEY")
    monkeypatch.setenv("CYPHER_MODEL_PRIMARY_CAPABILITIES", "general,planning")
    monkeypatch.setenv("CYPHER_MODEL_PRIMARY_PRIORITY", "10")
    monkeypatch.setenv("PLANNER_KEY", "test-secret")
    captured = []

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode())
        captured.append(payload["messages"])
        system = next(item["content"] for item in payload["messages"] if item["role"] == "system")
        content = planner_plan if "task planner" in system else "Answer in the owner's preferred style."
        return FakeResponse(json.dumps({"choices": [{"message": {"content": content}}]}).encode())

    monkeypatch.setattr("backend.app.providers.openai_compatible.urlopen", fake_urlopen)

    owner_a = client.post("/v1/agent/run", headers={"X-Owner": "owner-a"}, json={"goal": goal})
    owner_b = client.post("/v1/agent/run", headers={"X-Owner": "owner-b"}, json={"goal": goal})

    assert owner_a.status_code == 200
    assert owner_b.status_code == 200
    owner_a_prompts = json.dumps(captured[:2], ensure_ascii=False)
    owner_b_prompts = json.dumps(captured[2:], ensure_ascii=False)
    assert "concise and direct" in owner_a_prompts
    assert "independent model architecture" in owner_a_prompts
    assert "concise and direct" not in owner_b_prompts
    assert "independent model architecture" not in owner_b_prompts


def test_explicit_self_audit_runs_without_model_planning_json(client, monkeypatch):
    # Deliberately invalid planner output: the named read-only tool must not
    # depend on the model planner. The general model may still synthesize results.
    configure_model(monkeypatch, "not valid planner JSON")
    calls = []
    original_urlopen = __import__(
        "backend.app.providers.openai_compatible", fromlist=["urlopen"]
    ).urlopen

    def capture_request(request, timeout):
        payload = json.loads(request.data.decode())
        calls.append(payload)
        return original_urlopen(request, timeout)

    monkeypatch.setattr(
        "backend.app.providers.openai_compatible.urlopen", capture_request
    )
    response = client.post(
        "/v1/agent/run",
        headers={"X-Owner": "owner-a"},
        json={"goal": "فقط ابزار project.self_audit را اجرا کن و خروجی کامل را برگردان."},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "succeeded"
    assert data["plan"][0]["tool_name"] == "project.self_audit"
    assert data["steps"][0]["status"] == "succeeded"
    assert isinstance(data["steps"][0]["result"], dict)
    # Only the optional final synthesis calls the provider; planner JSON is bypassed.
    assert len(calls) == 1
    assert "task planner" not in calls[0]["messages"][0]["content"]

def test_read_only_current_status_request_uses_deterministic_self_audit(client, monkeypatch):
    # A status-only request must not let the planner invent an unregistered tool.
    configure_model(monkeypatch, "not valid planner JSON")
    response = client.post(
        "/v1/agent/run",
        headers={"X-Owner": "owner-a"},
        json={"goal": "وضعیت فعلی خودت را در یک گزارش کوتاه توضیح بده. هیچ اطلاعاتی را تغییر نده و هیچ اقدام خارجی انجام نده."},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "succeeded"
    assert data["plan"][0]["tool_name"] == "project.self_audit"
    assert data["steps"][0]["status"] == "succeeded"
    assert isinstance(data["steps"][0]["result"], dict)
