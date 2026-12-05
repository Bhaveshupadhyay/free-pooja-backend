"""Application settings, read from the environment (and `.env` in development).

Every tunable lives here so behaviour can change per environment without code changes.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, PostgresDsn, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class StorageBackend(StrEnum):
    LOCAL = "local"
    SUPABASE = "supabase"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- App -------------------------------------------------------------------------------
    app_name: str = "free-pooja-api"
    environment: Environment = Environment.LOCAL
    debug: bool = False
    log_level: str = "INFO"
    log_json: bool = False
    api_prefix: str = "/api/v1"
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    # Header carrying the real client IP when behind a proxy/CDN (e.g. "cf-connecting-ip").
    # Leave empty to use the socket peer address (set uvicorn --forwarded-allow-ips instead).
    client_ip_header: str = ""

    # --- Database (Supabase Postgres) -------------------------------------------------------
    # postgresql+psycopg://USER:PASSWORD@HOST:PORT/postgres
    database_url: PostgresDsn = Field(
        default=PostgresDsn("postgresql+psycopg://postgres:postgres@localhost:5432/postgres")
    )
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_timeout_s: float = 10.0
    db_echo: bool = False

    # --- Secrets ----------------------------------------------------------------------------
    # Salt for hashing IPs (and later phone numbers). Must be stable across deploys.
    hash_salt: SecretStr = SecretStr("dev-only-change-me")

    # --- Object storage for voice clips -----------------------------------------------------
    storage_backend: StorageBackend = StorageBackend.LOCAL
    local_storage_dir: Path = Path("./.data/storage")
    supabase_url: str = ""
    supabase_service_role_key: SecretStr = SecretStr("")
    supabase_storage_bucket: str = "recordings"

    # --- Uploads ----------------------------------------------------------------------------
    max_upload_bytes: int = 2 * 1024 * 1024  # a ~12 s voice clip is ~100-300 KB
    allowed_audio_mime_types: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "audio/webm",
            "audio/ogg",
            "audio/mp4",
            "audio/aac",
            "audio/mpeg",
            "audio/wav",
            "audio/x-wav",
        ]
    )

    # --- Abuse protection (design 7.2) ------------------------------------------------------
    max_orders_per_ip_per_hour: int = 5
    turnstile_secret_key: SecretStr = SecretStr("")
    turnstile_site_key: str = ""

    # --- Public config handed to the website ------------------------------------------------
    whatsapp_number: str = ""  # E.164 without "+", e.g. 919876543210
    upi_payee_address: str = ""  # e.g. gauseva@okaxis
    upi_payee_name: str = "Gau Seva"
    dakshina_amounts: Annotated[list[int], NoDecode] = Field(
        default_factory=lambda: [21, 51, 101, 251]
    )
    asset_version: int = 1

    @field_validator("cors_origins", "allowed_audio_mime_types", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("dakshina_amounts", mode="before")
    @classmethod
    def _split_ints(cls, value: object) -> object:
        if isinstance(value, str):
            return [int(item) for item in value.split(",") if item.strip()]
        return value

    @property
    def is_production(self) -> bool:
        return self.environment is Environment.PRODUCTION

    @property
    def captcha_enabled(self) -> bool:
        return bool(self.turnstile_secret_key.get_secret_value())


@lru_cache
def get_settings() -> Settings:
    return Settings()
