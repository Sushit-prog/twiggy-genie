from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_MCP_URL = "http://127.0.0.1:8000/mcp"
DEFAULT_API_BASE_URL = "http://127.0.0.1:8000"
HIGH_VALUE_THRESHOLD = 2000


def _default_port() -> str:
    return _env("PORT") or "8000"


def default_mcp_url() -> str:
    return _env("TWIGGY_MCP_URL") or f"http://127.0.0.1:{_default_port()}/mcp"


def default_api_base_url() -> str:
    return _env("TWIGGY_API_BASE_URL") or f"http://127.0.0.1:{_default_port()}"
GOOGLE_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
OPENAI_BASE_URL = "https://api.openai.com/v1"


@dataclass(frozen=True)
class AgentConfig:
    mcp_url: str = DEFAULT_MCP_URL
    api_base_url: str = DEFAULT_API_BASE_URL
    llm_provider: str = "deterministic"
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_timeout_seconds: float = 20.0
    input_cost_per_million: float | None = None
    output_cost_per_million: float | None = None
    high_value_threshold: float = HIGH_VALUE_THRESHOLD

    @classmethod
    def from_env(cls) -> AgentConfig:
        provider = (os.environ.get("TWIGGY_LLM_PROVIDER") or "deterministic").strip().lower()
        provider = _resolve_provider(provider)
        base_url = _env("TWIGGY_LLM_BASE_URL")
        model = _env("TWIGGY_LLM_MODEL")
        api_key = _env("TWIGGY_LLM_API_KEY")
        if provider == "google":
            base_url = base_url or GOOGLE_OPENAI_BASE_URL
            api_key = api_key or _env("GOOGLE_API_KEY") or _env("GEMINI_API_KEY")
            model = model or "gemini-2.5-flash"
        elif provider == "openai":
            base_url = base_url or OPENAI_BASE_URL
            api_key = api_key or _env("OPENAI_API_KEY")
            model = model or "gpt-4o-mini"
        elif provider == "openai_compatible":
            api_key = api_key or ""
            if not base_url or not model:
                # A compatible provider needs an endpoint and model; fall back safely.
                provider = "deterministic"
        elif provider == "deterministic":
            base_url = None
            api_key = None
            model = None
        timeout = _float_env("TWIGGY_LLM_TIMEOUT_SECONDS", 20.0)
        return cls(
            mcp_url=default_mcp_url(),
            api_base_url=default_api_base_url(),
            llm_provider=provider,
            llm_base_url=base_url,
            llm_api_key=api_key,
            llm_model=model,
            llm_timeout_seconds=timeout,
            input_cost_per_million=_optional_float_env("TWIGGY_LLM_INPUT_COST_PER_MILLION"),
            output_cost_per_million=_optional_float_env("TWIGGY_LLM_OUTPUT_COST_PER_MILLION"),
            high_value_threshold=float(HIGH_VALUE_THRESHOLD),
        )


def _resolve_provider(value: str) -> str:
    if value in {"deterministic", "local", "rule"}:
        return "deterministic"
    if value in {"openai", "openai_compatible", "google", "gemini"}:
        if value == "gemini":
            return "google"
        return value
    if value in {"auto", ""}:
        if _env("TWIGGY_LLM_API_KEY") and _env("TWIGGY_LLM_BASE_URL") and _env("TWIGGY_LLM_MODEL"):
            return "openai_compatible"
        if _env("OPENAI_API_KEY"):
            return "openai"
        if _env("GOOGLE_API_KEY") or _env("GEMINI_API_KEY"):
            return "google"
        return "deterministic"
    return "deterministic"


def _env(name: str) -> str | None:
    value = os.environ.get(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _float_env(name: str, default: float) -> float:
    raw = _env(name)
    try:
        value = float(raw) if raw is not None else default
    except ValueError:
        return default
    return value if value > 0 else default


def _optional_float_env(name: str) -> float | None:
    raw = _env(name)
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value >= 0 else None
