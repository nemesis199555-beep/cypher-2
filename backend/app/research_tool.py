"""Tavily Search API adapter for bounded agent research."""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class ResearchConfigurationError(RuntimeError):
    """The search provider is not configured."""


class TavilySearchAdapter:
    ENDPOINT = "https://api.tavily.com/search"

    def __init__(
        self,
        *,
        api_key_env: str = "TAVILY_API_KEY",
        timeout_seconds: float = 20.0,
        max_response_bytes: int = 1_000_000,
    ) -> None:
        if not api_key_env or not api_key_env.replace("_", "").isalnum():
            raise ValueError("api_key_env must be an environment variable name.")
        if timeout_seconds <= 0 or max_response_bytes < 1024:
            raise ValueError("Research adapter limits are invalid.")
        self._api_key_env = api_key_env
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes

    def __call__(self, arguments: dict) -> list[dict]:
        query = arguments.get("query")
        topic = arguments.get("topic", "general")
        max_results = arguments.get("max_results", 5)
        if not isinstance(query, str) or not query.strip() or len(query) > 1500:
            raise ValueError("Search query must contain 1 to 1500 characters.")
        if topic not in {"general", "news", "finance"}:
            raise ValueError("Search topic must be general, news, or finance.")
        if isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= 8:
            raise ValueError("max_results must be an integer from 1 to 8.")

        api_key = os.getenv(self._api_key_env, "")
        if not api_key:
            raise ResearchConfigurationError(
                f"Missing search credential environment variable: {self._api_key_env}"
            )

        payload = {
            "query": query,
            "search_depth": "basic",
            "topic": topic,
            "max_results": max_results,
            "include_answer": False,
            "include_raw_content": False,
        }
        request = Request(
            self.ENDPOINT,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self._timeout_seconds) as response:
                raw = response.read(self._max_response_bytes + 1)
        except HTTPError as exc:
            raise RuntimeError(f"Search provider returned HTTP {exc.code}.") from None
        except (URLError, TimeoutError, OSError):
            raise RuntimeError("Search provider connection failed or timed out.") from None

        if len(raw) > self._max_response_bytes:
            raise RuntimeError("Search provider response exceeded the size limit.")
        try:
            data = json.loads(raw.decode("utf-8"))
            results = data["results"]
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError):
            raise RuntimeError("Search provider returned an invalid response.") from None
        if not isinstance(results, list):
            raise RuntimeError("Search provider returned an invalid result list.")

        clean = []
        for item in results[:max_results]:
            if not isinstance(item, dict):
                continue
            title = item.get("title")
            url = item.get("url")
            content = item.get("content")
            score = item.get("score")
            if not all(isinstance(value, str) for value in (title, url, content)):
                continue
            clean.append(
                {
                    "title": title[:300],
                    "url": url[:2_000],
                    "content": content[:3_000],
                    "score": score if isinstance(score, (int, float)) else None,
                }
            )
        return clean


class FreeResearchAdapter:
    """Keyless, bounded research over public arXiv and GitHub search APIs.

    Supports general technical research only. It does not scrape search-result
    HTML or fetch arbitrary URLs.
    """

    ARXIV_ENDPOINT = "https://export.arxiv.org/api/query"
    GITHUB_ENDPOINT = "https://api.github.com/search/repositories"

    def __init__(self, *, timeout_seconds: float = 15.0, max_response_bytes: int = 1_000_000) -> None:
        if timeout_seconds <= 0 or max_response_bytes < 1024:
            raise ValueError("Research adapter limits are invalid.")
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes

    def __call__(self, arguments: dict) -> list[dict]:
        from urllib.parse import urlencode
        from xml.etree import ElementTree

        query = arguments.get("query")
        topic = arguments.get("topic", "general")
        max_results = arguments.get("max_results", 5)
        if not isinstance(query, str) or not query.strip() or len(query) > 1500:
            raise ValueError("Search query must contain 1 to 1500 characters.")
        if topic != "general":
            raise ValueError("The free research provider supports general technical research only.")
        if isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= 8:
            raise ValueError("max_results must be an integer from 1 to 8.")

        clean_query = " ".join(query.split())
        sources = [
            ("arxiv", self.ARXIV_ENDPOINT + "?" + urlencode({
                "search_query": f"all:{clean_query}", "start": 0,
                "max_results": max_results, "sortBy": "relevance",
                "sortOrder": "descending",
            }), {"Accept": "application/atom+xml"}),
            ("github", self.GITHUB_ENDPOINT + "?" + urlencode({
                "q": clean_query, "sort": "updated", "order": "desc",
                "per_page": max_results,
            }), {"Accept": "application/vnd.github+json"}),
        ]
        results: list[dict] = []
        failures: list[str] = []
        for source_name, url, headers in sources:
            request = Request(
                url, headers={"User-Agent": "CYPHER-FreeResearch/0.1", **headers},
                method="GET",
            )
            try:
                with urlopen(request, timeout=self._timeout_seconds) as response:
                    raw = response.read(self._max_response_bytes + 1)
                if len(raw) > self._max_response_bytes:
                    raise RuntimeError("response exceeded size limit")
                if source_name == "arxiv":
                    root = ElementTree.fromstring(raw)
                    ns = {"atom": "http://www.w3.org/2005/Atom"}
                    for entry in root.findall("atom:entry", ns)[:max_results]:
                        title = " ".join(entry.findtext("atom:title", default="", namespaces=ns).split())
                        summary = " ".join(entry.findtext("atom:summary", default="", namespaces=ns).split())
                        source_url = entry.findtext("atom:id", default="", namespaces=ns).strip()
                        if title and summary and source_url.startswith("https://arxiv.org/abs/"):
                            results.append({
                                "title": title[:300], "url": source_url[:2000],
                                "content": summary[:3000], "score": None,
                            })
                else:
                    data = json.loads(raw.decode("utf-8"))
                    items = data.get("items", [])
                    if not isinstance(items, list):
                        raise RuntimeError("invalid GitHub result list")
                    for item in items[:max_results]:
                        if not isinstance(item, dict):
                            continue
                        title, source_url = item.get("full_name"), item.get("html_url")
                        if (
                            isinstance(title, str) and title
                            and isinstance(source_url, str)
                            and source_url.startswith("https://github.com/")
                        ):
                            description = item.get("description") or ""
                            language = item.get("language") or "unspecified language"
                            stars = item.get("stargazers_count")
                            content = f"{description} Primary language: {language}. Stars: {stars if isinstance(stars, int) else 'unknown'}."
                            results.append({
                                "title": title[:300], "url": source_url[:2000],
                                "content": content[:3000], "score": None,
                            })
            except HTTPError as exc:
                failures.append(f"{source_name}:HTTP_{exc.code}")
            except (URLError, TimeoutError, OSError):
                failures.append(f"{source_name}:connection")
            except (UnicodeDecodeError, json.JSONDecodeError, ElementTree.ParseError, RuntimeError):
                failures.append(f"{source_name}:invalid_response")

        deduplicated = []
        seen = set()
        for item in results:
            if item["url"] in seen:
                continue
            seen.add(item["url"])
            deduplicated.append(item)
            if len(deduplicated) >= max_results:
                break
        if not deduplicated and len(failures) == len(sources):
            raise RuntimeError("All free research sources failed: " + ", ".join(failures))
        return deduplicated
