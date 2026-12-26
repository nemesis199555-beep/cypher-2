"""Environment-driven registration for multiple OpenAI-compatible model providers."""
from __future__ import annotations

import os
import re
from collections.abc import Mapping

from .model_router import ModelRouter, ModelSpec
from .providers.openai_compatible import OpenAICompatibleAdapter
from .providers.anthropic import AnthropicMessagesAdapter
from .providers.gemini import GeminiGenerateContentAdapter


_PROVIDER_ID = re.compile(r"^[A-Z][A-Z0-9_]{0,31}$")
_CAPABILITY = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


class ModelProviderConfigError(ValueError):
    """Provider environment configuration is invalid."""


def build_model_router_from_env(
    environ: Mapping[str, str] | None = None,
) -> ModelRouter:
    """Register providers listed in CYPHER_MODEL_PROVIDERS.

    For each comma-separated ID (for example PRIMARY,BACKUP), configure:
      CYPHER_MODEL_<ID>_BASE_URL
      CYPHER_MODEL_<ID>_NAME
      CYPHER_MODEL_<ID>_API_KEY_ENV
      CYPHER_MODEL_<ID>_PROTOCOL (openai-compatible, local-openai-compatible, anthropic, or gemini)
      CYPHER_MODEL_<ID>_CAPABILITIES (optional, comma-separated)
      CYPHER_MODEL_<ID>_PRIORITY (optional integer)

    API key values are never read into this configuration object; adapters read
    the named secret environment variable only when a request is made.
    """
    values = os.environ if environ is None else environ
    router = ModelRouter()
    raw_ids = values.get("CYPHER_MODEL_PROVIDERS", "").strip()
    # Hosted inference can incur charges. Hugging Face's token alone (or an
    # ordinary provider opt-in) must never be treated as proof of free quota.
    # Require a separate, explicit billing acknowledgement before registering it.
    if not raw_ids:
        return router

    provider_ids = [item.strip().upper() for item in raw_ids.split(",")]
    if any(not _PROVIDER_ID.fullmatch(item) for item in provider_ids):
        raise ModelProviderConfigError("CYPHER_MODEL_PROVIDERS contains an invalid provider ID.")
    if len(set(provider_ids)) != len(provider_ids):
        raise ModelProviderConfigError("CYPHER_MODEL_PROVIDERS contains duplicate IDs.")

    for index, provider_id in enumerate(provider_ids):
        prefix = f"CYPHER_MODEL_{provider_id}_"
        if provider_id == "HUGGINGFACE":
            allow_paid = values.get(
                "CYPHER_MODEL_HUGGINGFACE_ALLOW_PAID", ""
            ).strip().lower()
            if allow_paid not in {"1", "true", "yes", "on"}:
                raise ModelProviderConfigError(
                    "Hugging Face Inference Providers may incur charges; "
                    "verify a no-cost quota or explicitly accept possible billing "
                    "with CYPHER_MODEL_HUGGINGFACE_ALLOW_PAID=true."
                )
        if provider_id == "SAMBANOVA":
            free_tier_confirmed = values.get(
                "CYPHER_MODEL_SAMBANOVA_FREE_TIER_CONFIRMED", ""
            ).strip().lower()
            if free_tier_confirmed not in {"1", "true", "yes", "on"}:
                raise ModelProviderConfigError(
                    "SambaNova Free Tier applies only when no payment method is "
                    "linked to the account. Confirm that condition and set "
                    "CYPHER_MODEL_SAMBANOVA_FREE_TIER_CONFIRMED=true."
                )
        is_huggingface_default = provider_id == "HUGGINGFACE" and not values.get(prefix + "BASE_URL", "").strip()
        is_sambanova_default = provider_id == "SAMBANOVA" and not values.get(prefix + "BASE_URL", "").strip()
        base_url = values.get(
            prefix + "BASE_URL",
            "https://router.huggingface.co/v1" if is_huggingface_default
            else "https://api.sambanova.ai/v1" if is_sambanova_default
            else "",
        ).strip()
        model_name = values.get(
            prefix + "NAME",
            "deepseek-ai/DeepSeek-V4.1-Flash-1214" if is_huggingface_default
            else "gpt-oss-120b" if is_sambanova_default
            else "",
        ).strip()
        api_key_env = values.get(
            prefix + "API_KEY_ENV",
            "HF_TOKEN" if is_huggingface_default
            else "SAMBANOVA_API_KEY" if is_sambanova_default
            else "",
        ).strip()
        raw_capabilities = values.get(
            prefix + "CAPABILITIES", "general,planning,coding,research"
        )
        capabilities = frozenset(
            item.strip().lower() for item in raw_capabilities.split(",") if item.strip()
        )
        try:
            priority = int(values.get(prefix + "PRIORITY", str(len(provider_ids) - index)))
        except ValueError:
            raise ModelProviderConfigError(
                f"{prefix}PRIORITY must be an integer."
            ) from None

        protocol = values.get(prefix + "PROTOCOL", "openai-compatible").strip().lower()
        if not base_url or not model_name or (not api_key_env and protocol != "local-openai-compatible"):
            raise ModelProviderConfigError(
                f"{prefix}BASE_URL and NAME are required; API_KEY_ENV is required except for loopback local providers."
            )
        if not capabilities or any(not _CAPABILITY.fullmatch(item) for item in capabilities):
            raise ModelProviderConfigError(f"{prefix}CAPABILITIES contains an invalid value.")
        adapter_types = {
            "openai-compatible": OpenAICompatibleAdapter,
            "local-openai-compatible": OpenAICompatibleAdapter,
            "anthropic": AnthropicMessagesAdapter,
            "gemini": GeminiGenerateContentAdapter,
        }
        adapter_type = adapter_types.get(protocol)
        if adapter_type is None:
            raise ModelProviderConfigError(
                f"{prefix}PROTOCOL must be openai-compatible, local-openai-compatible, anthropic, or gemini."
            )
        adapter = adapter_type(
            base_url=base_url,
            model=model_name,
            api_key_env=None if protocol == "local-openai-compatible" and not api_key_env else api_key_env,
            **({"allow_local_http": True} if protocol == "local-openai-compatible" else {}),
        )
        router.register(
            ModelSpec(
                provider=provider_id.lower(),
                model=model_name,
                capabilities=capabilities,
                adapter=adapter,
                priority=priority,
            )
        )
    return router
