# D6 - Monitoring & Alerting Dashboard Specification

| Field | Value |
|---|---|
| Document ID | D6 |
| Title | Monitoring & Alerting Dashboard Specification - SAP S/4HANA to Zetheta FinSight Integration |
| Project | 493560B - Custom API Integration between Client's ERP (SAP S/4HANA) and Financial Analytics Platform (Zetheta FinSight) |
| Client | Meridian Manufacturing Ltd. (MC01, MC02, MC03) |
| Version | v1.0 |
| Date | Project Day 10 |
| Author | `Vinet Kakadea`, Forward Deployed Engineer (FDE), Zetheta |
| Status | Complete - submitted for review |
| Related | D2 Architecture, D4 Error Handling (`docs/D4_Error_Handling_Retry_Framework_v1.md`: `ERR-*`, `CLS-*`), D5 Reconciliation, D7 Test Plan, D8 Deployment Runbook (`RB-*` runbooks) |
| Working artefacts | `monitoring/grafana_dashboard_integration_overview.json`, `monitoring/prometheus_alert_rules.yaml`, `monitoring/alertmanager_routes.yaml`, `monitoring/logging_schema.json`, `monitoring/README.md` |

---

## 1. Scope and observability model

This document specifies the three pillars (brief A2.2) for every component in the baseline:

| Pillar | Tool | What it answers | Section |
|---|---|---|---|
| Metrics | Prometheus (in-cluster) -> Amazon Managed Service for Prometheus (AMP), Grafana | Is it healthy? How fast, how fresh, how many errors? | 2, 3 |
| Logs | Fluent Bit -> Amazon OpenSearch (hot) + S3 (audit, cold) | What happened to batch X / document Y? | 4 |
| Traces | OpenTelemetry SDK -> OTel Collector -> Jaeger | Where did the time go between SAP posting and FinSight? | 5 |
| Alerts | Prometheus rules -> Alertmanager -> PagerDuty / MS Teams / email / ITSM / Nagios | Who must act, how fast? | 6 |

The correlation keys are `correlation_id` (UUID v4, created at extraction), `batch_id`, `trace_id` (W3C `traceparent`), and the business key (`{BUKRS}-{GJAHR}-{BELNR}`). Every pillar carries them, so an operator can move from a red panel to an alert, then to the logs of the failing batch, then to its trace, then to the DLQ item in the Ops Console.

---

## 2. Dashboard panels (Appendix F)

Dashboard: **"Meridian Integration Overview (SAP S/4HANA -> FinSight)"**, uid `mer-int-overview`, file `monitoring/grafana_dashboard_integration_overview.json`. Template variables: `$datasource` (Prometheus/AMP), `$domain` (12 slugs, multi, All) and `$company_code` (MC01/MC02/MC03, multi, All). Time zone is Asia/Kolkata and the fiscal year starts in April.

Metric names are the Appendix F names with the `integration_` namespace prefix where Appendix F uses a generic name. For example, `records_processed_total` becomes `integration_records_processed_total`, `api_duration_seconds` becomes `integration_api_duration_seconds`, and `errors_total` / `requests_total` become `integration_errors_total` / `integration_requests_total`. `kafka_consumer_group_lag` becomes `kafka_consumergroup_lag`, the metric name used by kafka-exporter. Names that Appendix F gives specifically (`sap_rfc_pool_utilisation`, `finsight_*`, `node_*`, `circuit_breaker_state`) are kept unchanged.

| Panel ID | Title | Visualisation | Data source | Metric / query (PromQL) | Refresh | Thresholds green / amber / red | Alert link |
|---|---|---|---|---|---|---|---|
| MON-001 | Pipeline Health Overview | Stat (one tile per domain, background colour, value mapping 0 GREEN / 1 YELLOW / 2 RED / 3 PAUSED) | AMP (recording rule) | `integration:pipeline_health:status{domain=~"$domain"}`. The recording rule (in the rules file) scores staleness `time() - min by (domain)(integration_last_successful_load_timestamp_seconds)` against the tier SLA, plus `integration_last_run_status` and `integration_domain_halted` | 30 s | GREEN: all domains synced within SLA / YELLOW: any > 2 h stale (Tier 3: > 24 h) / RED: any > 4 h (Tier 3: > 26 h) or last run failed or halted | RED -> ALR-001 (PagerDuty P1) |
| MON-002 | Throughput (Records/Sec) | Time series, dashed 7-day baseline | AMP | `sum by (domain, operation) (rate(integration_records_processed_total{domain=~"$domain",company_code=~"$company_code"}[5m]))`; baseline `... offset 7d` | 15 s | >= 80% of baseline / 50-80% / < 50% | ALR-010 (Warning, P3) |
| MON-003 | Latency Distribution | Time series P50/P95/P99 per downstream | AMP | `histogram_quantile(0.95, sum by (le, downstream) (rate(integration_api_duration_seconds_bucket[5m])))` (also 0.50, 0.99) | 15 s | P95 < 2 s / 2-5 s / > 5 s | ALR-011 (P95 > 5 s: Warning, P3) |
| MON-004 | Error Rate (%) | Stacked time series by `error_class` + total line | AMP | `100 * sum by (error_class) (rate(integration_errors_total[5m])) / scalar(sum(rate(integration_requests_total[5m])))` | 15 s | < 1% / 1-5% / > 5% | ALR-002 (> 5%: Critical P1) |
| MON-005 | DLQ Depth | Time series per domain + total + 24 h trend line | AMP (DLQ Indexer exports from `dlq_index`) + kafka-exporter | `sum by (domain) (integration_dlq_depth{domain=~"$domain"})`; trend `sum(integration_dlq_depth offset 24h)`; Appendix F lag query shown as `kafka_consumergroup_lag{topic=~"dlq[.].*", consumergroup="cg-dlq-indexer"}` | 30 s | < 100 / 100-500 / > 500 | ALR-003 (> 500: Critical P1); ALR-023 (age > 24 h) |
| MON-006 | Reconciliation Status | Table per domain x company code: status (colour), variance INR, open breaks | AMP (Reconciliation Service exports from `recon_db`) | `max by (domain, company_code) (integration_recon_status)` (0 RECONCILED, 1 VARIANCE, 2 BREAK), `integration_recon_variance_amount_inr`, `integration_recon_breaks` | 5 min | RECONCILED / VARIANCE within tolerance / BREAK | ALR-004 (BREAK: P2 High); ALR-027 |
| MON-007 | SAP System Health | Time series: RFC pool %, connections in use, SAP response P95, free work processes | AMP (SAP Extraction Agent; work processes via SAP Host Agent `sapcontrol ABAPGetWPTable`) | `100 * sap_rfc_pool_utilisation`, `sum(sap_rfc_connections_in_use)`, `histogram_quantile(0.95, sum by (le) (rate(sap_response_time_ms_bucket[5m])))`, `min by (type) (sap_work_process_available)` | 30 s | Pool < 75% (<= 30 of 40) / 75-90% / > 90% (> 35) | ALR-005 (Pool > 90%: Critical P1); ALR-006, ALR-025 |
| MON-008 | FinSight API Health | Time series per tenant: response P95, rate-limit headroom %, token expiry s | AMP (FinSight Loader, from response headers and token cache) | `histogram_quantile(0.95, sum by (le, tenant) (rate(finsight_api_response_ms_bucket[5m])))`, `100 * min by (tenant) (finsight_rate_limit_remaining / finsight_rate_limit_limit)`, `min by (tenant) (finsight_token_expiry_seconds)` | 30 s | Headroom > 25% / 10-25% / < 10% | ALR-014 (headroom < 10%: P2); ALR-013, ALR-015 |
| MON-009 | Data Freshness | Horizontal bar gauge per domain, % of tier SLA | AMP | `(time() - min by (domain) (integration_last_successful_load_timestamp_seconds)) / on (domain) max by (domain) (integration_freshness_sla_seconds)` | 60 s | < 80% of SLA / 80-100% / > 100% (exceeds SLA) | ALR-009 (exceeds SLA: P3); ALR-033 (P95 latency) |
| MON-010 | Resource Utilisation | Time series per node: CPU, memory, disk %, network B/s | AMP (node_exporter on EKS nodes, agent VMs, MSK open monitoring) | `node_cpu_utilisation`, `node_memory_utilisation`, `node_disk_utilisation`, `node_network_bytes` (recording rules over node_exporter) | 15 s | < 75% / 75-90% / > 90% | ALR-019 (any > 90%: P2 High); ALR-018 (disk) |
| MON-011 | Kafka Consumer Lag | Time series by topic, partition | AMP (kafka-exporter) | `sum by (topic, partition) (kafka_consumergroup_lag{topic=~"(sap[.]raw\|finsight[.]ready)[.]($domain)[.]v1"})` | 15 s | < 10K / 10K-50K / > 50K msgs | ALR-020 (> 50K: P2 High) |
| MON-012 | Circuit Breaker Status | State timeline per `service` | AMP (agent, gateway, transformer, loader) | `max by (service) (circuit_breaker_state)` 0 = Closed, 1 = Open, 2 = Half-Open | 5 s | Closed / Half-Open / Open | ALR-016 (any Open: P2) |

**Refresh note.** Grafana refreshes a whole dashboard at one interval. The default is 15 s, and the NOC wall display uses `?refresh=5s` to honour MON-012. Panels whose spec refresh is longer (MON-001, MON-005, MON-006, MON-007, MON-008, MON-009) use the same value as their query min-interval, and AMP absorbs the extra queries. The spec refresh is written in each panel description.

**Layout.** Row 1: MON-001 and MON-002. Row 2: MON-003, MON-004, MON-005. Row 3: MON-006 and MON-007. Row 4: MON-008, MON-009, MON-010. Row 5: MON-011 and MON-012. Planned pauses (batch window, SAP/FinSight maintenance) appear as purple annotations from `integration_domain_paused`.

---

## 3. Metrics catalogue

All application metrics are exposed on `/metrics` (Prometheus text format) via the OpenTelemetry Prometheus exporter or `prometheus_client`. Labels are kept low-cardinality: document numbers, batch IDs and correlation IDs are **never** labels.

### 3.1 Application metrics

| Metric | Type | Labels | Emitted by | Meaning |
|---|---|---|---|---|
| `integration_records_extracted_total` | Counter | domain, company_code, source_id | SAP Extraction Agent | Rows extracted from SAP (SRC-001..012) |
| `integration_records_processed_total` | Counter | domain, company_code, operation (`extract`, `transform`, `load`, `skip_duplicate`, `dlq`) | All stages | Records per stage (MON-002) |
| `integration_records_loaded_total` | Counter | domain, company_code, destination_id | FinSight Loader | Records accepted by FinSight (DST-001..012) |
| `integration_requests_total` | Counter | service, downstream, domain | All stages | Outbound calls / processing units (denominator of MON-004) |
| `integration_errors_total` | Counter | service, domain, company_code, error_code, error_class, category | All stages | One increment per classified error (D4 registry) |
| `integration_retries_total` | Counter | downstream, error_class | Agent, Loader | Retry attempts |
| `integration_retry_budget_remaining_ratio` | Gauge | downstream | Agent, Loader | Remaining share of the 10% retry budget |
| `integration_api_duration_seconds` | Histogram (0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60) | downstream, endpoint_id, method | Agent, Gateway, Loader | Call latency (MON-003) |
| `integration_e2e_latency_seconds` | Histogram (60, 300, 600, 900, 1800, 2700, 3600, 7200, 14400, 43200, 86400) | domain, company_code, tier | FinSight Loader | SAP posting/change time (`CPUDT`/`CPUTM`, or ODQ timestamp) until FinSight accepted (SLO-02..04) |
| `integration_last_successful_load_timestamp_seconds` | Gauge | domain, company_code | FinSight Loader | Unix time of the last completed load cycle. Updated also when a cycle has 0 records |
| `integration_last_run_status` | Gauge | domain, company_code | Scheduler | 1 = last run succeeded, 0 = failed |
| `integration_freshness_sla_seconds` | Gauge | domain, tier | Scheduler (static config) | 2700 (Tier 1), 3600 (Tier 2), 86400 (Tier 3) |
| `integration_domain_paused` | Gauge | domain, reason (`none`, `batch_window`, `sap_maintenance`, `finsight_maintenance`, `catchup_grace`) | Scheduler | 1 during planned pauses, including 45 min catch-up grace after each pause |
| `integration_domain_halted` | Gauge | domain, reason (`none`, `schema_change`, `auth`, `tenant_locked`, `manual`) | Scheduler / Ops Console | 1 when a domain is halted for an unplanned reason |
| `integration_odp_last_successful_delta_timestamp_seconds` | Gauge | domain, provider | SAP Extraction Agent | Last successful ODP delta per provider |
| `integration_sap_requests_total` | Counter | domain, protocol (`odata`, `rfc`) | SAP Extraction Agent | Requests to SAP (batch-window check ALR-007) |
| `integration_agent_wan_bytes_total` | Counter | direction (`tx`, `rx`) | SAP Extraction Agent | Bytes over MPLS/Direct Connect (bandwidth ALR-008) |
| `integration_agent_spool_bytes` | Gauge | - | SAP Extraction Agent | Local spool size during link outage |
| `integration_dlq_depth` | Gauge | domain, route (`OPS`, `BUSINESS_EXCEPTION`), error_class | DLQ Indexer | Unresolved DLQ items (OPEN/PARKED) |
| `integration_dlq_oldest_message_age_seconds` | Gauge | domain, route | DLQ Indexer | Age of the oldest unresolved item |
| `integration_business_exception_oldest_unacked_age_seconds` | Gauge | domain, owner_group | DLQ Indexer | BEQ acknowledgement ageing |
| `integration_recon_status` | Gauge | domain, company_code | Reconciliation Service | 0 RECONCILED, 1 VARIANCE, 2 BREAK |
| `integration_recon_variance_amount_inr` | Gauge | domain, company_code | Reconciliation Service | Absolute variance in INR |
| `integration_recon_breaks` | Gauge | domain, company_code | Reconciliation Service | Open unexplained breaks |
| `integration_recon_last_completed_timestamp_seconds` | Gauge | - | Reconciliation Service | Completion time of the daily run |
| `integration_schema_drift_detected` | Gauge | domain, entity, change_type (`additive`, `breaking`) | Agent / Transformation Engine | 1 while an unresolved `$metadata` / registry diff exists |
| `sap_rfc_connections_in_use` | Gauge | pool (`odata`, `rfc`), domain | SAP Extraction Agent (session governor) | SAP sessions in use, OData and RFC (JCo) together; hard limit 40 = 28 OData + 12 RFC (D1 section 13.4) |
| `sap_rfc_pool_utilisation` | Gauge (recording rule) | - | Prometheus | `sum(sap_rfc_connections_in_use) / 40` |
| `sap_response_time_ms` | Histogram (50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000, 60000) | service, domain | SAP Extraction Agent | SAP OData/RFC response time |
| `sap_work_process_available` | Gauge | type (`DIA`, `BTC`) | Agent (SAP Host Agent `ABAPGetWPTable`) | Free work processes |
| `finsight_api_requests_total` | Counter | tenant, endpoint_id, status (HTTP code or `timeout`), error_code | FinSight Loader | FinSight calls by status (429 rate, SLO-01) |
| `finsight_api_response_ms` | Histogram (50, 100, 250, 500, 1000, 2000, 5000, 10000, 30000) | tenant, endpoint_id | FinSight Loader | FinSight response time |
| `finsight_rate_limit_remaining` / `finsight_rate_limit_limit` | Gauge | tenant | FinSight Loader | `X-RateLimit-Remaining` / `X-RateLimit-Limit` (600) |
| `finsight_token_expiry_seconds` | Gauge | tenant | FinSight Loader | Seconds until access token expiry (TTL 3600, refresh at 2880 s) |
| `circuit_breaker_state` | Gauge | service (`cb-sap-odata`, `cb-sap-rfc`, `cb-ingestion`, `cb-kafka-producer`, `cb-finsight-TNT-MER-MC0{1,2,3}`) | Owning component | 0 Closed, 1 Open, 2 Half-Open |

State gauges (`integration_domain_paused`, `integration_domain_halted`, `integration_last_run_status`) are always exported for all 12 domains (value 0 when not applicable, reason `none`). Without this, PromQL vector arithmetic in `integration:pipeline_health:status` would drop domains.

### 3.2 Infrastructure metrics (exporters)

| Metric family | Exporter | Scrape |
|---|---|---|
| `kafka_consumergroup_lag`, `kafka_brokers`, `kafka_topic_partition_current_offset` | kafka-exporter (EKS, SASL/IAM to MSK) | 30 s |
| MSK JMX (`kafka_server_*`) and broker `node_*` | MSK open monitoring (ports 11001/11002) | 60 s |
| `node_*` | node_exporter (EKS DaemonSet, both agent VMs) | 15 s |
| `kube_*` | kube-state-metrics | 30 s |
| `pg_up`, `pg_stat_*` | postgres_exporter (`integration_control`, `recon_db`) | 30 s |
| `probe_success` | blackbox_exporter: Ingestion Gateway health, DX link ICMP to Pune DC router, FinSight `GET` health | 30 s |

---

## 4. Structured logging specification

### 4.1 Format

One JSON object per line (UTF-8), written to stdout. Fluent Bit ships it. The formal schema is `monitoring/logging_schema.json` (JSON Schema draft 2020-12). Timestamps are UTC with milliseconds. Dashboards display IST.

### 4.2 Mandatory fields (12)

| # | Field | Type | Rule / example |
|---|---|---|---|
| 1 | `timestamp` | string (RFC 3339, ms, Z) | `2025-04-15T05:00:12.345Z` |
| 2 | `level` | enum DEBUG/INFO/WARN/ERROR/FATAL | DEBUG disabled in PRD |
| 3 | `service` | enum | `sap-extraction-agent`, `ingestion-gateway`, `transformation-engine`, `finsight-loader`, `scheduler`, `reconciliation-service`, `replay-service`, `dlq-indexer`, `ops-console` |
| 4 | `environment` | enum DEV/QAS/PRD | |
| 5 | `correlation_id` | UUID v4 | Created at extraction; propagated in `X-Correlation-ID` and Kafka headers |
| 6 | `batch_id` | string or null | `BATCH-GL-202504151030-001` (replay: `-R1`) |
| 7 | `domain` | enum of 12 slugs or null | `gl` |
| 8 | `company_code` | MC01/MC02/MC03 or null | |
| 9 | `event` | dotted name `{stage}.{object}.{verb}` | `extract.package.completed`, `load.batch.accepted`, `load.batch.failed`, `dlq.message.created`, `audit.dlq.replayed` |
| 10 | `message` | string <= 4000 chars | Human-readable and PII-masked |
| 11 | `record_count` | integer or null | Records in the unit of work |
| 12 | `duration_ms` | integer or null | Elapsed time of the unit of work |

Optional fields: `error_code`, `error_class`, `error_category` (all three required when level is ERROR/FATAL), `trace_id`, `span_id`, `sap_document`, `kafka_topic`, `kafka_partition`, `kafka_offset`, `source_id`, `destination_id`, `tenant_id`, `http_status`, `finsight_error_code`, `attempt`, `dlq_id`, `transform_version`, `host`, `pod`, `audit` (boolean), `context` (object). Other top-level fields are rejected by the schema and by a Fluent Bit filter.

### 4.3 Examples

Success:

```json
{"timestamp":"2025-04-15T05:00:12.345Z","level":"INFO","service":"finsight-loader","environment":"PRD","correlation_id":"6f1c2a9e-3b7d-4c55-9a10-2f4e8b7c1d23","batch_id":"BATCH-GL-202504151030-001","domain":"gl","company_code":"MC01","event":"load.batch.accepted","message":"FinSight accepted journal-entry batch (DST-001)","record_count":1000,"duration_ms":1840,"trace_id":"4bf92f3577b34da6a3ce929d0e0e4736","span_id":"00f067aa0ba902b7","kafka_topic":"finsight.ready.gl.v1","kafka_partition":7,"kafka_offset":1048576,"destination_id":"DST-001","tenant_id":"TNT-MER-MC01","http_status":202}
```

Error:

```json
{"timestamp":"2025-04-15T05:02:41.019Z","level":"ERROR","service":"finsight-loader","environment":"PRD","correlation_id":"6f1c2a9e-3b7d-4c55-9a10-2f4e8b7c1d23","batch_id":"BATCH-GL-202504151030-001","domain":"gl","company_code":"MC01","event":"load.record.rejected","message":"422 REFERENTIAL_INTEGRITY: cost centre MC01/CC4100 not found in tenant; parked in business exception queue","record_count":1,"duration_ms":212,"error_code":"ERR-LOAD-014","error_class":"CLS-DQ-02","error_category":"DATA_QUALITY","trace_id":"4bf92f3577b34da6a3ce929d0e0e4736","span_id":"a3ce929d0e0e4736","sap_document":"MC01-2025-1900004711-003","kafka_topic":"finsight.ready.gl.v1","kafka_partition":7,"kafka_offset":1048590,"destination_id":"DST-001","tenant_id":"TNT-MER-MC01","http_status":422,"finsight_error_code":"REFERENTIAL_INTEGRITY","attempt":1,"dlq_id":"0b6f5c1e-8d2a-4f3b-9c71-5e2d4a8b9f10"}
```

### 4.4 Retention and shipping

| Log type | Pipeline | Retention |
|---|---|---|
| All operational logs | Fluent Bit (EKS DaemonSet; agent VMs over Direct Connect) -> Amazon OpenSearch domain `mer-int-logs` (ap-south-1), daily indices `int-logs-{service}-YYYY.MM.DD` | **Hot 30 days** (ISM policy: rollover daily, delete at 30 d) |
| Audit events (`audit=true` or `event` prefix `audit.`): extraction batch registered, load accepted, DLQ created/replayed/discarded, approvals, config changes | Fluent Bit -> Kinesis Data Firehose -> `s3://mer-int-audit-aps1/logs/` (SSE-KMS, Object Lock compliance mode) and also OpenSearch | **Cold 8 years** (Companies Act sec 128) |
| Operational logs archive (forensics) | Firehose -> `s3://mer-int-raw-aps1/logs/` -> Glacier Instant Retrieval after 30 d | 1 year |

### 4.5 PII and secret masking rules

Masking is applied in the logging library before the record is written, and again in a Fluent Bit Lua filter as a safety net.

| Data | Rule | Example |
|---|---|---|
| Vendor/customer names (NAME1), addresses, contact persons, phone, e-mail | Never logged; log IDs only (LIFNR/KUNNR) | `vendor=100045` |
| Bank account number (FEBEP/LFBK BANKN), IBAN | Mask all but last 4 | `XXXXXXXX4821` |
| PAN | Mask characters 4-9 | `ABC******F` |
| GSTIN | Keep state code + last 3 | `27**********1Z5` |
| Amounts at record level | Not logged in INFO messages; aggregates (batch totals) allowed | `batch_total_inr=1250000.00` |
| OAuth tokens, `Authorization`, client secret, SAP certificate, cookies | Never logged; header values replaced by `[REDACTED]` | |
| Payload bodies | Never logged; reference the S3 object (claim check / DLQ) instead | |

D7 covers this with a test that searches OpenSearch for regex patterns (PAN `[A-Z]{5}[0-9]{4}[A-Z]`, 9-18 digit account numbers, `Bearer `) and expects zero hits.

---

## 5. Distributed tracing

- **Instrumentation:** OpenTelemetry SDKs in all services. Auto-instrumentation covers HTTP clients/servers, the Kafka client, psycopg and boto3. Manual spans cover `extract.package`, `transform.record_batch`, `load.batch` and `recon.run`.
- **Propagation:** W3C Trace Context.
  - Agent -> Ingestion Gateway: HTTP `traceparent` / `tracestate` + `X-Correlation-ID`.
  - Gateway -> Kafka -> Transformation Engine -> Kafka -> Loader: Kafka record headers `traceparent`, `tracestate` and `x-correlation-id`, copied to every derived record.
  - Loader -> FinSight: `traceparent` + `X-Correlation-ID` + `X-Batch-ID`, so FinSight support can correlate.
  - Webhook `batch.completed` / `batch.failed` is linked by `X-Batch-ID` (span link).
- **Resource attributes:** `service.name` (same values as the log `service` field), `deployment.environment`, `meridian.domain`, `meridian.company_code`, `meridian.batch_id`.
- **Sampling:** SDKs record 100% and export to an OTel Collector gateway tier. A `loadbalancing` exporter routes by trace ID, so all spans of a trace reach the same collector. The `tail_sampling` processor keeps **100% of traces containing an error span** (`status_code=ERROR`) or any span > 5 s, plus a **10% probabilistic sample** of the rest. `decision_wait` is 30 s. Because Kafka hops can delay later spans beyond `decision_wait`, each stage segment is sampled with the same trace-ID-ratio decision. Error segments are always kept, so an error trace is complete from the failing stage onwards.
- **Backend:** Jaeger (collector + query on EKS) with storage on the OpenSearch domain `mer-int-logs` (index prefix `jaeger-`), retention 7 days. Grafana has a Jaeger data source, and the logs-to-traces link uses `trace_id`.

---

## 6. Alert rules

Severity follows the baseline: **P1** page 24x7 (ack 5 min, resolve 1 h); **P2** page in business hours (ack 15 min, resolve 4 h); **P3** ticket (next business day); **P4** weekly review. Business hours are 09:00-19:00 IST Mon-Sat.

Channels by severity (from `monitoring/alertmanager_routes.yaml`):

| Severity | Channel |
|---|---|
| P1 | PagerDuty service `MER-INT-P1` + Teams `#int-ops` + Nagios passive check |
| P2 | PagerDuty `MER-INT-P2` in business hours; Teams `#int-ops` + email at all times |
| P3 | ITSM ticket (email-to-ticket, group Integration-FinSight) + Teams |
| P4 | Weekly email digest |

The full expressions are in `monitoring/prometheus_alert_rules.yaml`. The table gives the condition in short form. Runbook sections are in D8 (`runbooks/D8_Deployment_Runbook_v1.md`, explicit anchors `#rb-NN`).

| ID | Name | Condition (PromQL, abbreviated) | For | Sev | Channel | Recipient | Automated action | Runbook (D8) |
|---|---|---|---|---|---|---|---|---|
| ALR-001 | PipelineHealthRed | `max by (domain)(integration:pipeline_health:status) == 2` | 5m | P1 | PagerDuty + Teams + Nagios | FDE on-call | Incident timeline; CFO office email if Tier 1 | RB-01 |
| ALR-002 | ErrorRateCritical | `100 * integration:error_ratio:rate5m > 5` and request rate > 0.2/s | 5m | P1 | PagerDuty + Teams | FDE on-call | Retry budget continues to cap retries | RB-02 |
| ALR-003 | DlqDepthCritical | `sum(integration_dlq_depth) > 500` | 5m | P1 | PagerDuty + Teams | FDE on-call | Ops Console groups DLQ by error code | RB-03 |
| ALR-004 | ReconciliationBreak | `max by (domain, company_code)(integration_recon_status) == 2` | 5m | P2 | PagerDuty (BH) + Teams + email | Data steward, FDE on-call | Break report attached | RB-04 |
| ALR-005 | SapRfcPoolHigh | `sum(sap_rfc_connections_in_use) > 35` (> 90% of 40) | 5m | P1 | PagerDuty + Teams | FDE on-call; Priya Deshmukh informed | Agent stops admitting new SAP sessions (OData + RFC) until < 30 | RB-05 |
| ALR-006 | OdpDeltaMissed | `time() - integration_odp_last_successful_delta_timestamp_seconds > 3900` unless domain paused | 5m | P2 | PagerDuty (BH) + Teams | FDE on-call, SAP Basis | One immediate delta attempt (within 30-min provider limit) | RB-06 |
| ALR-007 | BatchWindowViolation | `sum(increase(integration_sap_requests_total[2m])) > 0` and `integration:ist_batch_window == 1` | 3m | P2 | PagerDuty (BH) + Teams + email | FDE on-call; Priya Deshmukh | Webhook kill switch `extraction.enabled=false` until 04:30 | RB-07 |
| ALR-008 | BandwidthBusinessHoursExceeded | `sum(rate(integration_agent_wan_bytes_total{direction="tx"}[5m])) * 8 > 100e6` in business hours | 5m | P2 | PagerDuty (BH) + Teams | FDE on-call; Rajesh Venkataraman informed | Agent rate limiter -20% | RB-07 |
| ALR-009 | DataFreshnessSlaExceeded | `time() - min by (domain)(integration_last_successful_load_timestamp_seconds) > SLA` unless paused | 10m | P3 | Ticket + Teams | FDE on-call | - | RB-01 |
| ALR-010 | ThroughputBelowBaseline | load rate < 50% of `offset 7d` baseline (baseline > 1 rec/s), business hours | 30m | P3 | Ticket + Teams | FDE on-call | - | RB-02 |
| ALR-011 | ApiLatencyP95High | `histogram_quantile(0.95, ... integration_api_duration_seconds_bucket) > 5` | 10m | P3 | Ticket + Teams | FDE on-call | - | RB-09 |
| ALR-012 | FinSightAuthFailure | `increase(integration_errors_total{error_code=~"ERR-LOAD-005\|006\|007\|ERR-SYS-006"}[10m]) > 0` | 0m | P2 | PagerDuty (BH) + Teams + email | Security team; Marcus Wei (scopes) | Re-authenticate once; pause affected domain | RB-08 |
| ALR-013 | FinSightTokenAcquisitionFailed | `min by (tenant)(finsight_token_expiry_seconds) < 300` or ERR-LOAD-021 | 1m | P1 | PagerDuty + Teams | FDE on-call; Security | Token endpoint retry with backoff | RB-08 |
| ALR-014 | FinSightRateLimitHeadroomLow | `avg_over_time(remaining[5m]) / avg_over_time(limit[5m]) < 0.10` | 5m | P2 | PagerDuty (BH) + Teams | FDE on-call; Marcus Wei | Loader token bucket -20% for 5 min | RB-09 |
| ALR-015 | FinSight429RateHigh | `rate(finsight_api_requests_total{status="429"}[5m]) * 60 > 5` | 10m | P3 | Ticket + Teams | FDE on-call | Retry-After honoured | RB-09 |
| ALR-016 | CircuitBreakerOpen | `max by (service)(circuit_breaker_state) == 1` | 1m | P2 | PagerDuty (BH) + Teams | FDE on-call; Marcus Wei (FinSight) / Priya Deshmukh (SAP) | Half-open probes after 60 s (doubling to 15 min) | RB-09 |
| ALR-017 | KafkaBrokerDown | `max(kafka_brokers) < 3` or ERR-SYS-001 | 2m | P1 | PagerDuty + Teams + Nagios | FDE on-call; Marcus Wei (AWS) | `cb-kafka-producer` opens; agent spools | RB-10 |
| ALR-018 | DiskSpaceLow | `node_disk_utilisation > 0.90` (ERR-SYS-002, < 10% free) | 10m | P2 | PagerDuty (BH) + Teams + email | FDE on-call; infra team | Log archive job; expansion request | RB-11 |
| ALR-019 | NodeResourceHigh | `node_cpu_utilisation > 0.9` or `node_memory_utilisation > 0.9` | 15m | P2 | PagerDuty (BH) + Teams | FDE on-call | Karpenter/Cluster Autoscaler adds nodes | RB-11 |
| ALR-020 | KafkaConsumerLagHigh | `sum by (consumergroup, topic)(kafka_consumergroup_lag{topic!~"dlq[.].*"}) > 50000` | 10m | P2 | PagerDuty (BH) + Teams | FDE on-call | KEDA scales consumers up to partition count | RB-10 |
| ALR-021 | SchemaChangeBreaking | `integration_schema_drift_detected{change_type="breaking"} == 1` or ERR-EXT-003 / ERR-MAP-007 | 0m | P1 | PagerDuty + Teams + email | FDE on-call; Integration Lead; Priya Deshmukh | Domain flag off, `cg-transform-<slug>` paused, raw buffered 7 days (D4 Section 10) | RB-12 |
| ALR-022 | FinSightTenantLockedOrUnmapped | ERR-LOAD-008 or ERR-MAP-008 in 10m | 0m | P2 | PagerDuty (BH) + email | Project manager; Marcus Wei | `cb-finsight-{tenant}` forced open | RB-13 |
| ALR-023 | DlqMessageAged | `integration_dlq_oldest_message_age_seconds{route="OPS"} > 86400` | 30m | P3 | Ticket + Teams | FDE on-call | - | RB-03 |
| ALR-024 | BusinessExceptionAging | `integration_business_exception_oldest_unacked_age_seconds > 86400` in business hours | 30m | P3 | Ticket + Teams | GL/AP/AR/CO owner groups (D4 Section 8.7) | Ticket to owner group; Teams reminder | RB-14 |
| ALR-025 | SapAuthFailure | ERR-EXT-007 in 10m | 0m | P2 | PagerDuty (BH) + email | Priya Deshmukh (SAP Basis) | Affected extraction stopped | RB-05 |
| ALR-026 | ErrorBudgetFastBurn | SLI error ratio 1h and 5m > 14.4 x 0.005, business hours | 2m | P2 | PagerDuty (BH) + Teams | FDE on-call; Integration Lead | Argo CD sync window blocks non-urgent deploys | RB-17 |
| ALR-027 | ReconJobNotCompleted | no `integration_recon_last_completed_timestamp_seconds` today and IST time >= 08:00 | 5m | P2 | PagerDuty (BH) + Teams | FDE on-call | Airflow `recon_daily` re-triggered once | RB-04 |
| ALR-028 | ControlStoreDown | `pg_up == 0` for `integration_control` or ERR-SYS-003 | 2m | P1 | PagerDuty + Teams + Nagios | FDE on-call; Marcus Wei | Loaders pause | RB-15 |
| ALR-029 | PodCrashLooping | CrashLoopBackOff or > 3 restarts in 15m (`namespace="integration"`) | 5m | P2 | PagerDuty (BH) + Teams | FDE on-call | Poison-message skip after 3 crashes on one offset | RB-11 |
| ALR-030 | SapAgentUnreachable | `probe_success{job="blackbox-dx-link"} == 0` or both agent VMs `up == 0` | 3m | P1 | PagerDuty + Teams + Nagios | FDE on-call; Rajesh Venkataraman (network) | Agent spools locally; delta tokens frozen | RB-16 |
| ALR-031 | StaleExchangeRateUsed | ERR-MAP-005 in last 24h | 0m | P4 | Weekly email | Finance data steward | Weekly review list | RB-14 |
| ALR-032 | ErrorBudgetSlowBurn | SLI error ratio 6h and 30m > 6 x 0.005 | 15m | P3 | Ticket + Teams | FDE on-call | - | RB-17 |
| ALR-033 | E2eLatencyP95SlaBreach | `histogram_quantile(0.95, ... integration_e2e_latency_seconds_bucket[1h]) > SLA` in business hours | 15m | P2 | PagerDuty (BH) + Teams | FDE on-call | - | RB-01 |
| ALR-034 | SchemaChangeAdditive | `integration_schema_drift_detected{change_type="additive"} == 1` | 0m | P3 | Ticket + Teams | FDE on-call | Mapping ticket | RB-12 |

There are **34 alert rules**. All are expressed in PromQL in the rules file, and 14 recording rules support them.

The brief's required alert topics map as follows:

| Required topic | Alert(s) |
|---|---|
| SAP RFC pool > 35 | ALR-005 |
| ODP delta missed | ALR-006 |
| Batch window violation | ALR-007 |
| Bandwidth > 100 Mbps in business hours | ALR-008 |
| E2E freshness SLA | ALR-009, ALR-033 |
| DLQ depth | ALR-003, ALR-023 |
| Recon breaks | ALR-004, ALR-027 |
| Token failures | ALR-012, ALR-013 |
| 429 rate | ALR-015 |
| Circuit open | ALR-016 |
| Kafka broker down (ERR-SYS-001) | ALR-017 |
| Disk < 10% (ERR-SYS-002) | ALR-018 |
| Consumer lag | ALR-020 |
| Schema change | ALR-021, ALR-034 |

### 6.1 Maintenance muting and inhibition

- Alerts with `scope="finsight"` are muted on the 1st Sunday, 02:00-06:30 IST: the FinSight window plus 30 min of drain.
- Alerts with `scope="sap"` are muted from 22:00 on the 2nd/4th Saturday until Sunday 06:30 IST.
- The SAP batch window and catch-up grace are handled in PromQL through `integration_domain_paused`, so freshness alerts do not fire for planned pauses.
- Inhibitions:
  - ALR-017 (Kafka down) suppresses lag, error-rate and throughput alerts.
  - ALR-030 (agent unreachable) suppresses ODP and freshness alerts.
  - ALR-021 (schema change halt) suppresses ALR-001/009/033 for the same domain.
  - ALR-028 (control store down) suppresses loader symptoms.

### 6.2 Verification

- `promtool check rules monitoring/prometheus_alert_rules.yaml`: SUCCESS, 48 rules.
- `amtool check-config monitoring/alertmanager_routes.yaml`: SUCCESS.
- A promtool unit test confirmed the following:
  - The MON-001 status gives YELLOW at 2.5 h stale, RED at > 4 h, and PAUSED for a paused domain.
  - IST business-hours detection works.
  - The templated `scope` label on ALR-016 resolves correctly.
  - ALR-001 and ALR-005 fire with the expected labels.
- In QAS, every alert is fired once by fault injection (D7 `TST-FIN-*`) before go-live.

---

## 7. SLOs, SLIs and error budgets

| SLO ID | SLO | SLI (measurement) | Target / window | Error budget | Alerting |
|---|---|---|---|---|---|
| SLO-01 | Business-hours availability of the load path | 1 - (FinSight requests with 5xx/timeout) / (all FinSight requests), 09:00-19:00 IST Mon-Sat. DQ/contract 4xx are excluded (counted in D5 DQ metrics) | 99.5% monthly | 0.5% of requests. About 78 min of full outage per month (26 days x 10 h x 0.005 = 1.3 h) | ALR-026 fast burn (14.4x, 1h/5m), ALR-032 slow burn (6x, 6h/30m) |
| SLO-02 | Tier 1 freshness (GL, AP, AR, Bank) | Share of Tier 1 records with `integration_e2e_latency_seconds` <= 2700 | >= 95% of records per business day (P95 <= 45 min) | 5% of records may exceed 45 min | ALR-033, ALR-009 |
| SLO-03 | Tier 2 freshness (ML, PO, SO, Inventory) | Share of Tier 2 records with latency <= 3600 | >= 95% per business day (P95 <= 60 min) | 5% of records | ALR-033, ALR-009 |
| SLO-04 | Tier 3 by 07:00 IST | Days on which all Tier 3 domains completed by 07:00 IST | 29 of 30 days | 1 late day / 30 days | ALR-009 |
| SLO-05 | Reconciliation | Days with zero unexplained breaks at T+1 09:00 IST | 100% | None; every miss gets a post-incident review | ALR-004, ALR-027 |
| SLO-06 | DLQ rate (non-DQ classes) | Records to DLQ with class TRN/PRM/SYS / records processed per day | < 0.1% | - | ALR-003, ALR-023 |

**Error budget policy:**

| Budget consumed in the month | Action |
|---|---|
| > 50% | Non-urgent releases need Integration Lead approval (Argo CD sync window) |
| > 100% | Change freeze except reliability fixes; post-incident review with Marcus Wei and Rajesh Venkataraman; findings go into the monthly report to the CFO |

The budget resets on the 1st of each month.

---

## 8. Monitoring technology stack and configuration

| Component | Configuration |
|---|---|
| **Prometheus (in-cluster)** | kube-prometheus-stack Helm chart in EKS namespace `monitoring` (mer-int-prod, ap-south-1). Two replicas (HA pair), local retention 15 d, scrape interval 15 s / 30 s. Loads `monitoring/prometheus_alert_rules.yaml` as a `PrometheusRule` CRD (Argo CD managed). Scrapes the on-prem agent VMs over Direct Connect (ports 9100 node_exporter and 9464 agent metrics, mTLS, firewall allow-list from EKS node subnets only). `remote_write` to AMP with SigV4 via IRSA role `mer-int-prom-remote-write` (`aps:RemoteWrite`) through the AMP VPC interface endpoint |
| **Amazon Managed Service for Prometheus** | Workspace `mer-int-prod-amp`, ap-south-1, default 150-day retention. Long-term query source for Grafana (`aps:QueryMetrics` role `mer-int-grafana-query`). Region is in India per RBI localisation; no cross-region copy except DR workspace in ap-south-2 |
| **Grafana** | Amazon Managed Grafana workspace `mer-int-grafana` (ap-south-1), Grafana 10.4, **Azure AD SSO via SAML**. Group-to-role mapping: `GRP-INT-ADMIN` -> Admin, `GRP-INT-OPS` -> Editor, `GRP-FIN-VIEW` / `GRP-AUDIT` -> Viewer. Data sources: AMP (SigV4), OpenSearch (logs), Jaeger (traces). Dashboard JSON provisioned from Git. The client's existing on-prem Grafana can add the same AMP data source (SigV4 with an IAM role for read only) and import the same JSON. If self-hosted Grafana is used instead, `grafana.ini` `[auth.azuread]` has `enabled=true`, `client_id`/`client_secret` from Key Vault/Secrets Manager, `auth_url=https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize`, `allowed_groups=<GRP-INT-* object IDs>`, `role_attribute_strict=true` |
| **Alertmanager** | 3 replicas (gossip cluster) in namespace `monitoring`. Config `monitoring/alertmanager_routes.yaml`. PagerDuty routing keys, Teams webhook and SES SMTP password mounted from AWS Secrets Manager (Secrets Store CSI driver) |
| **Amazon OpenSearch** | Domain `mer-int-logs`, OpenSearch 2.13, 3 x `r6g.large.search` data nodes + 3 dedicated masters across 3 AZs, 500 GB gp3 per node, encryption at rest (KMS) and node-to-node, fine-grained access control mapped to Azure AD via SAML for OpenSearch Dashboards. ISM policy `int-logs-30d`. Index template enforces the logging schema field types |
| **Fluent Bit** | DaemonSet on EKS. systemd service on agent VMs with a local filesystem buffer of 5 GB for link outages. Outputs: `opensearch` (all logs) and `kinesis_firehose` (audit events, and all logs to archive). Lua filter for PII masking (Section 4.5) |
| **OpenTelemetry Collector + Jaeger** | OTel Collector agent (DaemonSet) -> gateway (Deployment, 3 replicas, `loadbalancing` exporter by traceID) with `tail_sampling` (errors 100%, latency > 5 s 100%, probabilistic 10%) -> Jaeger collector. Jaeger query UI behind the Ops Console SSO |
| **PagerDuty** | Services `MER-INT-P1` (24x7 urgency high) and `MER-INT-P2` (high urgency in support hours 09:00-19:00 IST Mon-Sat, low otherwise), Events API v2 integration. Schedule `MER-INT-FDE` (weekly rotation) and escalation policy (Section 10) |
| **MS Teams / email / ITSM** | Teams channel `#int-ops` (Workflows incoming webhook); finance channels per D4 Section 8.7; Amazon SES (ap-south-1) for email; client ITSM email-to-ticket address for P3 |
| **Nagios integration** | The client NOC keeps Nagios as its single pane. (1) Alertmanager `webhook_configs` -> `nrdp-bridge` (small service in `monitoring`) -> Nagios **NRDP** passive check results for host `MER-FinSight-Integration`, one service per `alert_id` (P1 -> CRITICAL, P2 -> WARNING, resolved -> OK). (2) Existing Nagios NRPE checks on the two agent VMs (CPU, disk, process `sap-extraction-agent`) stay unchanged. (3) A Nagios `check_http` on the Ingestion Gateway `/healthz` through Direct Connect gives the NOC an independent view |

---

## 9. Dashboards beyond the overview

| Dashboard | Audience | Content |
|---|---|---|
| Integration Overview (`mer-int-overview`) | NOC, FDE on-call | The 12 Appendix F panels |
| Domain drill-down (one per domain, generated from the overview with `$domain` fixed) | FDE, data stewards | Per-company-code throughput, DLQ by error code, recon trend |
| CFO freshness view | CFO office (Ananya Krishnan) | MON-001, MON-006, MON-009 only, read-only, refresh 5 min |
| SLO dashboard | Integration Lead, Marcus Wei | SLO-01..06 attainment and burn rates |

---

## 10. On-call and escalation

| Level | Who | Engaged when | Ack target |
|---|---|---|---|
| L1 | FDE on-call (Zetheta), weekly rota, PagerDuty schedule `MER-INT-FDE` | All P1 (24x7), P2 (business hours) | P1 5 min, P2 15 min |
| L2 | Zetheta Integration Lead | P1 not acked in 10 min or not mitigated in 30 min; any P2 open > 2 h; any schema-change halt | 10 min |
| L3 (platform) | Marcus Wei, Zetheta Platform Engineer | FinSight-side faults (tenant locked, 5xx, scopes, rate limits), AWS/MSK/EKS issues | 15 min |
| L3 (client) | Rajesh Venkataraman, VP IT Infrastructure (network, Direct Connect, VMs); Priya Deshmukh, SAP Basis (RFC, ODP, Gateway, support packs) | On-prem, SAP or network root cause | 15 min (business hours), 30 min (out of hours, P1 only) |
| Inform | CFO Ananya Krishnan; Head of Internal Audit Dr. Sanjay Kulkarni | Tier 1 stale > 4 h, schema-change halt of GL, recon break not explained by 09:00 | Email/Teams notice |

- **Handover:** a weekly 30-minute review on Monday 10:00 IST covers open incidents, P3/P4 backlog (ALR-031, ALR-032), error budget and DLQ ageing.
- **Post-incident review** is required within 3 business days for every P1 and every SLO-05 miss.
- **Runbooks:** D8 contains `RB-01` .. `RB-17`. Each alert's `runbook_url` points to them:
  - RB-01 freshness/health
  - RB-02 error spikes
  - RB-03 DLQ
  - RB-04 recon
  - RB-05 SAP RFC/auth
  - RB-06 ODP delta
  - RB-07 constraints (batch window/bandwidth)
  - RB-08 FinSight auth
  - RB-09 FinSight rate limit/circuit/latency
  - RB-10 Kafka
  - RB-11 nodes/disk/pods
  - RB-12 schema change
  - RB-13 tenant
  - RB-14 business exceptions
  - RB-15 control store
  - RB-16 agent/DX link
  - RB-17 error budget

---

## 11. References

- Google SRE Book, ch. 6 "Monitoring Distributed Systems" and SRE Workbook ch. 5 "Alerting on SLOs" (multiwindow burn rates).
- Prometheus documentation: recording rules, alerting rules, `promtool` unit tests; Alertmanager configuration (`time_intervals`, `inhibit_rules`, `msteams_configs`).
- Grafana dashboard JSON model (schemaVersion 39); Amazon Managed Grafana SAML with Azure AD.
- Amazon Managed Service for Prometheus remote write with SigV4; Amazon OpenSearch Index State Management.
- OpenTelemetry specification: W3C Trace Context propagation; Collector `tail_sampling` and `loadbalancing` exporter.
- Nagios NRDP documentation (passive checks).
- Hohpe & Woolf, *Enterprise Integration Patterns* (Wire Tap, Control Bus).
