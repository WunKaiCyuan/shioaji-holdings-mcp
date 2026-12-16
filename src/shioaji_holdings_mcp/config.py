"""Runtime configuration, read once from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _list(name: str, default: str = "") -> list[str]:
    raw = os.environ.get(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(frozen=True)
class Config:
    # Public base URL, e.g. https://my-app.azurewebsites.net (no trailing slash)
    public_url: str = field(default_factory=lambda: os.environ.get("MCP_PUBLIC_URL", "http://localhost:8000").rstrip("/"))
    host: str = field(default_factory=lambda: os.environ.get("HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: int(os.environ.get("PORT", "8000")))

    # Persistent data folder (SQLite state; local secrets when Key Vault is not used).
    # On Azure App Service, /home is persistent across restarts.
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("DATA_DIR", "./data")))

    # Azure Key Vault, e.g. https://my-vault.vault.azure.net. Empty = local file store.
    key_vault_url: str = field(default_factory=lambda: os.environ.get("KEY_VAULT_URL", ""))

    # Only callers from these CIDRs may use /mcp, /token, /register, /revoke. Empty = no limit.
    allowed_cidrs: list[str] = field(default_factory=lambda: _list("MCP_ALLOWED_CIDRS"))

    # Redirect URIs a client may register. claude.ai's callback by default.
    allowed_redirects: list[str] = field(
        default_factory=lambda: _list("MCP_ALLOWED_REDIRECTS", "https://claude.ai/api/mcp/auth_callback")
    )

    # Password used for the very first /setup login, before a password hash exists.
    initial_password: str = field(default_factory=lambda: os.environ.get("MCP_INITIAL_PASSWORD", ""))

    # Outbound IPs to show on /setup (comma separated), filled in by the deployment template.
    outbound_ips: list[str] = field(default_factory=lambda: _list("OUTBOUND_IPS"))

    simulation: bool = field(
        default_factory=lambda: os.environ.get("SJ_SIMULATION", "false").lower() in ("1", "true", "yes")
    )

    access_token_ttl: int = 3600  # 1 hour
    refresh_token_ttl: int = 90 * 24 * 3600  # 90 days, renewed on every refresh
    auth_code_ttl: int = 300
    setup_session_ttl: int = 30 * 60
    max_login_failures: int = 5
    lockout_seconds: int = 15 * 60

    @property
    def resource_url(self) -> str:
        return f"{self.public_url}/mcp"

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")


config = Config()
