"""Application settings, loaded from environment variables (and `.env` in development)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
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

    # Embeddings (docs/PROJECT_PLAN.md §7.5, ADR-005). Ollama runs the model locally, for free.
    embedding_provider: Literal["ollama"] = "ollama"
    embedding_model: str = "bge-m3"
    embedding_url: str = "http://localhost:11434"
    embedding_batch_size: int = Field(default=16, ge=1, le=256)
    embedding_timeout_seconds: float = Field(default=120.0, gt=0)
    # A search waits at most this long for the query embedding, then uses keywords only.
    search_embedding_timeout_seconds: float = Field(default=10.0, gt=0)

    @field_validator("crawl_user_agent", mode="before")
    @classmethod
    def default_if_blank(cls, value: object) -> object:
        return DEFAULT_USER_AGENT if value in (None, "") else value

    @field_validator("embedding_model", mode="before")
    @classmethod
    def default_model_if_blank(cls, value: object) -> object:
        return "bge-m3" if value in (None, "") else value


@lru_cache
def get_settings() -> Settings:
    return Settings()
