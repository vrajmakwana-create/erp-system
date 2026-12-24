"""Settings for every simulation component, read from environment variables and the repo-root .env."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    environment: str = "DEV"  # DEV / QAS / PRD (log field `environment`, tenant suffix -SBX outside PRD)

    # Local PostgreSQL databases (one per simulated system)
    sap_db_url: str
    finsight_db_url: str
    integration_db_url: str

    # Mock endpoints
    sap_base_url: str = "http://localhost:8001"
    finsight_base_url: str = "http://localhost:8002"

    # SAP technical user INT_FINSIGHT (Basic over TLS fallback in the design)
    sap_user: str = "INT_FINSIGHT"
    sap_password: str = "change-me"
    sap_client: str = "100"

    # FinSight OAuth 2.0 client credentials
    finsight_client_id: str = "mer-int-loader"
    finsight_client_secret: str = "change-me"
    finsight_token_ttl_seconds: int = 3600
    finsight_rate_limit_per_minute: int = 600

    # Client constraints (DESIGN_BASELINE "Constraints")
    extract_interval_minutes: float = 30  # ODP delta at most once per 30 min per provider
    sap_max_connections: int = 40  # client allows 50, integration keeps 10 headroom
    sap_package_size: int = 50000  # $top per OData package
    loader_max_records_per_call: int = 1000  # DST batch limit
    sap_read_timeout_seconds: float = 60  # SAP OData 60 s per package (D4)
    finsight_read_timeout_seconds: float = 30  # 5 s connect / 30 s read (D4)

    # Simulation controls
    time_scale: float = 1.0  # multiplies every retry wait and circuit-breaker open time (tests use 0.001)
    poll_seconds: float = 5.0  # worker loop sleep when idle
    stuck_message_seconds: int = 300  # PROCESSING rows older than this go back to NEW
    reports_dir: str = str(REPO_ROOT / "reports" / "recon")


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
