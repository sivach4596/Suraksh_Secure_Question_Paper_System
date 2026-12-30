from pathlib import Path
import os
from typing import Literal
from urllib.parse import parse_qs, unquote, urlsplit

from dotenv import dotenv_values, load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent
DEV_ENV_FILE = BACKEND_DIR / ".env.development"
PROD_ENV_FILE = BACKEND_DIR / ".env"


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


def _resolve_settings_env_file() -> tuple[str, Path]:
    """Resolve the active env file deterministically from absolute paths."""
    explicit_env = os.environ.get("APP_ENV")
    if explicit_env is not None and explicit_env.strip():
        env_name = explicit_env.strip().lower()
        return env_name, (DEV_ENV_FILE if env_name == "development" else PROD_ENV_FILE)
    if DEV_ENV_FILE.exists():
        dev_values = dotenv_values(DEV_ENV_FILE)
        if str(dev_values.get("APP_ENV") or "").strip().lower() == "development":
            return "development", DEV_ENV_FILE
    return "production", PROD_ENV_FILE


_requested_environment, _settings_env_file = _resolve_settings_env_file()
if _settings_env_file.exists():
    load_dotenv(dotenv_path=_settings_env_file, override=False)


class Settings(BaseSettings):
    app_env: Literal["development", "production"] = "production"
    storage_dir: str = "./storage"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174"

    supabase_url: str | None = None
    supabase_key: str | None = None
    supabase_bucket: str = "encrypted-papers"
    use_supabase_storage: bool = False

    # POSTGRES_DSN remains the production setting. Development uses only
    # DATABASE_URL from the separate .env.development file.
    postgres_dsn: str | None = None
    database_url: str | None = None
    fabric_audit_url: str = ""
    fabric_enabled: bool = False
    fabric_gateway_url: str = "http://127.0.0.1:4000"
    fabric_internal_api_key: str = ""
    fabric_channel_name: str = "suraksh-channel"
    fabric_chaincode_name: str = "suraksh-audit"
    fabric_timeout_seconds: float = 15.0
    trusted_proxy_cidrs: str = ""
    # Needed to decrypt local development key files used by envelope encryption.
    security_key_provider: Literal["development", "kms"] | None = None
    development_key_secret: str | None = None

    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60

    # Document upload guardrails.
    max_upload_size_bytes: int = 25 * 1024 * 1024

    # Local Jrine/blooms taxonomy classifier (primary classifier, loaded once at startup).
    bloom_model_id: str = "Jrine/blooms"
    bloom_model_dir: str = str(BACKEND_DIR / "models" / "jrine-blooms")
    bloom_model_preload: bool = True
    bloom_max_length: int = 256
    bloom_batch_size: int = 16
    bloom_device: str = "auto"

    # Secondary OpenAI verifier (preserved for future activation; disabled at runtime).
    openai_bloom_enabled: bool = False
    openai_api_key: str | None = None
    openai_model: str = "gpt-5-mini"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_timeout_seconds: float = 25.0
    openai_max_retries: int = 2
    bloom_calibrated_threshold: float = 0.85
    bloom_score_margin_threshold: float = 0.15

    model_config = SettingsConfigDict(
        env_file=str(_settings_env_file),
        env_file_encoding="utf-8",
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
