"""Environment-backed discovery configuration shared cleanly across MCP tools.

Reads exclusively from environment variables (no dependency on backend.app.config)
so the MCP server stays strictly decoupled while resolving identical defaults.
"""

import os
from dataclasses import dataclass


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class DiscoveryConfig:
    """Immutable snapshot of discovery, connector, caching, and LLM cap settings."""

    # Safe fallback posture: never serve mock/synthetic data silently unless explicitly enabled
    DEMO_MODE: bool = False

    # Source connector flags
    ENABLE_ARXIV_CONNECTOR: bool = True
    ENABLE_OPENALEX_CONNECTOR: bool = True
    ENABLE_HUGGINGFACE_CONNECTOR: bool = True
    ENABLE_KAGGLE_CONNECTOR: bool = True
    ENABLE_OPENML_CONNECTOR: bool = True
    ENABLE_UCI_CONNECTOR: bool = True
    ENABLE_ZENODO_CONNECTOR: bool = False
    ENABLE_DATAGOV_CONNECTOR: bool = False
    ENABLE_PWC_CONNECTOR: bool = False

    # Optional intelligence / PDF extraction flags (disabled by default for zero token waste)
    ENABLE_LLM_QUERY_PLANNER: bool = False
    ENABLE_LLM_RERANK: bool = False
    ENABLE_PDF_OCR: bool = False
    ENABLE_PDF_EMBEDDINGS: bool = False
    ENABLE_LLM_PAPER_INSIGHTS: bool = False

    # Separated cache TTLs (seconds)
    LIVE_SEARCH_CACHE_TTL: int = 86400
    FALLBACK_CACHE_TTL: int = 300
    ZERO_RESULT_CACHE_TTL: int = 600
    ERROR_CACHE_TTL: int = 0
    LLM_CACHE_TTL: int = 86400
    PDF_CACHE_TTL: int = 604800

    # Transport retries, timeouts & arXiv politeness
    SEARCH_RETRY_ATTEMPTS: int = 3
    SEARCH_TIMEOUT_SECONDS: float = 10.0
    ARXIV_MIN_INTERVAL_SECONDS: float = 1.0
    PDF_MAX_PAGES: int = 20
    PDF_MAX_CHARS: int = 25000
    PDF_MAX_BYTES: int = 20 * 1024 * 1024
    PDF_ALLOWED_EXTRA_DOMAINS: str = ""

    # Token & batch caps for optional LLM features
    MIN_LLM_PLANNER_INPUT_TOKENS: int = 350
    MIN_LLM_PLANNER_OUTPUT_TOKENS: int = 250
    MIN_LLM_RERANK_CANDIDATES: int = 10
    MIN_LLM_RERANK_TOP: int = 8
    MIN_LLM_PDF_CHUNKS: int = 8

    @classmethod
    def from_env(cls) -> "DiscoveryConfig":
        """Loads settings freshly from os.environ so runtime overrides apply immediately."""
        return cls(
            DEMO_MODE=_env_bool("DEMO_MODE", False),
            ENABLE_ARXIV_CONNECTOR=_env_bool("ENABLE_ARXIV_CONNECTOR", True),
            ENABLE_OPENALEX_CONNECTOR=_env_bool("ENABLE_OPENALEX_CONNECTOR", True),
            ENABLE_HUGGINGFACE_CONNECTOR=_env_bool("ENABLE_HUGGINGFACE_CONNECTOR", True),
            ENABLE_KAGGLE_CONNECTOR=_env_bool("ENABLE_KAGGLE_CONNECTOR", True),
            ENABLE_OPENML_CONNECTOR=_env_bool("ENABLE_OPENML_CONNECTOR", True),
            ENABLE_UCI_CONNECTOR=_env_bool("ENABLE_UCI_CONNECTOR", True),
            ENABLE_ZENODO_CONNECTOR=_env_bool("ENABLE_ZENODO_CONNECTOR", False),
            ENABLE_DATAGOV_CONNECTOR=_env_bool("ENABLE_DATAGOV_CONNECTOR", False),
            ENABLE_PWC_CONNECTOR=_env_bool("ENABLE_PWC_CONNECTOR", False),
            ENABLE_LLM_QUERY_PLANNER=_env_bool("ENABLE_LLM_QUERY_PLANNER", False),
            ENABLE_LLM_RERANK=_env_bool("ENABLE_LLM_RERANK", False),
            ENABLE_PDF_OCR=_env_bool("ENABLE_PDF_OCR", False),
            ENABLE_PDF_EMBEDDINGS=_env_bool("ENABLE_PDF_EMBEDDINGS", False),
            ENABLE_LLM_PAPER_INSIGHTS=_env_bool("ENABLE_LLM_PAPER_INSIGHTS", False),
            LIVE_SEARCH_CACHE_TTL=max(0, _env_int("LIVE_SEARCH_CACHE_TTL", 86400)),
            FALLBACK_CACHE_TTL=max(0, _env_int("FALLBACK_CACHE_TTL", 300)),
            ZERO_RESULT_CACHE_TTL=max(0, _env_int("ZERO_RESULT_CACHE_TTL", 600)),
            ERROR_CACHE_TTL=max(0, _env_int("ERROR_CACHE_TTL", 0)),
            LLM_CACHE_TTL=max(0, _env_int("LLM_CACHE_TTL", 86400)),
            PDF_CACHE_TTL=max(0, _env_int("PDF_CACHE_TTL", 604800)),
            SEARCH_RETRY_ATTEMPTS=max(1, min(6, _env_int("SEARCH_RETRY_ATTEMPTS", 3))),
            SEARCH_TIMEOUT_SECONDS=max(1.0, min(60.0, _env_float("SEARCH_TIMEOUT_SECONDS", 10.0))),
            ARXIV_MIN_INTERVAL_SECONDS=max(0.0, _env_float("ARXIV_MIN_INTERVAL_SECONDS", 1.0)),
            PDF_MAX_PAGES=max(1, min(100, _env_int("PDF_MAX_PAGES", 20))),
            PDF_MAX_CHARS=max(1000, _env_int("PDF_MAX_CHARS", 25000)),
            PDF_MAX_BYTES=max(1024 * 1024, _env_int("PDF_MAX_BYTES", 20 * 1024 * 1024)),
            PDF_ALLOWED_EXTRA_DOMAINS=os.getenv("PDF_ALLOWED_EXTRA_DOMAINS", ""),
            MIN_LLM_PLANNER_INPUT_TOKENS=max(50, _env_int("MIN_LLM_PLANNER_INPUT_TOKENS", 350)),
            MIN_LLM_PLANNER_OUTPUT_TOKENS=max(50, _env_int("MIN_LLM_PLANNER_OUTPUT_TOKENS", 250)),
            MIN_LLM_RERANK_CANDIDATES=max(1, _env_int("MIN_LLM_RERANK_CANDIDATES", 10)),
            MIN_LLM_RERANK_TOP=max(1, _env_int("MIN_LLM_RERANK_TOP", 8)),
            MIN_LLM_PDF_CHUNKS=max(1, _env_int("MIN_LLM_PDF_CHUNKS", 8)),
        )


def get_discovery_config() -> DiscoveryConfig:
    """Returns the current env-backed discovery configuration."""
    return DiscoveryConfig.from_env()
