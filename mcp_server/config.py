"""Configuration for the Twiggy Genie remote MCP server.

Reuses backend Settings for database, JWT signing, high-value threshold,
confirmation TTL, and frontend origin so both components never drift apart.
"""

import sys
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"


def ensure_backend_on_path() -> None:
    """Ensure `backend/` is importable so MCP tools reuse shared app services directly."""
    backend_str = str(BACKEND_DIR)
    if backend_str not in sys.path:
        sys.path.insert(0, backend_str)


class MCPSettings(BaseSettings):
    """Typed environment settings specific to the remote MCP HTTP server."""

    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    mcp_host: str = "127.0.0.1"
    mcp_port: int = Field(default=8001, ge=1, le=65535)
    mcp_path: str = "/mcp"
    mcp_dns_rebinding_protection: bool = True
    # Comma-separated host patterns permitted by FastMCP DNS-rebinding guard.
    mcp_allowed_hosts: str = "127.0.0.1:*,localhost:*,testserver"

    def parsed_allowed_hosts(self) -> list[str]:
        """Return normalized list of allowed Host headers."""
        return [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]

    def normalized_mcp_path(self) -> str:
        """Ensure the MCP endpoint always starts with '/' and has no trailing slash."""
        path = (self.mcp_path or "/mcp").strip()
        if not path.startswith("/"):
            path = "/" + path
        return path.rstrip("/") or "/mcp"


@lru_cache
def get_mcp_settings() -> MCPSettings:
    """Return a cached MCPSettings instance."""
    return MCPSettings()
