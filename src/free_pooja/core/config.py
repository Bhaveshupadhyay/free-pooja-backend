"""Application settings, read from the environment (and `.env` in development).

Every tunable lives here so behaviour can change per environment without code changes.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_network
from pathlib import Path
from typing import Annotated, Self
from urllib.parse import parse_qs, urlsplit

from pydantic import Field, PostgresDsn, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from free_pooja.domain.enums import DakshinaChoice

_DEV_HASH_SALT = "dev-only-change-me"
_MIN_HASH_SALT_LENGTH = 32
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class StorageBackend(StrEnum):
    LOCAL = "local"
    R2 = "r2"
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
    # Local dev defaults. Production must set the website's origin(s) explicitly.
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    # Header carrying the real client IP when behind a proxy/CDN (e.g. "cf-connecting-ip"
    # or "x-forwarded-for"). It is believed only when the socket peer is in
    # TRUSTED_PROXIES; otherwise the peer address itself is the client IP.
    client_ip_header: str = ""
    trusted_proxies: Annotated[list[IPv4Network | IPv6Network], NoDecode] = Field(
        default_factory=list
    )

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
    # Production refuses to start with the default or a short value.
    hash_salt: SecretStr = SecretStr(_DEV_HASH_SALT)

    # --- Object storage for voice clips -----------------------------------------------------
    # "local" writes to the container's disk, which is lost when the container is
    # replaced; production must use "r2" or "supabase".
    storage_backend: StorageBackend = StorageBackend.LOCAL
    local_storage_dir: Path = Path("./.data/storage")
    # Cloudflare R2 (S3 API). A *private* bucket for the clips; the access key comes
    # from an R2 API token with Object Read & Write on that bucket only.
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: SecretStr = SecretStr("")
    r2_bucket: str = "pooja-recordings"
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
    max_anonymous_events_per_ip_per_hour: int = 300
    turnstile_secret_key: SecretStr = SecretStr("")
    turnstile_site_key: str = ""

    # --- Public config handed to the website ------------------------------------------------
    whatsapp_number: str = ""  # E.164 without "+", e.g. 919876543210
    upi_payee_address: str = ""  # e.g. gauseva@okaxis
    upi_payee_name: str = "Gau Seva"
    # The exact upi://pay link inside a payee's own QR code (e.g. a signed Paytm merchant
    # QR). When set, the site shows this QR and opens this link unchanged instead of
    # building one: editing a signed link (adding an amount) makes UPI apps refuse it.
    upi_qr_payload: str = ""
    # The three UPI values above can be changed without a redeploy in the site_settings
    # table; a value set there wins. GET /config reads the table at most this often.
    site_settings_cache_seconds: float = Field(default=30.0, ge=0)
    dakshina_amounts: Annotated[list[int], NoDecode] = Field(
        default_factory=lambda: [21, 51, 101, 251]
    )
    asset_version: int = 1
    # Public base URL of the Pandit videos, version folder included (an R2 bucket on a
    # custom domain, e.g. https://media.example.com/v1). The site plays
    # `{media_base_url}/clips/<id>.mp4`. Don't use
    # the bucket's r2.dev URL in production: it is rate-limited and uncached.
    media_base_url: str = ""

    @field_validator("cors_origins", "allowed_audio_mime_types", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("cors_origins")
    @classmethod
    def _origins_only(cls, value: list[str]) -> list[str]:
        """Browsers send `Origin: scheme://host[:port]` and CORS matches it exactly, so
        an entry with a path, query or fragment would never match. A bare trailing "/"
        is dropped; anything else is a startup error."""
        origins: list[str] = []
        for entry in value:
            if entry == "*":
                origins.append(entry)
                continue
            parts = urlsplit(entry)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or parts.path not in {"", "/"}
                or parts.query
                or parts.fragment
                or parts.username
                or parts.password
            ):
                raise ValueError(
                    f"{entry!r} is not an origin; use scheme://host[:port], e.g. "
                    "https://pooja.example"
                )
            origins.append(f"{parts.scheme}://{parts.netloc}".lower())
        return origins

    @field_validator("media_base_url")
    @classmethod
    def _media_url(cls, value: str) -> str:
        if not value:
            return value
        parts = urlsplit(value.strip())
        try:
            _ = parts.port  # raises ValueError for a non-numeric or out-of-range port
        except ValueError:
            raise ValueError(f"{value!r} has an invalid port") from None
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.query
            or parts.fragment
            or "@" in parts.netloc
        ):
            raise ValueError(f"{value!r} is not a base URL like https://media.example.com/v1")
        # Normalised, so the production check below can compare plain strings.
        return f"{parts.scheme}://{parts.netloc.lower()}{parts.path}".rstrip("/")

    @field_validator("upi_qr_payload")
    @classmethod
    def _upi_payload(cls, value: str) -> str:
        return check_upi_qr_payload(value)

    @field_validator("dakshina_amounts", mode="before")
    @classmethod
    def _split_ints(cls, value: object) -> object:
        if isinstance(value, str):
            return [int(item) for item in value.split(",") if item.strip()]
        return value

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _split_networks(cls, value: object) -> object:
        if isinstance(value, str):
            return [ip_network(item.strip()) for item in value.split(",") if item.strip()]
        return value

    @field_validator("dakshina_amounts")
    @classmethod
    def _amounts_are_choices(cls, value: list[int]) -> list[int]:
        # GET /config advertises these and POST /orders/{id}/dakshina must accept them.
        accepted = {choice.value for choice in DakshinaChoice}
        unknown = [amount for amount in value if str(amount) not in accepted]
        if unknown:
            raise ValueError(
                f"amounts {unknown} have no DakshinaChoice; add them to the enum first"
            )
        return value

    @model_validator(mode="after")
    def _production_is_configured(self) -> Self:
        if not self.is_production:
            return self
        problems: list[str] = []
        salt = self.hash_salt.get_secret_value()
        if salt == _DEV_HASH_SALT or len(salt) < _MIN_HASH_SALT_LENGTH:
            problems.append(
                f"HASH_SALT must be a random secret of at least {_MIN_HASH_SALT_LENGTH} "
                "characters (e.g. `openssl rand -hex 32`)"
            )
        if not self.cors_origins or any(
            (urlsplit(origin).hostname or "") in _LOCAL_HOSTS for origin in self.cors_origins
        ):
            problems.append("CORS_ORIGINS must list the website's public origin(s)")
        if self.storage_backend is StorageBackend.LOCAL:
            problems.append(
                "STORAGE_BACKEND=local keeps clips on the container's disk; use r2 or supabase"
            )
        media = urlsplit(self.media_base_url)
        media_host = media.hostname or ""
        if self.media_base_url and (
            media.scheme != "https" or media_host == "r2.dev" or media_host.endswith(".r2.dev")
        ):
            problems.append(
                "MEDIA_BASE_URL must be https on a custom domain (r2.dev is rate-limited)"
            )
        if problems:
            raise ValueError("invalid production settings: " + "; ".join(problems))
        return self

    @property
    def is_production(self) -> bool:
        return self.environment is Environment.PRODUCTION

    @property
    def captcha_enabled(self) -> bool:
        return bool(self.turnstile_secret_key.get_secret_value())


def check_upi_qr_payload(value: str) -> str:
    """A payee's own QR link, stripped; empty means none. Raises ValueError if it isn't one.

    Checked by parsing, but returned unchanged otherwise: the link may be signed.
    """
    value = value.strip()
    if not value:
        return value
    payee = parse_qs(value.removeprefix("upi://pay?")).get("pa", [""])[0].strip()
    if not value.startswith("upi://pay?") or not payee:
        raise ValueError("UPI_QR_PAYLOAD must be the upi://pay?pa=... link from the QR code")
    return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
