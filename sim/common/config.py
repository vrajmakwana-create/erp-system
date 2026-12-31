"""Settings for every simulation component, read from environment variables and the repo-root .env."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """All configuration values. Each field can be overridden by an environment variable of the
    same name (case-insensitive), for example SAP_DB_URL."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # DEV / QAS / PRD. Written to every log line; outside PRD the FinSight tenants get a -SBX suffix.
    environment: str = "DEV"

    # Local PostgreSQL databases, one per simulated system
    sap_db_url: str
    finsight_db_url: str
    integration_db_url: str

    # Mock endpoints
    sap_base_url: str = "http://localhost:8001"
    finsight_base_url: str = "http://localhost:8002"

    # SAP technical user used by the integration (HTTP Basic auth over TLS)
    sap_user: str = "INT_FINSIGHT"
    sap_password: str = "change-me"
    sap_client: str = "100"

    # FinSight OAuth 2.0 client credentials
    finsight_client_id: str = "mer-int-loader"
    finsight_client_secret: str = "change-me"
    finsight_token_ttl_seconds: int = 3600
    finsight_rate_limit_per_minute: int = 600

    # Limits agreed with the client
    extract_interval_minutes: float = 30  # ODP delta at most once per 30 min per provider
    extract_schedule: bool = True  # wait for each source's slot (tier offsets, Tier 3 daily 05:00 IST)
    sap_max_connections: int = 40  # client allows 50, integration keeps 10 headroom
    sap_package_size: int = 50000  # $top per OData package
    loader_max_records_per_call: int = 1000  # FinSight batch API accepts at most 1000 records
    sap_read_timeout_seconds: float = 60  # read timeout per SAP OData package
    finsight_read_timeout_seconds: float = 30  # FinSight read timeout (connect timeout is 5 s)

    # Simulation controls
    time_scale: float = 1.0  # multiplies every retry wait and circuit-breaker open time (tests use 0.001)
    poll_seconds: float = 5.0  # worker loop sleep when idle
    stuck_message_seconds: int = 300  # PROCESSING rows older than this go back to NEW
    reports_dir: str = str(REPO_ROOT / "reports" / "recon")


@lru_cache
def get_settings() -> Settings:
    """Return the settings, loaded once per process and cached."""
    return Settings()  # type: ignore[call-arg]
