"""Application settings loaded from environment variables and optional .env file."""

import logging
import secrets
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/app/core/config.py -> repo root is 3 levels up
REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"

_PLACEHOLDER_SECRETS = frozenset({"", "replace-with-a-strong-random-secret"})
_ALLOWED_JWT_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})
_logger = logging.getLogger(__name__)
_EPHEMERAL_DEV_SECRET: str | None = None


class Settings(BaseSettings):
    """Typed environment configuration for the Twiggy Genie backend."""

    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Twiggy Genie"
    app_env: str = "development"
    log_level: str = "INFO"

    # Supports both PostgreSQL ("postgresql+psycopg://...") and SQLite ("sqlite:///...")
    database_url: str = f"sqlite:///{(BACKEND_DIR / 'twiggy_genie.db').as_posix()}"

    # Path to the unmodified official challenge dataset directory
    dataset_dir: Path = REPO_ROOT / "data" / "raw"

    # Auth / JWT settings (Phase 2A)
    jwt_secret_key: str | None = None
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 1440

    # Order guardrails (Phase 2B Checkpoint 4+)
    high_value_budget_threshold_inr: int = Field(default=2000, gt=0)
    confirmation_ttl_seconds: int = Field(default=300, gt=0)

    def resolved_dataset_dir(self) -> Path:
        """Resolve relative dataset paths against the backend directory."""
        if self.dataset_dir.is_absolute():
            return self.dataset_dir
        return (BACKEND_DIR / self.dataset_dir).resolve()

    def resolved_jwt_algorithm(self) -> str:
        """Validate JWT algorithm against an explicit allowlist."""
        if self.jwt_algorithm not in _ALLOWED_JWT_ALGORITHMS:
            raise RuntimeError(
                f"Unsupported JWT_ALGORITHM={self.jwt_algorithm!r}. "
                f"Allowed values: {sorted(_ALLOWED_JWT_ALGORITHMS)}"
            )
        return self.jwt_algorithm

    def resolved_jwt_secret_key(self) -> str:
        """Return the configured JWT signing secret, failing fast in production.

        In development/test only, generates an ephemeral CSPRNG secret if none
        is configured so no hardcoded secret ever lives in source control.
        """
        global _EPHEMERAL_DEV_SECRET

        configured = (self.jwt_secret_key or "").strip()
        if configured and configured not in _PLACEHOLDER_SECRETS:
            return configured

        if self.app_env.lower() == "production":
            raise RuntimeError(
                "JWT_SECRET_KEY must be set to a strong random secret in production."
            )

        if _EPHEMERAL_DEV_SECRET is None:
            _EPHEMERAL_DEV_SECRET = secrets.token_urlsafe(32)
            _logger.warning(
                "JWT_SECRET_KEY is not set; using an ephemeral random secret for %s mode. "
                "Tokens will become invalid after server restart.",
                self.app_env,
            )
        return _EPHEMERAL_DEV_SECRET


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
