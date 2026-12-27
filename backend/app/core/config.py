"""Application settings loaded from environment variables and optional .env file."""

import logging
import secrets
from functools import lru_cache
from pathlib import Path

from urllib.parse import urlsplit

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

    # Browser web-session & high-value human approval settings (Phase 3 Checkpoint 2)
    frontend_origin: str = "http://localhost:3000"
    web_session_cookie_name: str = "twiggy_web_session"
    web_session_expire_minutes: int = Field(default=1440, gt=0)
    cookie_secure: bool | None = None

    # Remote MCP Server connection & Genie AI Agent settings (Phase 5.2)
    mcp_server_url: str = "http://127.0.0.1:8001/mcp"
    llm_provider: str = "ollama"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b-instruct"
    llm_timeout_seconds: float = Field(default=120.0, gt=0)
    mcp_tool_timeout_seconds: float = Field(default=15.0, gt=0)
    agent_max_tool_rounds: int = Field(default=6, ge=1, le=20)
    agent_max_tool_calls_per_turn: int = Field(default=12, ge=1, le=50)
    agent_conversation_ttl_seconds: int = Field(default=1800, gt=0)
    agent_max_conversations: int = Field(default=500, gt=0)
    agent_max_conversations_per_user: int = Field(default=10, ge=1, le=100)
    agent_cancellation_confirmation_ttl_seconds: int = Field(default=300, ge=30, le=1800)
    agent_max_history_messages: int = Field(default=40, ge=4, le=200)
    agent_max_history_chars: int = Field(default=32000, ge=2000, le=200000)
    agent_max_message_chars: int = Field(default=8000, ge=500, le=50000)

    def resolved_frontend_origin(self) -> str:
        """Return normalized explicit frontend origin (no trailing slash, never wildcard)."""
        origin = (self.frontend_origin or "").strip().rstrip("/")
        if not origin or "*" in origin:
            raise RuntimeError("FRONTEND_ORIGIN must be an explicit origin URL (no wildcards).")
        parsed = urlsplit(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise RuntimeError(
                f"Invalid FRONTEND_ORIGIN={self.frontend_origin!r}; expected http(s)://host[:port]."
            )
        if parsed.username is not None or parsed.password is not None:
            raise RuntimeError("FRONTEND_ORIGIN must not contain credentials (username or password).")
        if parsed.path or parsed.query or parsed.fragment:
            raise RuntimeError(
                f"FRONTEND_ORIGIN={self.frontend_origin!r} must not contain a path, query, or fragment."
            )
        if self.app_env.lower() == "production" and parsed.scheme != "https":
            raise RuntimeError("FRONTEND_ORIGIN must use https:// in production.")
        return origin

    def resolved_cookie_secure(self) -> bool:
        """Return cookie Secure flag (defaults to True in production, False in dev/test)."""
        is_prod = self.app_env.lower() == "production"
        if self.cookie_secure is None:
            return is_prod
        if is_prod and not self.cookie_secure:
            raise RuntimeError("COOKIE_SECURE cannot be False in production.")
        return bool(self.cookie_secure)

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
