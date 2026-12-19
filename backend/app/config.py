from pathlib import Path
import os
from typing import Literal
from urllib.parse import parse_qs, unquote, urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


def validate_development_database_url(database_url: str) -> str:
    """Accept only loopback PostgreSQL URLs for a clearly named dev database."""
    try:
        parsed = urlsplit(database_url)
        host = (parsed.hostname or "").lower()
        database_name = unquote(parsed.path.lstrip("/"))
        query = parse_qs(parsed.query)
    except (TypeError, ValueError) as exc:
        raise ValueError("Development DATABASE_URL must be a local PostgreSQL URL.") from exc

    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError("Development DATABASE_URL must use PostgreSQL.")
    if host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Development database must use a loopback host.")
    if not database_name.endswith("_dev"):
        raise ValueError("Development database name must end in _dev.")
    if any(key.lower() in {"host", "hostaddr", "service"} for key in query):
        raise ValueError("Development DATABASE_URL cannot override its local host.")
    return database_url


# APP_ENV must be set in the process environment to select the isolated local
# settings file. The existing backend/.env remains the production configuration.
_requested_environment = os.environ.get("APP_ENV", "production").strip().lower()
_settings_env_file = BASE_DIR / (
    ".env.development" if _requested_environment == "development" else ".env"
)


class Settings(BaseSettings):
    app_env: Literal["development", "production"] = "production"
    storage_dir: str = "./storage"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    supabase_url: str | None = None
    supabase_key: str | None = None
    supabase_bucket: str = "encrypted-papers"

    # POSTGRES_DSN remains the production setting. Development uses only
    # DATABASE_URL from the separate .env.development file.
    postgres_dsn: str | None = None
    database_url: str | None = None
    fabric_audit_url: str = ""
    trusted_proxy_cidrs: str = ""
    # Needed to decrypt local development key files used by envelope encryption.
    development_key_secret: str | None = None

    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60

    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.8-flash"
    gemini_verifier_model: str = "gemini-3.6-flash"
    gemini_fallback_model: str | None = None
    gemini_timeout_seconds: int = 45
    gemini_connect_timeout_seconds: float = 8.0
    gemini_readiness_timeout_seconds: float = 15.0
    gemini_readiness_total_deadline_seconds: float = 20.0
    gemini_readiness_cache_seconds: float = 15.0
    gemini_request_retries: int = 1
    gemini_max_attempts: int = 3
    gemini_total_request_deadline_seconds: float = 60.0
    gemini_circuit_failure_threshold: int = 3
    gemini_circuit_cooldown_seconds: float = 30.0
    gemini_circuit_max_cooldown_seconds: float = 300.0
    bloom_confidence_threshold: float = 0.78
    bloom_min_confidence_margin: float = 0.15
    bloom_max_reclassifications: int = 1
    bloom_distribution_weights: dict[str, float] = Field(default_factory=lambda: {
        "Remember": 10, "Understand": 20, "Apply": 30,
        "Analyze": 20, "Evaluate": 10, "Create": 10,
    })

    @field_validator("gemini_api_key", mode="before")
    @classmethod
    def normalize_gemini_api_key(cls, value):
        if value is None:
            return None
        value = str(value).strip()
        return value or None

    model_config = SettingsConfigDict(
        env_file=_settings_env_file,
        extra="ignore",
    )

    def model_post_init(self, __context) -> None:
        if self.app_env == "development":
            if not self.database_url:
                raise ValueError("DATABASE_URL is required in development.")
            validate_development_database_url(self.database_url)
            return

        if not self.postgres_dsn:
            raise ValueError("POSTGRES_DSN is required in production.")
        if not self.supabase_url or not self.supabase_key:
            raise ValueError("SUPABASE_URL and SUPABASE_KEY are required in production.")

    @property
    def database_dsn(self) -> str:
        if self.app_env == "development":
            if not self.database_url:
                raise RuntimeError("Development DATABASE_URL is not configured.")
            return validate_development_database_url(self.database_url)
        if not self.postgres_dsn:
            raise RuntimeError("Production POSTGRES_DSN is not configured.")
        return self.postgres_dsn


settings = Settings()
