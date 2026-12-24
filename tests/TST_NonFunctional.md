| Field | Value |
|---|---|
| Document ID | D7-TST-NFR |
| Title | Non-Functional Test Scenarios TST-NFR-001 to TST-NFR-005 |
| Version | v1.0 |
| Date | Project Day 11 |
| Author | `Vinet Kakadea` |
| Status | Draft for review |

Parent document: [D7 Integration Testing Plan](../docs/D7_Integration_Testing_Plan_v1.md). Requirement IDs from D0, error and alert IDs from D4. Common preconditions CP-1..CP-5 from [TST_Functional.md](TST_Functional.md) apply.

Default environment: **PERF** (production-sized EKS node groups and MSK `kafka.m7g.large` x3 as in D1 section 11.7, in account `mer-int-qa`, namespace `integration-perf`). Source: SAP S4Q client 300 for SAP-touching tests; for volumes S4Q cannot generate, the **SAP replay stub** publishes recorded ODP packages from `s3://mer-int-raw-aps1/qa/replay/` into `sap.raw.*.v1`. Target: FinSight sandbox `TNT-MER-MC01-SBX` for bounded runs, and a **FinSight mock** (Prism from the D2 OpenAPI file, with WireMock rate-limit rules: 600 req/min, burst 50) for runs that would exceed sandbox quotas. Results recorded from Prometheus/Grafana panels MON-002, MON-003, MON-007, MON-010, MON-011.

Baseline numbers used below: average 70,000 transactions/day (≈175,000 extracted records at 2.5 records per transaction, D0 ASM-03); 5x peak 350,000 transactions/day; 10x design 700,000/day (≈1.75M records). FinSight limits: 600 requests/min per tenant, burst 50, 1,000 records or 5 MB per batch call. Loader quota per tenant: 480 req/min (80% of 600, split per domain in D1 section 11.6), leaving headroom for retries.

---

## TST-NFR-001 Peak load: 500,000 GL entries in one batch

| Field | Value |
|---|---|
| Appendix G ID | TST-NFR-001 |
| Objective | Process a single 500,000-line GL batch end to end within the 2-hour SLA with no OOM and no data loss. |
| Requirements | NFR-04, NFR-07, FR-15 |
| Error codes | ERR-LOAD-018 (client-side batch split), ERR-SYS-004 (must not occur) |
| Priority | P1 |
| Preconditions | PERF environment scaled to production replica counts (Transformation GL: 6 pods, Loader GL: 4 pods, HPA max 12); `finsight.ready.gl.v1` 24 partitions; JVM/Python memory limits as per Helm values (`transform-gl` 1 GiB limit). |
| Test data | 500,000 GL lines (MC01 70%, MC02 15%, MC03 15%), 10 ODP packages of 50,000 rows each; 2% foreign currency, 0.5% reversals, 0.1% special periods; total debit = total credit. |
| Automation | SAP replay stub + k6 (`tests/automation/k6_load_test.js`, `SCENARIO=peak`) for the direct-API leg; Prometheus queries asserted by pytest `perf_assert.py`. |

**Steps**
1. Publish the 10 packages to `sap.raw.gl.v1` via the replay stub (simulates 4 parallel ODP package reads).
2. Let Transformation and Loader run; Loader respects its 480 req/min normal-load quota (+ 60 req/min retry budget) (500 calls of 1,000 records). Include 5 records with 6 KB text so one batch exceeds 5 MB and must be auto-split (ERR-LOAD-018).
3. Separately run k6 `peak` scenario against the mock to measure DST-001 platform latency under the same volume.
4. Run `recon_batch` for all resulting `BATCH-GL-*` IDs.

**Expected result / pass criteria**
- End-to-end duration (first raw message -> last FinSight acceptance) <= 120 minutes; internal target <= 30 minutes.
- `kube_pod_container_status_last_terminated_reason{reason="OOMKilled"}` = 0; pod memory peak <= 80% of limit.
- Records: extracted 500,000 = loaded + DLQ; DLQ <= 0.1% and every DLQ record has an error code; recon `RECONCILED`.
- Consumer lag on `finsight.ready.gl.v1` returns to < 1,000 messages within 10 minutes after the last raw message.
- Oversized batch split automatically into two calls, each <= 5 MB; split not counted as a retry.
- Extra NFR-04 check: a 30-minute delta of 70,000 records (10x) is processed ingest -> FinSight 202 in <= 10 minutes P95 over 5 repetitions.

---

## TST-NFR-002 Concurrency: all 12 extractions at once

| Field | Value |
|---|---|
| Appendix G ID | TST-NFR-002 |
| Objective | All 12 source extractions run simultaneously (stagger disabled) without deadlocks, resource contention, or breaching SAP limits. |
| Requirements | NFR-05, FR-01, FR-02, FR-03 |
| Error codes (must not occur) | ERR-EXT-002, ERR-EXT-008 |
| Priority | P1 |
| Preconditions | S4Q with production-like work process configuration (Basis: Priya Deshmukh's team present); global SAP session limit 40 in the Extraction Agent = 28 OData + 12 RFC, per-domain/group quotas as in D1 section 13.4 and D4 section 6 (gl, ap, ar, bank 4 OData each; Tier 2 group 4; Tier 3 group 4 OData + 4 RFC; recon/backfill 4 OData; hierarchy reads/reserve 8 RFC). |
| Test data | 1 day of SYN-MER-01 deltas pending in all 12 providers (~70,000 records). |
| Automation | Airflow `test_all_domains_parallel` DAG; SAP metrics via agent exporter (`sap_rfc_pool_utilisation`, `sap_response_time_ms`); SM50/SM66/ST22/SM12 snapshot by Basis; pytest assertions on Prometheus and `pg_stat_database`. |

**Steps**
1. Set `scheduler.stagger.enabled=false` in QAS config; trigger all 12 extraction DAGs within the same minute.
2. Every 60 s capture RFC pool utilisation, SAP dialog response time, free work processes.
3. After completion check ST22 dumps, SM12 locks, PostgreSQL deadlock counter, Kafka producer errors.

**Expected result / pass criteria**
- 12/12 extractions complete successfully; all batches reconcile.
- Peak SAP sessions used <= 40 (never 50), RFC sessions <= 12; no domain exceeds its quota; parallel OData requests per provider <= 4; no second delta request started for a provider while one is running (no ERR-EXT-008).
- SAP dialog response time increase <= 10% vs baseline measured 1 hour before; free dialog work processes never 0.
- ST22 new dumps for user `INT_FINSIGHT` = 0; SM12 locks held by `INT_FINSIGHT` after run = 0; `pg_stat_database.deadlocks` delta = 0.

---

## TST-NFR-003 Latency: 500 concurrent FinSight API requests

| Field | Value |
|---|---|
| Appendix G ID | TST-NFR-003 |
| Objective | Measure DST-001 latency under 500 concurrent batch calls and prove the Loader stays within rate limits. |
| Requirements | FR-15, NFR-04 |
| Error codes | ERR-LOAD-001 (expected only on raw leg), ALR-014 / ALR-015 |
| Priority | P1 |
| Preconditions | FinSight sandbox capacity booked with Marcus Wei (platform team) or mock with sandbox-calibrated latency profile. |
| Test data | 500 batches x 1,000 GL lines (generated by k6 script). |
| Automation | k6 `SCENARIO=concurrency` (raw platform leg); Loader leg via replay stub; thresholds in script. |

**Steps**
1. Raw leg: k6 500 VUs, 1 request each, no client-side limiter.
2. Loader leg: same 500 batches published to `finsight.ready.gl.v1`; Loader applies its token bucket (480 req/min per tenant normal load + 60 req/min retry budget, burst <= 50).
3. Collect P50/P95/P99 latency, 429 count, Retry-After compliance.

**Expected result / pass criteria**
- P95 latency of accepted requests < 5 s (both legs); P99 < 10 s.
- Raw leg: 429 responses only for requests beyond burst 50 / 600 per minute; no 5xx.
- Loader leg: 429 rate <= 1% of calls; 100% of batches eventually accepted; every 429 followed by a wait >= Retry-After (verified from logs).

---

## TST-NFR-004 Scalability: 1K to 100K records

| Field | Value |
|---|---|
| Appendix G ID | TST-NFR-004 |
| Objective | Show linear throughput scaling, find the ceiling, and confirm no degradation below it. |
| Requirements | NFR-07, NFR-04 |
| Priority | P2 |
| Preconditions | HPA enabled (CPU 70% target, Kafka lag metric via KEDA); mock target with rate limit raised per tenant to isolate pipeline ceiling, then rerun at real 600 req/min. |
| Test data | Steps of 1K, 5K, 10K, 25K, 50K, 100K GL records, 15-minute plateau each. |
| Automation | Replay stub step mode + Prometheus `rate(records_processed_total[5m])`; regression fit in pytest `perf_assert.py`. |

**Steps**
1. Run each step; record throughput (records/s), P95 transform latency, pod counts, CPU.
2. Repeat the 50K and 100K steps with real 600 req/min limit to find the platform-bound ceiling.

**Expected result / pass criteria**
- Throughput vs offered load linear up to ceiling (R² >= 0.95).
- Ceiling documented; must be >= 10x average (700,000/day ≈ 8.1 records/s sustained; 1-hour burst of 70,000 records ≈ 19.4 records/s) with >= 3x margin.
- Below the ceiling, P95 per-record pipeline latency degrades <= 20% between 1K and the last step below ceiling.
- Expected platform-bound ceiling with 1,000-record batches: 600 req/min x 1,000 = 10,000 records/s per tenant (far above need).

---

## TST-NFR-005 Endurance: 24-hour continuous operation

| Field | Value |
|---|---|
| Appendix G ID | TST-NFR-005 |
| Objective | 24 hours at 1.5x average load without memory leaks, connection exhaustion or throughput drift; blackout window handled. |
| Requirements | NFR-09, NFR-05, NFR-01, FR-21 |
| Priority | P1 |
| Preconditions | Run starts 09:00 IST; includes the 01:00-04:30 batch-window blackout. |
| Test data | 105,000 transactions over 24 h following the day profile (business-hour heavy), all 12 domains. |
| Automation | Replay stub + S4Q trickle postings (1 doc/min via pyrfc) so the real ODP path is exercised; Prometheus assertions; Grafana snapshot saved. |

**Steps**
1. Start load; snapshot memory, RSS, open connections (RFC, PostgreSQL, HTTP pool) per pod every 15 minutes.
2. Observe blackout at 01:00 (extraction paused) and catch-up at 04:45.
3. At 09:00 next day stop and run `recon_eod_full`.

**Expected result / pass criteria**
- Pod memory growth after 1-hour warm-up <= 5% over remaining 23 h (linear fit slope ~0); no restarts.
- RFC connections, DB connections and HTTP keep-alive pool sizes stable within ±5 of warm-up level.
- Hourly throughput coefficient of variation <= 10% for equal offered load.
- Proactive token refresh at 80% of TTL with zero 401 errors: at least 29 refreshes per tenant at TTL 3,600 s, or at least 119 at the 15-minute TTL used for Wave 1 under decision memo DM-01 (D9 section 6).
- Tier 1 freshness P95 <= 45 min outside blackout; backlog after 04:45 cleared by 05:30.
- Recon: zero unexplained breaks.
