"""Native Anthropic Messages API adapter."""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request

from .http import safe_urlopen


def urlopen(request, timeout):
    """Compatibility seam backed by redirect-blocking transport."""
    return safe_urlopen(request, timeout=timeout)

from ..model_router import ModelRequest
from .openai_compatible import ProviderConfigurationError


class AnthropicMessagesAdapter:
    API_VERSION = "2026-10-21"

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key_env: str,
        timeout_seconds: float = 30.0,
        max_response_bytes: int = 2_000_000,
    ) -> None:
        parsed = urlparse(base_url)
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ProviderConfigurationError("Anthropic base_url must be a clean HTTPS URL.")
        if not model or model.strip() != model:
            raise ProviderConfigurationError("A valid Anthropic model name is required.")
        if not api_key_env or not api_key_env.replace("_", "").isalnum():
            raise ProviderConfigurationError("api_key_env must be an environment variable name.")
        if timeout_seconds <= 0 or max_response_bytes < 1024:
            raise ProviderConfigurationError("Anthropic adapter limits are invalid.")

        self._endpoint = base_url.rstrip("/") + "/v1/messages"
        self._model = model
        self._api_key_env = api_key_env
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes

    def __call__(self, request: ModelRequest) -> str:
        api_key = os.getenv(self._api_key_env, "")
        if not api_key:
            raise ProviderConfigurationError(
                f"Missing API credential environment variable: {self._api_key_env}"
            )

        payload = {
            "model": self._model,
            "max_tokens": int((request.parameters or {}).get("max_tokens", 2048)),
            "messages": [
                *[dict(message) for message in request.history],
                {"role": "user", "content": request.prompt},
            ],
        }
        if request.system_prompt:
            payload["system"] = request.system_prompt

        encoded = json.dumps(payload).encode("utf-8")
        http_request = Request(
            self._endpoint,
            data=encoded,
            headers={
                "x-api-key": api_key,
                "anthropic-version": self.API_VERSION,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(http_request, timeout=self._timeout_seconds) as response:
                raw = response.read(self._max_response_bytes + 1)
        except HTTPError as exc:
            raise RuntimeError(f"Anthropic returned HTTP {exc.code}.") from None
        except (URLError, TimeoutError, OSError):
            raise RuntimeError("Anthropic connection failed or timed out.") from None

        if len(raw) > self._max_response_bytes:
            raise RuntimeError("Anthropic response exceeded the configured size limit.")
        try:
            data = json.loads(raw.decode("utf-8"))
            blocks = data["content"]
            content = "".join(
                block["text"]
                for block in blocks
                if isinstance(block, dict)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
            )
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError):
            raise RuntimeError("Anthropic returned an invalid Messages response.") from None
        if not content.strip():
            raise RuntimeError("Anthropic returned no text content.")
        return content
