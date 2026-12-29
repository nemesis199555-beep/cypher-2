"""OpenAI Chat Completions-compatible provider adapter.

Works with providers exposing the OpenAI-compatible /chat/completions contract.
Credentials are read from the process environment and are never stored in source.
"""
import ipaddress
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


class ProviderConfigurationError(RuntimeError):
    """The provider adapter is missing valid deployment configuration."""


class ProviderHTTPError(RuntimeError):
    """An HTTP failure with a safe, non-sensitive status diagnostic."""

    def __init__(self, status_code: int, *, safe_code: str | None = None) -> None:
        self.safe_error_code = safe_code or f"HTTP_{status_code}"
        super().__init__(f"Provider returned HTTP {status_code}.")


class OpenAICompatibleAdapter:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key_env: str | None,
        timeout_seconds: float = 30.0,
        max_response_bytes: int = 2_000_000,
        allow_local_http: bool = False,
    ) -> None:
        parsed = urlparse(base_url)
        hostname = (parsed.hostname or "").lower()
        is_loopback = hostname == "localhost"
        try:
            is_loopback = is_loopback or ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            pass
        if not parsed.netloc or parsed.username or parsed.password:
            raise ProviderConfigurationError("Provider base_url must be a valid URL without credentials.")
        if parsed.scheme != "https" and not (
            allow_local_http and parsed.scheme == "http" and is_loopback
        ):
            raise ProviderConfigurationError("Provider base_url must use HTTPS; HTTP is allowed only for an explicitly enabled loopback endpoint.")
        if not api_key_env and not is_loopback:
            raise ProviderConfigurationError("An API key environment variable is required for non-loopback providers.")
        if parsed.query or parsed.fragment:
            raise ProviderConfigurationError("Provider base_url cannot include query or fragment.")
        if not model or model.strip() != model:
            raise ProviderConfigurationError("A valid provider model name is required.")
        if api_key_env is not None and api_key_env and not api_key_env.replace("_", "").isalnum():
            raise ProviderConfigurationError("api_key_env must be an environment variable name.")
        if timeout_seconds <= 0:
            raise ProviderConfigurationError("timeout_seconds must be positive.")
        if max_response_bytes < 1024:
            raise ProviderConfigurationError("max_response_bytes must be at least 1024 bytes.")

        self._endpoint = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._api_key_env = api_key_env or None
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes

    def __call__(self, request: ModelRequest) -> str:
        api_key = os.getenv(self._api_key_env, "") if self._api_key_env else ""
        if self._api_key_env and not api_key:
            raise ProviderConfigurationError(
                f"Missing API credential environment variable: {self._api_key_env}"
            )

        messages = []
        if request.system_prompt:
            messages.append({"role": "system", "content": request.system_prompt})
        messages.extend(dict(message) for message in request.history)
        messages.append({"role": "user", "content": request.prompt})

        payload = {
            "model": self._model,
            "messages": messages,
        }
        allowed_parameters = {"temperature", "top_p", "max_tokens", "seed"}
        for name, value in (request.parameters or {}).items():
            if name in allowed_parameters:
                payload[name] = value

        encoded = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            # Avoid urllib's generic Python-urllib default identifier; send a stable app UA.
            "User-Agent": "CYPHER/1.0 (OpenAI-compatible client)",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        http_request = Request(
            self._endpoint,
            data=encoded,
            headers=headers,
            method="POST",
        )

        try:
            with urlopen(http_request, timeout=self._timeout_seconds) as response:
                raw = response.read(self._max_response_bytes + 1)
        except HTTPError as exc:
            # Read only a small, structured error code. Never expose provider
            # messages or response bodies, which may contain sensitive details.
            safe_code = None
            try:
                error_body = exc.read(16_384)
                error_data = json.loads(error_body.decode("utf-8"))
                error_object = error_data.get("error", {})
                candidate = error_object.get("code") if isinstance(error_object, dict) else None
                allowed_codes = {
                    "model_permission_blocked_org",
                    "model_permission_blocked_project",
                    "model_terms_required",
                    "model_not_found",
                    "model_decommissioned",
                    "invalid_api_key",
                    "organization_not_found",
                }
                if isinstance(candidate, str) and candidate in allowed_codes:
                    safe_code = candidate
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError, TypeError):
                pass
            raise ProviderHTTPError(exc.code, safe_code=safe_code) from None
        except (URLError, TimeoutError, OSError):
            raise RuntimeError("NETWORK_ERROR") from None

        if len(raw) > self._max_response_bytes:
            raise RuntimeError("RESPONSE_TOO_LARGE")

        try:
            data = json.loads(raw.decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
            raise RuntimeError("INVALID_RESPONSE") from None

        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("EMPTY_RESPONSE")
        return content
