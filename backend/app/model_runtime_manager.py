"""Owner-configured local model runtime discovery and health checks."""
from __future__ import annotations

import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

_RUNTIME_ID = re.compile(r"^[A-Z][A-Z0-9_]{0,31}$")
_MAX_RESPONSE_BYTES = 64 * 1024
_MAX_MODELS = 50
_MAX_CONFIGURED_RUNTIMES = 8


class RuntimeConfigurationError(ValueError):
    """A local runtime endpoint is unsafe or malformed."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ModelRuntimeManager:
    """Inspect only explicitly configured loopback OpenAI-compatible runtimes."""

    def __init__(self, environ=None, *, opener_factory=None, timeout=3.0):
        self._env = os.environ if environ is None else environ
        self._opener_factory = opener_factory or (lambda: build_opener(_NoRedirect()))
        self._timeout = min(max(float(timeout), 0.5), 5.0)

    def configured(self) -> list[dict]:
        raw = self._env.get("CYPHER_RUNTIME_ENDPOINTS", "")
        if not raw.strip():
            return []
        ids = [part.strip().upper() for part in raw.split(",")]
        if any(not _RUNTIME_ID.fullmatch(item) for item in ids) or len(set(ids)) != len(ids):
            raise RuntimeConfigurationError("CYPHER_RUNTIME_ENDPOINTS contains invalid or duplicate IDs.")
        if len(ids) > _MAX_CONFIGURED_RUNTIMES:
            raise RuntimeConfigurationError(
                f"CYPHER_RUNTIME_ENDPOINTS may contain at most {_MAX_CONFIGURED_RUNTIMES} runtimes."
            )
        endpoints = []
        for runtime_id in ids:
            prefix = f"CYPHER_RUNTIME_{runtime_id}_"
            name = self._env.get(prefix + "NAME", runtime_id.lower()).strip()
            base_url = self._env.get(prefix + "BASE_URL", "").strip()
            if not name or len(name) > 80:
                raise RuntimeConfigurationError(f"{prefix}NAME is invalid.")
            endpoints.append({
                "id": runtime_id.lower(),
                "name": name,
                "base_url": self._validate_base_url(base_url),
            })
        return endpoints

    @staticmethod
    def _validate_base_url(value: str) -> str:
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError:
            raise RuntimeConfigurationError("Runtime endpoint URL is malformed.") from None
        if (
            parsed.scheme != "http"
            or parsed.username is not None
            or parsed.password is not None
            or not parsed.hostname
            or parsed.query
            or parsed.fragment
            or parsed.path not in ("", "/v1", "/v1/")
        ):
            raise RuntimeConfigurationError("Runtime endpoints must be plain HTTP loopback URLs ending at /v1.")
        host = parsed.hostname.lower()
        if host != "localhost":
            try:
                if not ipaddress_is_loopback(host):
                    raise RuntimeConfigurationError("Runtime endpoint must use a loopback address.")
            except ValueError:
                raise RuntimeConfigurationError("Runtime endpoint host is invalid.") from None
        if port is not None and not 1 <= port <= 65535:
            raise RuntimeConfigurationError("Runtime endpoint port is invalid.")
        path = "/v1"
        return urlunsplit(("http", parsed.netloc, path, "", ""))

    def status(self) -> dict:
        results = []
        for endpoint in self.configured():
            item = {
                "runtime_id": endpoint["id"],
                "name": endpoint["name"],
                "endpoint_type": "local-loopback-openai-compatible",
                "healthy": False,
                "status": "unavailable",
                "models": [],
            }
            try:
                request = Request(endpoint["base_url"] + "/models", headers={"Accept": "application/json"})
                with self._opener_factory().open(request, timeout=self._timeout) as response:
                    if getattr(response, "status", 200) != 200:
                        raise RuntimeError("Runtime returned a non-success status.")
                    payload = response.read(_MAX_RESPONSE_BYTES + 1)
                if len(payload) > _MAX_RESPONSE_BYTES:
                    raise RuntimeError("Runtime response exceeded the size limit.")
                data = json.loads(payload.decode("utf-8"))
                if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                    raise RuntimeError("Runtime returned an invalid model list.")
                models = []
                for model in data["data"][:_MAX_MODELS]:
                    if not isinstance(model, dict) or not isinstance(model.get("id"), str):
                        continue
                    entry = {"id": model["id"][:200]}
                    if isinstance(model.get("owned_by"), str):
                        entry["owned_by"] = model["owned_by"][:80]
                    meta = model.get("meta")
                    if isinstance(meta, dict):
                        for key in ("n_ctx_train", "n_params", "size"):
                            value = meta.get(key)
                            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                                entry[key] = value
                    architecture = model.get("architecture")
                    if isinstance(architecture, dict):
                        for key in ("input_modalities", "output_modalities"):
                            values = architecture.get(key)
                            if isinstance(values, list):
                                entry[key] = [v[:40] for v in values[:12] if isinstance(v, str)]
                    models.append(entry)
                item.update({"healthy": True, "status": "healthy", "models": models})
            except (HTTPError, URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError, RuntimeError):
                item["status"] = "unavailable_or_invalid_response"
            except Exception:
                item["status"] = "unavailable_or_invalid_response"
            results.append(item)
        return {"configured": len(results), "healthy": sum(1 for x in results if x["healthy"]), "runtimes": results}


def ipaddress_is_loopback(host: str) -> bool:
    import ipaddress
    return ipaddress.ip_address(host).is_loopback
