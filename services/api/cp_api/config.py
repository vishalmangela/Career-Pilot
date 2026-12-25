"""Runtime configuration. Every value comes from the environment (prefix ``CP_``) or ``.env``."""

from __future__ import annotations

import base64
import os
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CP_", env_file=".env", extra="ignore")

    env: Literal["development", "test", "production"] = "development"
    database_url: str = "postgresql+asyncpg://careerpilot:careerpilot-dev-only@127.0.0.1:4132/careerpilot"
    redis_url: str = "redis://127.0.0.1:4179/0"
    data_dir: Path = Path("./data")
    # 32 random bytes, base64. Required in production; generated into data_dir for development.
    master_key: str = ""
    public_url: str = "http://localhost:4101"
    web_origin: str = "http://localhost:4100"
    session_ttl_hours: int = 12
    api_token_ttl_days: int = 30
    cookie_secure: bool = False
    allow_registration: bool = True

    # external actions: "disabled" never dispatches, "sandbox" only to the configured sandbox,
    # "live" allows real connectors that are configured, verified and approved.
    external_actions: Literal["disabled", "sandbox", "live"] = "sandbox"
    sandbox_url: str = "http://127.0.0.1:4102"
    # model provider calls: "disabled" = local providers only, "sandbox" = local providers and the sandbox's
    # simulated providers (no paid call can happen), "live" = every permitted provider. Empty = follow
    # external_actions.
    model_calls: Literal["", "disabled", "sandbox", "live"] = ""
    # public job feeds (Greenhouse, Lever, SmartRecruiters): "disabled" = never read, "sandbox" = the sandbox's
    # simulated boards, "live" = the providers' documented public APIs. Empty = follow external_actions.
    job_feeds: Literal["", "disabled", "sandbox", "live"] = ""
    local_only: bool = False  # deployment-wide hard switch; tenants can also opt in individually
    # hosts (comma separated) that count as "local" in addition to loopback/private ranges
    local_hosts: str = ""
    # hosts (comma separated) exempt from the SSRF block list, e.g. an internal sandbox
    ssrf_allow_hosts: str = ""
    # local model servers ("host:port", comma separated) a provider may be declared "local" for.
    # Declaring a provider local opens a private address, so the operator decides which ones exist.
    # Defaults: the usual Ollama, LM Studio and vLLM ports on this machine. Set to "" to allow none.
    local_model_hosts: str = ("localhost:11434,127.0.0.1:11434,localhost:1234,127.0.0.1:1234,localhost:8000,"
                              "127.0.0.1:8000,host.docker.internal:11434,host.docker.internal:1234,"
                              "host.docker.internal:8000,ollama:11434")
    # CP_SECRET_* environment variables are visible to every tenant on the installation. Leave this off
    # unless the installation serves a single account; tenant-bound names (CP_SECRET_T<tenant id>_...)
    # always work.
    secret_env_shared: bool = False

    temporal_address: str = "127.0.0.1:4133"
    temporal_namespace: str = "careerpilot"
    temporal_task_queue: str = "careerpilot-main"
    temporal_enabled: bool = True

    converter_url: str = ""  # sandboxed LibreOffice converter, empty = unavailable
    ocr_enabled: bool = True

    max_upload_mb: int = 15
    user_storage_quota_mb: int = 500
    upload_rate_per_hour: int = 120

    otel_endpoint: str = ""
    log_level: str = "INFO"
    metrics_enabled: bool = True

    oidc_microsoft_client_id: str = ""
    oidc_microsoft_client_secret_ref: str = ""
    oidc_microsoft_tenant: str = "common"
    oidc_google_client_id: str = ""
    oidc_google_client_secret_ref: str = ""

    default_timezone: str = "Asia/Kolkata"
    inline_runtime: bool = True  # run the outbox dispatcher and scheduler inside the API process (single-node installs)
    sse_max_seconds: float = 900.0  # an event stream is closed after this long; the client reconnects and re-authenticates
    sse_heartbeat_s: float = 15.0
    runtime_interval_s: float = 1.0
    retention_days_default: int = 730

    bootstrap_token: str = Field(default="", description="one-time token that authorises creating the first owner")

    @field_validator("data_dir")
    @classmethod
    def _abs(cls, v: Path) -> Path:
        return v.expanduser().resolve()

    @property
    def model_mode(self) -> str:
        return self.model_calls or self.external_actions

    @property
    def is_prod(self) -> bool:
        return self.env == "production"

    @property
    def storage_dir(self) -> Path:
        return self.data_dir / "storage"

    def master_key_bytes(self) -> bytes:
        """Return the 32-byte master key. Never log the result."""
        if self.master_key:
            raw = base64.b64decode(self.master_key)
            if len(raw) != 32:
                raise ValueError("CP_MASTER_KEY must decode to exactly 32 bytes")
            return raw
        if self.is_prod:
            raise RuntimeError("CP_MASTER_KEY is required when CP_ENV=production")
        key_file = self.data_dir / "dev-master.key"
        if not key_file.exists():
            key_file.parent.mkdir(parents=True, exist_ok=True)
            key_file.write_bytes(base64.b64encode(secrets.token_bytes(32)))
            try:
                os.chmod(key_file, 0o600)
            except OSError:
                pass
        return base64.b64decode(key_file.read_bytes())

    def host_list(self, value: str) -> set[str]:
        return {h.strip().lower() for h in value.split(",") if h.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
