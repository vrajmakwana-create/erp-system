"""Prometheus metrics for all workers.

The metric names and labels must match monitoring/grafana_dashboard_integration_overview.json and
monitoring/prometheus_alert_rules.yaml. Each worker process exposes /metrics on its own port
(see run_all.ps1).
"""
from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram, start_http_server

ALL_DOMAINS = [
    "gl", "ap", "ar", "costcentre", "profitcentre", "matledger", "po", "so", "fixedasset",
    "bank", "budget", "inventory",
]

records_processed = Counter(
    "integration_records_processed_total", "Records processed per stage",
    ["domain", "company_code", "operation"],
)
api_duration = Histogram(
    "integration_api_duration_seconds", "Downstream API call duration", ["downstream"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
requests_total = Counter("integration_requests_total", "Downstream API calls", ["downstream"])
errors_total = Counter(
    "integration_errors_total", "Errors by class", ["domain", "company_code", "error_class", "error_code"]
)
dlq_depth = Gauge("integration_dlq_depth", "Messages parked in the DLQ", ["domain"])
beq_depth = Gauge("integration_beq_depth", "Records in the business exception queue", ["domain"])
queue_lag = Gauge(
    # Same name as the kafka-exporter metric, so the Kafka lag alert also works on the Postgres queue
    "kafka_consumergroup_lag", "Unconsumed messages per topic", ["topic", "partition", "consumergroup"]
)
recon_status = Gauge(
    "integration_recon_status", "0 RECONCILED, 1 VARIANCE, 2 BREAK", ["domain", "company_code"]
)
recon_variance = Gauge(
    "integration_recon_variance_amount_inr", "Absolute INR variance", ["domain", "company_code"]
)
recon_breaks = Gauge("integration_recon_breaks", "Open breaks of the last batch", ["domain", "company_code"])
last_load_ts = Gauge(
    "integration_last_successful_load_timestamp_seconds", "Last successful load", ["domain", "company_code"]
)
freshness_sla = Gauge("integration_freshness_sla_seconds", "Freshness SLA per domain", ["domain", "tier"])
odp_last_delta_ts = Gauge("integration_odp_last_successful_delta_timestamp_seconds",
                          "Last successful ODP delta per provider", ["domain", "provider"])
last_run_status = Gauge("integration_last_run_status", "1 = last run succeeded", ["domain", "company_code"])
domain_paused = Gauge("integration_domain_paused", "1 during planned pauses", ["domain", "reason"])
domain_halted = Gauge("integration_domain_halted", "1 when a domain is halted", ["domain"])
breaker_state = Gauge("circuit_breaker_state", "0 Closed, 1 Open, 2 Half-Open", ["service"])

sap_connections_in_use = Gauge("sap_rfc_connections_in_use", "SAP sessions in use by the integration")
sap_pool_utilisation = Gauge("sap_rfc_pool_utilisation", "SAP sessions in use / pool limit")
sap_response_ms = Histogram(
    "sap_response_time_ms", "SAP OData package response time (ms)",
    buckets=(10, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000, 60000),
)
finsight_response_ms = Histogram(
    "finsight_api_response_ms", "FinSight API response time (ms)", ["tenant"],
    buckets=(10, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000),
)
finsight_rl_remaining = Gauge("finsight_rate_limit_remaining", "X-RateLimit-Remaining", ["tenant"])
finsight_rl_limit = Gauge("finsight_rate_limit_limit", "X-RateLimit-Limit", ["tenant"])
finsight_token_expiry = Gauge(
    "finsight_token_expiry_seconds", "Seconds until the access token expires", ["tenant"]
)

_PAUSE_REASONS = ["none", "batch_window", "sap_maintenance", "finsight_maintenance", "catchup_grace"]


def domain_tiers() -> dict[str, int]:
    """Freshness tier of each of the 12 domains, from the extraction schedules."""
    from sim.common.reference_data import GL_SCHEDULE
    from sim.domains.registry import DOMAINS  # imported here: the registry imports modules that use metrics

    return {"gl": GL_SCHEDULE.tier, **{name: domain.schedule.tier for name, domain in DOMAINS.items()}}


def init_state_gauges() -> None:
    """Export the state gauges for all 12 domains with value 0, so dashboards show every domain from the
    start, and the freshness SLA of each domain's tier (45 min, 60 min, 1 day)."""
    from sim.common.reference_data import FRESHNESS_SLA_SECONDS

    for domain in ALL_DOMAINS:
        domain_halted.labels(domain).set(0)
        for pause_reason in _PAUSE_REASONS:
            domain_paused.labels(domain, pause_reason).set(0)
    for domain, tier in domain_tiers().items():
        freshness_sla.labels(domain, str(tier)).set(FRESHNESS_SLA_SECONDS[tier])


def set_pause(domain: str, reason: str | None) -> None:
    """Set the pause gauge of `reason` to 1 and all other reasons to 0. None clears every reason."""
    for pause_reason in _PAUSE_REASONS:
        is_active = bool(reason) and pause_reason == reason
        domain_paused.labels(domain, pause_reason).set(1 if is_active else 0)


def serve(port: int) -> None:
    """Initialise the state gauges and start the /metrics HTTP server on `port`."""
    init_state_gauges()
    start_http_server(port)
