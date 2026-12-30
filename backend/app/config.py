"""Application settings, loaded from environment variables (and `.env` in development)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_USER_AGENT = "JapanLifeNaviBot/0.1 (+https://github.com/neupanemadan/japan-life-navi)"


class Settings(BaseSettings):
    # `.env` is read from the repo root (when run from backend/) or the current directory.
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    app_env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
    log_json: bool = True

    database_url: str = "postgresql+asyncpg://jln:jln@localhost:5432/jln"
    redis_url: str = "redis://localhost:6379/0"

    ready_check_timeout_seconds: float = 2.0

    # Crawling (docs/PROJECT_PLAN.md §7.2). The delay can be raised but never below 3 s.
    crawl_user_agent: str = Field(default=DEFAULT_USER_AGENT, min_length=10)
    crawl_delay_seconds: float = Field(default=3.0, ge=3.0)
    crawl_timeout_seconds: float = Field(default=15.0, gt=0)
    crawl_max_retries: int = Field(default=3, ge=0, le=5)
    crawl_max_bytes: int = Field(default=20 * 1024 * 1024, gt=0)
    # Hour (Tokyo time, 0-23) of the daily crawl run by the worker's cron.
    crawl_daily_hour: int = Field(default=5, ge=0, le=23)
    storage_dir: Path = Path("storage")
    # Life-event rules (ADR-010). The default is the repo's data/life_events.
    life_events_dir: Path = Path(__file__).resolve().parents[2] / "data" / "life_events"

    # Embeddings (docs/PROJECT_PLAN.md §7.5, ADR-005). Ollama runs the model locally, for free.
    embedding_provider: Literal["ollama"] = "ollama"
    embedding_model: str = "bge-m3"
    embedding_url: str = "http://localhost:11434"
    embedding_batch_size: int = Field(default=16, ge=1, le=256)
    embedding_timeout_seconds: float = Field(default=120.0, gt=0)
    # A search waits at most this long for the query embedding, then uses keywords only.
    search_embedding_timeout_seconds: float = Field(default=10.0, gt=0)

    # LLM (ADR-007). A free local model in Ollama by default; an API provider can be added.
    llm_provider: Literal["ollama"] = "ollama"
    llm_model: str = "qwen2.5:7b"
    llm_url: str = "http://localhost:11434"
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    # Price of the LLM per 1,000 tokens (prompt + output); 0 for the local model.
    llm_cost_per_1k_tokens: float = Field(default=0.0, ge=0)
    # Planner limits per run (plan §10, ADR-012).
    agent_max_tool_calls: int = Field(default=12, ge=1)
    agent_max_seconds: float = Field(default=60.0, gt=0)
    agent_max_cost_usd: float = Field(default=0.05, ge=0)
    # English questions are rewritten into a Japanese search query (plan §8.1).
    query_rewrite: bool = True
    # none: hybrid order; local: the local LLM reorders the top passages (ADR-007).
    reranker: Literal["none", "local"] = "none"
    # Cited answers (ADR-008): check each claim against its passages; re-check cited pages
    # older than 6 hours on the official site before answering.
    citation_check: bool = True
    freshness_check: bool = True

    # Auth (plan §13, ADR-014). Tokens are checked against the issuer's public keys (JWKS).
    # AUTH_ENABLED=false gives every request a local "dev" user; refused when APP_ENV=prod.
    # Public URL of this app; the MCP resource is <public_base_url>/mcp (ADR-015)
    public_base_url: str = "http://localhost:8000"
    audit_hash_key: str = ""  # HMAC key for MCP audit argument hashes; set it in production
    auth_enabled: bool = True
    oidc_issuer: str = "http://localhost:8180/realms/jln"
    oidc_audience: str = "japan-life-navi-api"
    oidc_jwks_url: str = ""  # default: <issuer>/protocol/openid-connect/certs
    # Rate limits (token bucket per minute) and the daily question cap (Tokyo days).
    rate_limit_per_minute: int = Field(default=30, ge=1)
    client_rate_limit_per_minute: int = Field(default=300, ge=1)
    daily_question_limit: int = Field(default=50, ge=1)

    @property
    def jwks_url(self) -> str:
        return self.oidc_jwks_url or f"{self.oidc_issuer}/protocol/openid-connect/certs"

    @field_validator("crawl_user_agent", mode="before")
    @classmethod
    def default_if_blank(cls, value: object) -> object:
        return DEFAULT_USER_AGENT if value in (None, "") else value

    @field_validator(
        "embedding_model",
        "llm_provider",
        "llm_model",
        "reranker",
        "oidc_issuer",
        "oidc_audience",
        "public_base_url",
        "daily_question_limit",
        "rate_limit_per_minute",
        "client_rate_limit_per_minute",
        mode="before",
    )
    @classmethod
    def default_if_empty(cls, value: object, info: ValidationInfo) -> object:
        """A blank value in .env (e.g. `LLM_MODEL=`) means the default, not an empty string."""
        if value in (None, ""):
            return cls.model_fields[info.field_name or ""].default
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
