"""Native Google Gemini generateContent API adapter."""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request

from .http import safe_urlopen


def urlopen(request, timeout):
    """Compatibility seam backed by redirect-blocking transport."""
    return safe_urlopen(request, timeout=timeout)

from ..model_router import ModelRequest
from .openai_compatible import ProviderConfigurationError


class GeminiGenerateContentAdapter:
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
            raise ProviderConfigurationError("Gemini base_url must be a clean HTTPS URL.")
        if not model or model.strip() != model or "/" in model:
            raise ProviderConfigurationError("A valid Gemini model name is required.")
        if not api_key_env or not api_key_env.replace("_", "").isalnum():
            raise ProviderConfigurationError("api_key_env must be an environment variable name.")
        if timeout_seconds <= 0 or max_response_bytes < 1024:
            raise ProviderConfigurationError("Gemini adapter limits are invalid.")

        self._endpoint = (
            base_url.rstrip("/") + "/models/" + quote(model, safe="-._") + ":generateContent"
        )
        self._api_key_env = api_key_env
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes

    def __call__(self, request: ModelRequest) -> str:
        api_key = os.getenv(self._api_key_env, "")
        if not api_key:
            raise ProviderConfigurationError(
                f"Missing API credential environment variable: {self._api_key_env}"
            )

        contents = [
            {
                "role": "model" if message["role"] == "assistant" else "user",
                "parts": [{"text": message["content"]}],
            }
            for message in request.history
        ]
        contents.append({"role": "user", "parts": [{"text": request.prompt}]})
        payload = {"contents": contents}
        if request.system_prompt:
            payload["systemInstruction"] = {
                "parts": [{"text": request.system_prompt}]
            }

        generation_config = {}
        params = request.parameters or {}
        if "temperature" in params:
            generation_config["temperature"] = params["temperature"]
        if "top_p" in params:
            generation_config["topP"] = params["top_p"]
        if "max_tokens" in params:
            generation_config["maxOutputTokens"] = params["max_tokens"]
        if "seed" in params:
            generation_config["seed"] = params["seed"]
        if generation_config:
            payload["generationConfig"] = generation_config

        http_request = Request(
            self._endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "x-goog-api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(http_request, timeout=self._timeout_seconds) as response:
                raw = response.read(self._max_response_bytes + 1)
        except HTTPError as exc:
            raise RuntimeError(f"Gemini returned HTTP {exc.code}.") from None
        except (URLError, TimeoutError, OSError):
            raise RuntimeError("Gemini connection failed or timed out.") from None

        if len(raw) > self._max_response_bytes:
            raise RuntimeError("Gemini response exceeded the configured size limit.")
        try:
            data = json.loads(raw.decode("utf-8"))
            parts = data["candidates"][0]["content"]["parts"]
            content = "".join(
                part["text"]
                for part in parts
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
            raise RuntimeError("Gemini returned an invalid generateContent response.") from None
        if not content.strip():
            raise RuntimeError("Gemini returned no text content.")
        return content
