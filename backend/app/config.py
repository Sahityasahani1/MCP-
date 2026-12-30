"""Backend Configuration and Settings."""
import os
from pathlib import Path
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    PROJECT_NAME: str = "Autonomous ML Research Agent"
    VERSION: str = "2.0.0"
    
    # Model Provider Selection
    MODEL_PROVIDER: str = os.getenv("MODEL_PROVIDER", "gemini")
    
    # Provider Keys
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    
    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
    GROQ_MODEL: str = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    
    OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    OLLAMA_MODEL: str = os.getenv("OLLAMA_MODEL", "qwen2.5:14b")
    
    # Storage Paths (env-overridable; defaults match Docker volume mounts)
    BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent
    DATA_RAW_DIR: Path = Path(os.getenv("DATA_RAW_DIR", str(BASE_DIR / "data" / "raw")))
    DATA_PROCESSED_DIR: Path = Path(os.getenv("DATA_PROCESSED_DIR", str(BASE_DIR / "processed_data")))

    # Security & Authentication
    API_AUTH_KEY: str = os.getenv("API_AUTH_KEY", "amra-secret-key-2026")
    AUTH_ENABLED: bool = os.getenv("AUTH_ENABLED", "true").lower() in ("true", "1", "yes")
    JWT_SECRET_KEY: str = os.getenv("JWT_SECRET_KEY", "amra-jwt-production-secret-key-2026-v2")
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRATION_DAYS: int = 7

    # Environment & Deployment URLs
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development")
    BACKEND_BASE_URL: str = os.getenv("BACKEND_BASE_URL", "http://127.0.0.1:8000")
    ALLOW_DEV_OAUTH: bool = os.getenv("ALLOW_DEV_OAUTH", "true").lower() in ("true", "1", "yes")

    # Distributed State, Database & Object Storage (Production Scaling)
    DATABASE_URL: str = os.getenv("DATABASE_URL", "")
    REDIS_URL: str = os.getenv("REDIS_URL", "")
    USE_ARQ_WORKER: bool = os.getenv("USE_ARQ_WORKER", "false").lower() in ("true", "1", "yes")
    R2_ENDPOINT_URL: str = os.getenv("R2_ENDPOINT_URL", "")
    R2_ACCESS_KEY_ID: str = os.getenv("R2_ACCESS_KEY_ID", "")
    R2_SECRET_ACCESS_KEY: str = os.getenv("R2_SECRET_ACCESS_KEY", "")
    R2_BUCKET_NAME: str = os.getenv("R2_BUCKET_NAME", "")

    # Zero-Burst Pipeline Concurrency & Rate Limits
    MAX_CONCURRENT_PIPELINE_JOBS: int = int(os.getenv("MAX_CONCURRENT_PIPELINE_JOBS", "3"))
    MAX_JOBS_PER_USER: int = int(os.getenv("MAX_JOBS_PER_USER", "2"))
    PIPELINE_JOB_TIMEOUT_SECONDS: float = float(os.getenv("PIPELINE_JOB_TIMEOUT_SECONDS", "60.0"))
    RATE_LIMIT_CHAT_RPM: int = int(os.getenv("RATE_LIMIT_CHAT_RPM", "30"))
    RATE_LIMIT_UPLOAD_RPH: int = int(os.getenv("RATE_LIMIT_UPLOAD_RPH", "20"))
    MAX_DATASET_DOWNLOAD_MB: int = max(1, int(os.getenv("MAX_DATASET_DOWNLOAD_MB", "250")))

    # Search Accuracy, Discovery Connectors, Cache TTLs & Optional LLM Caps
    DEMO_MODE: bool = os.getenv("DEMO_MODE", "false").lower() in ("true", "1", "yes")
    ENABLE_ARXIV_CONNECTOR: bool = os.getenv("ENABLE_ARXIV_CONNECTOR", "true").lower() in ("true", "1", "yes")
    ENABLE_OPENALEX_CONNECTOR: bool = os.getenv("ENABLE_OPENALEX_CONNECTOR", "true").lower() in ("true", "1", "yes")
    ENABLE_HUGGINGFACE_CONNECTOR: bool = os.getenv("ENABLE_HUGGINGFACE_CONNECTOR", "true").lower() in ("true", "1", "yes")
    ENABLE_KAGGLE_CONNECTOR: bool = os.getenv("ENABLE_KAGGLE_CONNECTOR", "true").lower() in ("true", "1", "yes")
    ENABLE_OPENML_CONNECTOR: bool = os.getenv("ENABLE_OPENML_CONNECTOR", "true").lower() in ("true", "1", "yes")
    ENABLE_UCI_CONNECTOR: bool = os.getenv("ENABLE_UCI_CONNECTOR", "true").lower() in ("true", "1", "yes")
    ENABLE_ZENODO_CONNECTOR: bool = os.getenv("ENABLE_ZENODO_CONNECTOR", "false").lower() in ("true", "1", "yes")
    ENABLE_DATAGOV_CONNECTOR: bool = os.getenv("ENABLE_DATAGOV_CONNECTOR", "false").lower() in ("true", "1", "yes")
    ENABLE_PWC_CONNECTOR: bool = os.getenv("ENABLE_PWC_CONNECTOR", "false").lower() in ("true", "1", "yes")
    ENABLE_LLM_QUERY_PLANNER: bool = os.getenv("ENABLE_LLM_QUERY_PLANNER", "false").lower() in ("true", "1", "yes")
    ENABLE_LLM_RERANK: bool = os.getenv("ENABLE_LLM_RERANK", "false").lower() in ("true", "1", "yes")
    ENABLE_PDF_OCR: bool = os.getenv("ENABLE_PDF_OCR", "false").lower() in ("true", "1", "yes")
    LIVE_SEARCH_CACHE_TTL: int = int(os.getenv("LIVE_SEARCH_CACHE_TTL", "86400"))
    FALLBACK_CACHE_TTL: int = int(os.getenv("FALLBACK_CACHE_TTL", "300"))
    ZERO_RESULT_CACHE_TTL: int = int(os.getenv("ZERO_RESULT_CACHE_TTL", "600"))
    ERROR_CACHE_TTL: int = int(os.getenv("ERROR_CACHE_TTL", "0"))
    SEARCH_RETRY_ATTEMPTS: int = int(os.getenv("SEARCH_RETRY_ATTEMPTS", "3"))
    SEARCH_TIMEOUT_SECONDS: float = float(os.getenv("SEARCH_TIMEOUT_SECONDS", "10.0"))
    MIN_LLM_PLANNER_INPUT_TOKENS: int = int(os.getenv("MIN_LLM_PLANNER_INPUT_TOKENS", "350"))
    MIN_LLM_PLANNER_OUTPUT_TOKENS: int = int(os.getenv("MIN_LLM_PLANNER_OUTPUT_TOKENS", "250"))
    MIN_LLM_RERANK_CANDIDATES: int = int(os.getenv("MIN_LLM_RERANK_CANDIDATES", "10"))
    MIN_LLM_RERANK_TOP: int = int(os.getenv("MIN_LLM_RERANK_TOP", "8"))
    MIN_LLM_PDF_CHUNKS: int = int(os.getenv("MIN_LLM_PDF_CHUNKS", "8"))

    # OAuth 2.0 Identity Providers
    APP_BASE_URL: str = os.getenv("APP_BASE_URL", "http://localhost:3000")
    GOOGLE_CLIENT_ID: str = os.getenv("GOOGLE_CLIENT_ID", "")
    GOOGLE_CLIENT_SECRET: str = os.getenv("GOOGLE_CLIENT_SECRET", "")
    GITHUB_CLIENT_ID: str = os.getenv("GITHUB_CLIENT_ID", "")
    GITHUB_CLIENT_SECRET: str = os.getenv("GITHUB_CLIENT_SECRET", "")
    MICROSOFT_CLIENT_ID: str = os.getenv("MICROSOFT_CLIENT_ID", "")
    MICROSOFT_CLIENT_SECRET: str = os.getenv("MICROSOFT_CLIENT_SECRET", "")

    # Cloudflare DNS & Edge Network
    CLOUDFLARE_API_TOKEN: str = os.getenv("CLOUDFLARE_API_TOKEN", "")
    CLOUDFLARE_ZONE_ID: str = os.getenv("CLOUDFLARE_ZONE_ID", "")
    CLOUDFLARE_ACCOUNT_ID: str = os.getenv("CLOUDFLARE_ACCOUNT_ID", "")
    CLOUDFLARE_DOMAIN: str = os.getenv("CLOUDFLARE_DOMAIN", "amra.ai")
    CLOUDFLARE_DOH_URL: str = os.getenv("CLOUDFLARE_DOH_URL", "https://cloudflare-dns.com/dns-query")
    CLOUDFLARE_DNS_PRIMARY: str = "1.1.1.1"
    CLOUDFLARE_DNS_SECONDARY: str = "1.0.0.1"

    ALLOWED_ORIGINS: list = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3001",
    ]
    CORS_ALLOWED_ORIGINS: str = os.getenv("CORS_ALLOWED_ORIGINS", "")

    def is_production(self) -> bool:
        """Returns True when running with ENVIRONMENT=production."""
        return (self.ENVIRONMENT or "").strip().lower() == "production"

    def get_cors_origins(self) -> list[str]:
        """Returns deduplicated CORS allowed origins.

        In production only explicitly configured origins (APP_BASE_URL and
        CORS_ALLOWED_ORIGINS) are allowed; localhost defaults are excluded.
        """
        origins = [] if self.is_production() else list(self.ALLOWED_ORIGINS)
        if self.APP_BASE_URL:
            origins.append(self.APP_BASE_URL.strip().rstrip("/"))
        for extra in self.CORS_ALLOWED_ORIGINS.split(","):
            cleaned = extra.strip().rstrip("/")
            if cleaned:
                origins.append(cleaned)
        return list(dict.fromkeys(origins))
    
    class Config:
        env_file = ".env"
        extra = "ignore"

    @staticmethod
    def _is_placeholder_secret(value: str) -> bool:
        """Detects template/example secret values that must never be used in production."""
        normalized = (value or "").strip().lower()
        markers = ("replace_with", "replace-with", "your_", "your-", "changeme", "change_me", "change-me", "placeholder")
        return not normalized or any(marker in normalized for marker in markers)

    def validate_production_security(self) -> None:
        """Fails fast on startup if production runs with unsafe defaults or dev flags."""
        if not self.is_production():
            return
        if (
            self.JWT_SECRET_KEY == "amra-jwt-production-secret-key-2026-v2"
            or len(self.JWT_SECRET_KEY) < 24
            or self._is_placeholder_secret(self.JWT_SECRET_KEY)
        ):
            raise RuntimeError("SECURITY ERROR: Set a strong JWT_SECRET_KEY (>=24 chars, not a template placeholder) in production.")
        if (
            self.API_AUTH_KEY == "amra-secret-key-2026"
            or len(self.API_AUTH_KEY) < 16
            or self._is_placeholder_secret(self.API_AUTH_KEY)
        ):
            raise RuntimeError("SECURITY ERROR: Set a strong API_AUTH_KEY (>=16 chars, not a template placeholder) in production.")
        if self.ALLOW_DEV_OAUTH:
            raise RuntimeError("SECURITY ERROR: ALLOW_DEV_OAUTH must be false in production.")
        if not self.AUTH_ENABLED:
            raise RuntimeError("SECURITY ERROR: AUTH_ENABLED must be true in production.")
        if self.DEMO_MODE:
            raise RuntimeError("SECURITY ERROR: DEMO_MODE must be false in production (zero silent fallback).")
        if any(origin.strip() == "*" for origin in self.get_cors_origins()):
            raise RuntimeError("SECURITY ERROR: Wildcard CORS origin '*' is not allowed in production.")

settings = Settings()
