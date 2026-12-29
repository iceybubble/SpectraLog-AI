from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", env_prefix="SPECTRALOG_", extra="ignore")

    app_name: str = "SpectraLog AI"
    api_prefix: str = "/api/v1"
    cors_origins: list[str] = ["*"]

    # Elasticsearch (required): logs-spectralog, alerts-spectralog
    elasticsearch_url: str = "http://localhost:9200"
    elasticsearch_username: str | None = None
    elasticsearch_password: str | None = None
    elasticsearch_verify_certs: bool = True
    elasticsearch_ca_certs: str | None = None
    elasticsearch_wait_seconds: int = 60
    index_prefix: str = ""

    # MongoDB (required): cases, chain-of-custody records, audit trail, users
    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_database: str = "spectralog"

    # Detection / collectors
    detection_enabled: bool = True
    ingest_api_key: str | None = None  # optional X-API-Key accepted from collectors when auth is enabled

    # Demo data
    seed_demo_data: bool = True
    seed_log_count: int = 1500
    seed_days: int = 7

    # ML engine
    model_dir: str = str(BASE_DIR / "data" / "models")
    anomaly_contamination: float = 0.04
    anomaly_threshold: float = 0.55

    # Auth (disabled by default so the existing frontend works without a login screen)
    auth_enabled: bool = False
    jwt_secret: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 480
    admin_password: str = "admin123"
    analyst_password: str = "analyst123"
    viewer_password: str = "viewer123"

    # LLM copilot (any OpenAI-compatible endpoint). Falls back to a built-in template engine.
    llm_api_key: str | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 30.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
