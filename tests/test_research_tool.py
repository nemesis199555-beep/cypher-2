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
