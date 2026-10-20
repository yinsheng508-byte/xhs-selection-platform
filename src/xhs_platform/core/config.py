import os
from pathlib import Path
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="XHS_", extra="ignore", hide_input_in_errors=True)
    database_url: SecretStr = SecretStr(
        "postgresql+psycopg://xhs_platform@127.0.0.1:5432/xhs_selection"
    )
    monitor_http_proxy: SecretStr | None = None
    monitor_proxy_pool: SecretStr | None = None
    monitor_http_cookie: SecretStr | None = None
    monitor_concurrency: int = Field(default=10, ge=1, le=128)
    monitor_transport: Literal["http", "browser_page"] = "http"
    monitor_browser_pages: int = Field(default=1, ge=1, le=2)
    monitor_plan_in_worker: bool = True
    monitor_keep_alive_paused: bool = False
    monitor_data_root: Path = Path("data")
    monitor_schedule_hour: int = Field(default=0, ge=0, le=23)
    monitor_daily_limit: int = Field(default=1000000, ge=1)
    monitor_hourly_limit: int = Field(default=120, ge=1)
    monitor_round_limit: int = Field(default=200, ge=1)
    monitor_ua_platform: Literal["macOS", "Linux", "Windows"] = "macOS"
    monitor_jitter_range: tuple[float, float] = (0.1, 0.3)
    monitor_drain_timeout: int = Field(default=30, ge=1, le=120)
    monitor_access_state: Path = Path("data/monitor/access-state.json")
    monitor_identity_enabled: bool = False
    monitor_identity_count: int = Field(default=2, ge=1, le=64)
    monitor_identity_store: Path = Path("data/monitor/identities.json")
    monitor_identity_refresh_seconds: int = Field(default=3600, ge=1)
    monitor_proxy_cooldown_seconds: int = Field(default=1800, ge=30, le=86400)
    monitor_proxy_block_threshold: int = Field(default=2, ge=1, le=64)
    monitor_browser_timeout: int = Field(default=30, ge=5, le=120)
    monitor_browser_channel: str | None = None
    monitor_browser_fallback: bool = True
    monitor_identity_init_via_proxy: bool = False
    workbench_enabled: bool = False
    workbench_database_mode: Literal["compat", "single"] = "compat"
    workbench_catalog_database_url: SecretStr | None = None
    workbench_catalog_database: str | None = None
    workbench_catalog_category_id: UUID | None = None
    workbench_entry_password_hash: SecretStr | None = None
    workbench_origin: str | None = None
    workbench_secure_cookie: bool = False
    workbench_preview_label: str | None = None
    expected_database: str = Field(default="xhs_selection", min_length=1)
    api_host: Literal["127.0.0.1"] = "127.0.0.1"
    api_port: int = Field(default=18000, ge=1, le=65535)
    web_port: int = Field(default=15173, ge=1, le=65535)

    @property
    def monitor_proxies(self) -> list[str]:
        """Resolve the proxy pool into an ordered, de-duplicated list.

        ``monitor_proxy_pool`` (comma-separated) takes precedence; when absent,
        ``monitor_http_proxy`` is returned as a single-entry pool for backward
        compatibility. Empty entries and duplicate values are dropped.
        """
        raw = self.monitor_proxy_pool.get_secret_value() if self.monitor_proxy_pool else None
        if raw:
            proxies = [p.strip() for p in raw.split(",") if p.strip()]
        elif self.monitor_http_proxy:
            proxies = [self.monitor_http_proxy.get_secret_value().strip()]
        else:
            return []
        seen: set[str] = set()
        result: list[str] = []
        for p in proxies:
            if p not in seen:
                seen.add(p)
                result.append(p)
        return result

    @field_validator("monitor_jitter_range")
    @classmethod
    def valid_monitor_jitter(cls, value):
        if not 0 <= value[0] <= value[1] <= 60:
            raise ValueError("Monitor jitter requires 0 <= minimum <= maximum <= 60")
        return value

    @field_validator("workbench_entry_password_hash")
    @classmethod
    def valid_entry_hash(cls, value):
        import re
        if value is not None and not re.fullmatch(r"scrypt\$[0-9a-f]{32}\$[0-9a-f]{128}", value.get_secret_value()):
            raise ValueError("Entry password must be a scrypt hash")
        return value

    @field_validator("database_url")
    @classmethod
    def postgres_only(cls, value: SecretStr) -> SecretStr:
        try:
            url = make_url(value.get_secret_value())
            if url.drivername != "postgresql+psycopg" or not url.database:
                raise ValueError
        except (ArgumentError, ValueError):
            raise ValueError("A PostgreSQL psycopg database URL is required") from None
        return value

    @model_validator(mode="after")
    def catalog_database_pair(self):
        if self.workbench_database_mode == 'single':
            if self.workbench_catalog_database_url or self.workbench_catalog_database:
                raise ValueError('Single mode must not configure a second catalog database')
            return self
        if self.workbench_catalog_category_id and not self.workbench_catalog_database_url:
            raise ValueError("Catalog category requires a catalog database")
        if bool(self.workbench_catalog_database_url) != bool(self.workbench_catalog_database):
            raise ValueError("Catalog database URL and expected identity must be configured together")
        if self.workbench_catalog_database_url:
            parsed = make_url(self.workbench_catalog_database_url.get_secret_value())
            if parsed.drivername != "postgresql+psycopg" or parsed.database != self.workbench_catalog_database:
                raise ValueError("Catalog database identity mismatch")
        return self

    @model_validator(mode="after")
    def distinct_application_ports(self) -> Self:
        if self.api_port == self.web_port:
            raise ValueError("API and Web ports must be different")
        return self


def settings_file(root: Path | None = None) -> Path:
    return (
        Path(os.environ.get("XHS_ENV_FILE", (root or Path.cwd()) / ".env")).expanduser().resolve()
    )


def load_settings(*, env_file: Path | None = None) -> Settings:
    path = env_file or settings_file()
    if (env_file is not None or "XHS_ENV_FILE" in os.environ) and not path.is_file():
        raise ValueError("Configured environment file does not exist")
    return Settings(_env_file=path)
