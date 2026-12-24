| Field | Value |
|---|---|
| Document ID | D7-TST-FIN |
| Title | Failure Injection Test Scenarios TST-FIN-001 to TST-FIN-005 |
| Version | v1.0 |
| Date | Project Day 11 |
| Author | `Vinet Kakadea` |
| Status | Draft for review |

Parent document: [D7 Integration Testing Plan](../docs/D7_Integration_Testing_Plan_v1.md). Requirement IDs from D0; error codes, retry policies (RP-*), breaker instances (`cb-*`) and alert IDs from D4. Appendix G names these `TST-FLR-NNN`; the baseline prefix is `TST-FIN-NNN` with the same numbers (TST-FLR-001 = TST-FIN-001). Common preconditions CP-1..CP-5 from [TST_Functional.md](TST_Functional.md) apply.

Default environment: **QAS** (S4Q/300, `mer-int-qa`). Fault tools:
- **Toxiproxy** on the on-prem Extraction Agent VMs, in front of SAP Gateway HTTPS (`sapgw-q.meridian.local:44300`) and SAP RFC gateway (`sapq-ci.meridian.local:3300`).
- **Chaos Mesh** on EKS (`NetworkChaos`, `PodChaos`, `StressChaos`) for Loader/Transformation pods.
- **AWS FIS / MSK reboot-broker API** for Kafka broker failure.
- **WireMock FinSight mock** (fault stubs) where the sandbox cannot be made to fail on demand.

Circuit breaker parameters under test (D4): open at >= 50% failures over 20-call window (min 10 calls) or 5 consecutive failures; open 60 s, doubling to max 15 min; half-open 3 probes; close after 3 successes.

---

## TST-FIN-001 SAP RFC/OData connection failure mid-batch

| Field | Value |
|---|---|
| Appendix G ID | TST-FLR-001 |
| Objective | When SAP connectivity drops mid-batch, the circuit breaker opens, already-extracted packages are preserved, and recovery is automatic without loss or duplicates. |
| Requirements | FR-05, FR-16, NFR-05, NFR-10 |
| Error codes / classes | ERR-EXT-001 (RFC), ERR-EXT-005 (OData package timeout), ERR-EXT-006 (503 from Web Dispatcher), ERR-EXT-010 (truncated package); CLS-TRN-01, CLS-TRN-03; ALR-002, ALR-016 |
| Priority | P1 |
| Preconditions | Toxiproxy proxies `sap_odata` and `sap_rfc` enabled; ODP GL delta pending with 10 packages (500,000 rows, loaded in S4Q by data generator over prior days). |
| Test data | Pending GL delta, 10 x 50,000-row packages. |
| Automation | pytest + Toxiproxy HTTP API (`toxiproxy-cli toxic add sap_odata -t timeout -a timeout=0`); assertions on `integration_control.batch_registry` and Kafka counts. |

**Steps**
1. Start the GL delta extraction.
2. After package 4 is committed to Kafka, add `timeout` toxic to `sap_odata` and `reset_peer` to `sap_rfc` (master-data lookups).
3. Keep the fault for 5 minutes; then remove toxics.
3a. Variant: `limit_data` toxic truncates package 7 mid-stream (ERR-EXT-010); separate run with WireMock in front of the Web Dispatcher returning 503 (ERR-EXT-006).
4. Observe breaker state (MON-012), retries, and resumption.

**Expected result / pass criteria**
- RFC calls time out at 30 s (ERR-EXT-001, RP-EXP3: max 3 attempts); OData package reads time out at 60 s (ERR-EXT-005, RP-EXP5); waits follow `min(300, random(2, 2*2^n))`; transformations keep using the last master-data snapshot while `cb-sap-rfc` is open.
- `cb-sap-odata` opens after 5 consecutive failures; state visible on MON-012 within 15 s; ALR-016 (P2) fires.
- Truncated package is re-requested (row count vs `$inlinecount`); 503 variant follows RP-LIN60x5 then opens the breaker.
- Packages 1-4 remain in `sap.raw.gl.v1`; delta pointer in `integration_control.delta_tokens` NOT advanced until all 10 packages succeed (ODP repeat request used on resume).
- After removal, breaker half-opens (3 probes) and closes; extraction resumes from package 5 within 2 minutes.
- Final: 500,000 unique line keys in FinSight, duplicates = 0 (idempotency keys), recon `RECONCILED`.

---

## TST-FIN-002 FinSight API returns HTTP 429

| Field | Value |
|---|---|
| Appendix G ID | TST-FLR-002 |
| Objective | Loader honours Retry-After, backs off with jitter, and eventually loads everything with no data loss. |
| Requirements | FR-16, FR-15 |
| Error codes / classes | ERR-LOAD-001 (RP-RA), CLS-TRN-02, FinSight `RATE_LIMITED`; ALR-014, ALR-015 |
| Priority | P1 |
| Preconditions | Loader pointed at WireMock mock; stub returns 429 `RATE_LIMITED` with `Retry-After: 20` for 30% of calls during 10 minutes, and 429 without Retry-After for 5% of calls. |
| Test data | 50,000 GL lines (50 batches). |
| Automation | pytest + WireMock scenario API; backoff oracle `backoff_wait()` unit tests in `test_transformations.py`. |

**Steps**
1. Publish 50 batches to `finsight.ready.gl.v1`.
2. Enable 429 stubs for 10 minutes, then disable.
3. Parse Loader logs for each 429 and the next attempt timestamp.

**Expected result / pass criteria**
- For every 429 with Retry-After: next attempt >= 20 s later. Without Retry-After: wait within [2, 2·2^attempt] s, capped 300 s.
- No record routed to DLQ due to 429; 50/50 batches `COMPLETED`; recon `RECONCILED`.
- Loader token bucket lowers its rate by 20% for 5 minutes after a 429 (D4 ERR-LOAD-001) and then restores the 480 req/min per-tenant normal-load quota (D1 section 11.6).
- Retries never exceed the FinSight retry budget of 60 req/min per tenant (D4 section 4.4), so total traffic stays <= 540 of 600 req/min.
- MON-008 shows rate-limit headroom drop; ALR-014 (headroom < 10%, P2) fires.

---

## TST-FIN-003 Kafka broker failure (1 of 3)

| Field | Value |
|---|---|
| Appendix G ID | TST-FLR-003 |
| Objective | Losing one MSK broker causes automatic leader failover with zero message loss and full ISR recovery. |
| Requirements | NFR-10, NFR-11, FR-05 |
| Error codes / classes | ERR-SYS-001 (variant B), ERR-SYS-009 (Ingestion Gateway 503 to agent), CLS-SYS-01, ALR-017 |
| Priority | P1 |
| Preconditions | MSK cluster `mer-int-qa-msk` (3 brokers, 3 AZs), RF 3, `min.insync.replicas=2`, producers `acks=all`, `enable.idempotence=true`. |
| Test data | Continuous load 50 msg/s across gl, ap, ar topics for 30 minutes, each message with sequence number in header. |
| Automation | pytest + `aws kafka reboot-broker`; sequence gap checker consumer. |

**Steps**
1. Start load. At minute 10 run `aws kafka reboot-broker --cluster-arn <arn> --broker-ids 2`.
2. Monitor under-replicated partitions, producer errors, consumer lag.
3. Variant B (QAS only, with Chaos Mesh blocking 2 brokers' security group traffic): verify producers fail safe.

**Expected result / pass criteria**
- Leader election completes < 30 s; producer retries succeed; no `NotEnoughReplicas` errors with 1 broker down.
- Sequence checker: gaps = 0, duplicates on consumer side handled by idempotent Loader (target duplicates = 0).
- `UnderReplicatedPartitions` returns to 0 within 15 minutes after broker is back.
- Variant B: producers receive `NotEnoughReplicas`; `cb-kafka-producer` opens, ERR-SYS-001 raised, ALR-017 (P1); Ingestion Gateway returns 503 (ERR-SYS-009) and the Extraction Agent spools to its encrypted local spool (50 GB, sized for >= 24 h) without advancing delta tokens; after recovery all spooled messages are published, gaps = 0.

---

## TST-FIN-004 10 malformed records in a batch of 100

| Field | Value |
|---|---|
| Appendix G ID | TST-FLR-004 |
| Objective | Bad records are isolated: 90 load, 10 go to DLQ or business exception queue with the correct error codes; the batch is not blocked. |
| Requirements | FR-12, FR-16, FR-17 |
| Error codes / classes | ERR-MAP-001, ERR-MAP-002, ERR-MAP-003, ERR-MAP-004, ERR-MAP-006, ERR-MAP-009, ERR-MAP-010, ERR-MAP-011, ERR-MAP-014, ERR-LOAD-009 (`INVALID_REQUEST`), ERR-LOAD-010 (`INVALID_DATE_FORMAT`), ERR-LOAD-011 (`INVALID_CURRENCY_CODE`); CLS-DQ-01, CLS-DQ-02, CLS-PRM-02; ALR-003 |
| Priority | P1 |
| Preconditions | Messages injected directly into `sap.raw.gl.v1` (bypassing SAP validation) by pytest producer with schema-valid Avro but bad content. |
| Test data | 100 GL lines, of which 10 malformed: 2 x NULL HKONT (ERR-MAP-001), 2 x BUDAT `20250230` and `15/04/25` (ERR-MAP-002), 2 x currency `XYZ` (ERR-MAP-004), 2 x cost centre `MC01ZZ9999` not in master (ERR-MAP-003), 1 x foreign-currency line with WSL = 0 and HSL <> 0 so the implied-rate rule divides by zero (ERR-MAP-006), 1 x `documentType` value outside the FinSight enum that our transform passes through (FinSight 400 `INVALID_REQUEST`, ERR-LOAD-009). Mini-run (separate, 8 messages): currency `RS` (typo rule corrects to INR); two lines for which the mock returns 400 `INVALID_DATE_FORMAT` and 400 `INVALID_CURRENCY_CODE`; amount 1E21 (ERR-MAP-011); unknown GL account `0000999999` (ERR-MAP-009); an unbalanced 2-line document (ERR-MAP-010); one message with a corrupt Avro magic byte (ERR-MAP-014). |
| Automation | pytest; DLQ inspection via `integration_control.dlq_index` and `kcat -C -t dlq.gl.v1`. Unit oracles: `test_invalid_sap_date_raises_err_map_002`, `test_unknown_currency_is_err_map_004`, `test_implied_rate_division_by_zero_is_err_map_006`, `test_amount_precision_guard`. |

**Steps**
1. Produce the 100 messages with one `X-Batch-ID`.
2. Wait for Loader completion; query DLQ index and business exception queue (BEQ).
3. Run the 3-line mini-run and inspect results.

**Expected result / pass criteria**
- 90 records in FinSight; 10 not loaded; batch is not blocked or retried as a whole.
- DLQ `dlq.gl.v1`: 8 records - ERR-MAP-001 x2, ERR-MAP-002 x2, ERR-MAP-004 x2, ERR-MAP-006 x1, ERR-LOAD-009 x1 (CLS-PRM-02). BEQ: 2 records ERR-MAP-003 (CLS-DQ-02, RP-PARK) routed to the Controlling owner queue. Each entry carries correlation ID, batch ID, error code, error class and S3 pointer to the original payload.
- No retries for DQ errors (retry count = 0). ERR-MAP-006 raises an engineering alert.
- Mini-run: `RS` line loads as INR with `correctedFields=["currency"]`; ERR-LOAD-010 and ERR-LOAD-011 lines are corrected and retried exactly once (RP-FIX1), then DLQ; ERR-MAP-011 -> DLQ; ERR-MAP-009 -> GL owner BEQ (parked); ERR-MAP-010 -> whole document (both lines) to GL owner BEQ; ERR-MAP-014 -> raw bytes to S3, DLQ envelope, offset committed, partition not blocked.
- Recon status `RECONCILED` with 10 explained exceptions (Appendix D "Records Failed Validation" = 10).

---

## TST-FIN-005 5-minute network partition to FinSight

| Field | Value |
|---|---|
| Appendix G ID | TST-FLR-005 |
| Objective | During a 5-minute outage between Loader and FinSight, data buffers in Kafka and the system reaches eventual consistency afterwards. |
| Requirements | NFR-11, NFR-01, FR-16 |
| Error codes / classes | ERR-LOAD-017 (connect/read timeout), CLS-TRN-01, ERR-RECON-001 (transient, must clear), ERR-RECON-006 (timeliness); ALR-016, ALR-009 |
| Priority | P1 |
| Preconditions | Chaos Mesh installed in `mer-int-qa` EKS; Loader egress to `api.finsight.zetheta.com` via NAT. |
| Test data | Normal 30-minute Tier 1 cycle volume for MC01 (~1,500 GL + 300 AP + 250 AR records) plus continuous trickle. |
| Automation | Chaos Mesh `NetworkChaos` (action `partition`, direction `to`, external target FinSight host, duration `5m`); pytest assertions. |

**Steps**
1. Apply `kubectl apply -f chaos/finsight-partition-5m.yaml` during an active load cycle.
2. Observe Loader: connection timeouts (5 s connect), breaker opens, consumer pauses partition fetching (no offset commit).
3. After 5 minutes partition auto-heals; observe drain.
4. Run `recon_batch` for affected batches 30 minutes later.

**Expected result / pass criteria**
- No Loader pod crash; consumer offsets not committed for unsent records; consumer lag rises then drains to baseline within 15 minutes after heal.
- `cb-finsight-TNT-MER-MC01-SBX` opens within 1 minute (5 consecutive failures); half-open probes succeed after heal; other tenants unaffected if partition limited to one tenant's route.
- Zero records in DLQ from this fault; target duplicates = 0.
- An interim ERR-RECON-001 (count mismatch) during the outage is allowed but must clear automatically at the next recon run; final status `RECONCILED`.
- Tier 1 freshness for the affected cycle <= 45 + 20 minutes; late records are reported in the timeliness dimension (ERR-RECON-006) and MON-009 / ALR-009 behaves as designed (P3 if breached).
