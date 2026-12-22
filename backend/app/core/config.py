"""Application settings loaded from environment variables and optional .env file."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/app/core/config.py -> repo root is 3 levels up
REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"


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

    def resolved_dataset_dir(self) -> Path:
        """Resolve relative dataset paths against the backend directory."""
        if self.dataset_dir.is_absolute():
            return self.dataset_dir
        return (BACKEND_DIR / self.dataset_dir).resolve()


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
