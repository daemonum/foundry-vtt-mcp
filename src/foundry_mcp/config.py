"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration for the MCP transport and Foundry relay connection."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    foundry_relay_url: AnyHttpUrl = Field(
        description="Base URL of the private ThreeHats Foundry relay."
    )
    foundry_relay_api_key: SecretStr = Field(
        description="Scoped API key used to authenticate with the relay."
    )
    foundry_relay_timeout_seconds: float = Field(
        default=10.0,
        gt=0,
        le=60,
        description="Maximum number of seconds to wait for the relay.",
    )
    foundry_mcp_requests_per_minute: int = Field(default=300, ge=10, le=10000)
    foundry_workflow_database_url: SecretStr | None = None
    foundry_local_asset_mount: str = "/assets"
    foundry_local_asset_world_id: str | None = None
    foundry_asset_category_root: Literal[""] = ""
    foundry_asset_upload_enabled: bool = False
    foundry_asset_delete_enabled: bool = False
    foundry_mcp_transport: Literal["stdio", "streamable-http"] = Field(
        default="stdio",
        description="MCP transport used by the server process.",
    )
    foundry_mcp_host: str = Field(
        default="127.0.0.1",
        min_length=1,
        description="Address used by the Streamable HTTP listener.",
    )
    foundry_mcp_port: int = Field(
        default=8000,
        ge=1,
        le=65535,
        description="Port used by the Streamable HTTP listener.",
    )
    foundry_mcp_bearer_token: SecretStr | None = Field(
        default=None,
        min_length=32,
        description="Bearer token required by the Streamable HTTP endpoint.",
    )
    foundry_mcp_allowed_hosts: list[str] = Field(
        default_factory=lambda: ["127.0.0.1:*", "localhost:*"],
        description="Allowed HTTP Host header values for DNS-rebinding protection.",
    )
    foundry_mcp_allowed_origins: list[str] = Field(
        default_factory=list,
        description="Allowed HTTP Origin values when clients send an Origin header.",
    )

    def require_http_bearer_token(self) -> SecretStr:
        """Return the HTTP token or fail safely when it is not configured."""

        if self.foundry_mcp_bearer_token is None:
            raise ValueError(
                "FOUNDRY_MCP_BEARER_TOKEN is required for Streamable HTTP."
            )
        return self.foundry_mcp_bearer_token


@lru_cache
def get_settings() -> Settings:
    """Load and validate settings once for the lifetime of the process."""

    return Settings()
