"""Tests for bounded Tavily research search integration."""
import json

import pytest

from backend.app.research_tool import ResearchConfigurationError, TavilySearchAdapter


class FakeResponse:
    def __init__(self, content):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size=-1):
        return self.content[:size]


def test_tavily_search_uses_bearer_auth_and_bounded_basic_request(monkeypatch):
    monkeypatch.setenv("TAVILY_TEST_KEY", "tavily-secret")
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["payload"] = json.loads(request.data.decode())
        return FakeResponse(
            json.dumps(
                {
                    "results": [
                        {
                            "title": "Source",
                            "url": "https://example.test/article",
                            "content": "Relevant source snippet",
                            "score": 0.91,
                        }
                    ]
                }
            ).encode()
        )

    monkeypatch.setattr("backend.app.research_tool.urlopen", fake_urlopen)
    result = TavilySearchAdapter(api_key_env="TAVILY_TEST_KEY")(
        {"query": "CYPHER model routing", "topic": "general", "max_results": 3}
    )

    assert result[0]["title"] == "Source"
    assert captured["url"] == "https://api.tavily.com/search"
    assert captured["headers"]["Authorization"] == "Bearer tavily-secret"
    assert captured["payload"]["search_depth"] == "basic"
    assert captured["payload"]["max_results"] == 3
    assert captured["payload"]["include_raw_content"] is False


def test_tavily_requires_secret_and_validates_arguments(monkeypatch):
    monkeypatch.delenv("TAVILY_TEST_KEY", raising=False)
    adapter = TavilySearchAdapter(api_key_env="TAVILY_TEST_KEY")
    with pytest.raises(ResearchConfigurationError):
        adapter({"query": "hello"})
    monkeypatch.setenv("TAVILY_TEST_KEY", "secret")
    with pytest.raises(ValueError):
        adapter({"query": "x" * 1501})
    with pytest.raises(ValueError):
        adapter({"query": "hello", "topic": "unknown"})
    with pytest.raises(ValueError):
        adapter({"query": "hello", "max_results": True})


def test_tavily_hides_http_error_body(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError

    monkeypatch.setenv("TAVILY_TEST_KEY", "secret")

    def fail(_request, timeout):
        raise HTTPError(
            "https://api.tavily.com/search", 401, "Unauthorized", {},
            BytesIO(b"private provider response"),
        )

    monkeypatch.setattr("backend.app.research_tool.urlopen", fail)
    with pytest.raises(RuntimeError, match="HTTP 401") as error:
        TavilySearchAdapter(api_key_env="TAVILY_TEST_KEY")({"query": "hello"})
    assert "private provider response" not in str(error.value)


def test_free_research_uses_arxiv_and_github_without_credentials(monkeypatch):
    from backend.app.research_tool import FreeResearchAdapter

    atom = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
      <entry><id>https://arxiv.org/abs/2601.01234</id><title>Agent evaluation</title>
      <summary>Methods for evaluating autonomous agents.</summary></entry></feed>"""
    github = json.dumps({"items": [{
        "full_name": "example/agent-project",
        "html_url": "https://github.com/example/agent-project",
        "description": "An open agent project",
        "language": "Python",
        "stargazers_count": 123,
    }]}).encode()
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request.full_url, dict(request.header_items()), timeout))
        return FakeResponse(atom if "arxiv" in request.full_url else github)

    monkeypatch.setattr("backend.app.research_tool.urlopen", fake_urlopen)
    results = FreeResearchAdapter()({
        "query": "autonomous agent evaluation",
        "topic": "general",
        "max_results": 5,
    })

    assert len(calls) == 2
    assert len(results) == 2
    assert results[0]["url"] == "https://arxiv.org/abs/2601.01234"
    assert results[1]["url"] == "https://github.com/example/agent-project"
    assert all(item["content"] for item in results)


def test_free_research_keeps_partial_results_when_one_source_is_unavailable(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError
    from backend.app.research_tool import FreeResearchAdapter

    github = json.dumps({"items": [{
        "full_name": "example/agent-project",
        "html_url": "https://github.com/example/agent-project",
        "description": "An open agent project",
        "language": "Python",
        "stargazers_count": 123,
    }]}).encode()

    def fake_urlopen(request, timeout):
        if "arxiv" in request.full_url:
            raise HTTPError(request.full_url, 503, "Unavailable", {}, BytesIO(b"private"))
        return FakeResponse(github)

    monkeypatch.setattr("backend.app.research_tool.urlopen", fake_urlopen)
    results = FreeResearchAdapter()({"query": "agent", "max_results": 3})
    assert len(results) == 1
    assert results[0]["url"].startswith("https://github.com/")


def test_free_research_validates_query_topic_and_result_limit():
    from backend.app.research_tool import FreeResearchAdapter

    adapter = FreeResearchAdapter()
    with pytest.raises(ValueError):
        adapter({"query": " "})
    with pytest.raises(ValueError):
        adapter({"query": "hello", "topic": "news"})
    with pytest.raises(ValueError):
        adapter({"query": "hello", "max_results": True})
