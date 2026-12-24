| Field | Value |
|---|---|
| Document ID | D7-TST-ADD |
| Title | Additional Test Scenarios (beyond the 25 mandatory) |
| Version | v1.0 |
| Date | Project Day 11 |
| Author | `Vinet Kakadea` |
| Status | Draft for review |

Parent document: [D7 Integration Testing Plan](../docs/D7_Integration_Testing_Plan_v1.md). Requirement IDs from D0 (`docs/D0_Requirements_v1.md`); error codes, retry policies, breaker instances and alert IDs from D4 (`docs/D4_Error_Handling_Retry_Framework_v1.md`); mapping/DQ IDs from D3 (`mappings/MAP_All_Domains_v1.md`).

These 13 scenarios cover the case-study simulation scenarios (Case Studies 1, 3, 4), the B8.3 constraints, deployment safety, and error codes not exercised by the mandatory 25. They continue the numbering of their category. Common preconditions CP-1..CP-5 from [TST_Functional.md](TST_Functional.md) apply.

| ID | Title | Source of requirement |
|---|---|---|
| TST-FUN-011 | 15% invalid vendor GSTIN quarantine | Case Study 3 |
| TST-FUN-012 | DLQ inspect, fix and replay | D4 section 8, ERR-LOAD-003 |
| TST-FUN-013 | Historical initial load FY2024-25 + current FY | D0 section 6.3, D8 |
| TST-NFR-006 | 5x festival-season volume spike | Case Study 1, D0 NFR-06 |
| TST-NFR-007 | Batch window, maintenance and bandwidth guard | B8.3 |
| TST-NFR-008 | Deployment rollback rehearsal (< 15 min) and smoke tests (< 5 min) | A7, D8 |
| TST-FIN-006 | Support pack changes CDS view I_JournalEntry | Case Study 4, D4 section 10 |
| TST-FIN-007 | FinSight maintenance, TENANT_LOCKED, 500/503/504 | B8.3, Appendix B, D4 section 13 |
| TST-FIN-008 | RFC pool exhaustion, empty and locked ODP delta | Appendix J ERR-EXT-002/004 |
| TST-FIN-009 | Duplicate delivery and concurrent modification | Appendix B 409 codes |
| TST-FIN-010 | Infrastructure faults: pod crash, disk, DB failover, link down | ERR-SYS-002..009 |
| TST-SEC-004 | Data residency (RBI localisation) | B8.3 |
| TST-REC-003 | End-to-end audit lineage trace | B8.3 audit, Dr. Sanjay Kulkarni |

---

## TST-FUN-011 15% invalid vendor GSTIN quarantine

| Field | Value |
|---|---|
| Objective | When 15% of vendor masters fail GSTIN validation, the affected vendor records are quarantined, AP is notified, and processing of all other records continues. |
| Requirements | FR-12, FR-10, NFR-19 |
| Mappings / rules | MAP-AP-004 (`LFA1.STCD3` -> `vendorGstin`, `gstinStatus`), DQ-007 (regex), DQ-008 (mod-36 check digit), DQ-011 (state code), DQ-010 (PAN match); ERR-MAP-016, CLS-DQ-01, ALR-024 |
| Priority | P1 |
| Preconditions | GSTIN rule = regex `^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$` + state code + check digit (reference: `validate_gstin()` in `tests/automation/transform_reference.py`). Verification against the GST Network API is outside automated tests (no sandbox); format, state code and check digit are the gate. |
| Test data | 1,000 vendors (LFA1) in SYN-MER-01, 150 with invalid GSTIN: wrong check digit 60, wrong length 30, invalid state code 20, 14th character not `Z` 20, blank for a registered vendor group 20. A further 20 valid GSTINs contain lowercase letters or spaces (must normalise to VALID). 4,000 AP open items, 600 of them for invalid vendors. |
| Automation | Unit: `test_valid_gstin`, `test_invalid_gstin`, `test_synthetic_vendor_set_has_15_percent_invalid`. Integration: pytest on DST-002 payloads and the AP BEQ. |

**Steps**
1. Run vendor master enrichment and the AP delta.
2. Inspect AP BEQ (Teams `#fin-ap-exceptions` + 08:00 digest), loaded payables and `gstinStatus` values.
3. Correct 50 vendors in S4Q (XK02 / BP), wait one cycle.

**Expected result / pass criteria**
- 150/150 invalid vendors get `gstinStatus='INVALID_QUARANTINED'`, `vendorGstin=null`, and a BEQ entry for the AP owner listing vendor, company code, raw value and failed rule (DQ-007/008/011).
- All 4,000 open items load; the 600 linked to invalid vendors carry the quarantine flag (MAP-AP-004: open items continue with flag). No batch fails; clean-record throughput within ±5% of a control run.
- 20 lowercase/space cases normalise to VALID (UPPER/REPLACE in MAP-AP-004).
- AP owner receives one consolidated list within 15 minutes of the run.
- After correction, the 50 vendors become VALID in the next cycle, their open items lose the flag, and the BEQ shrinks by exactly 50 entries.
- GSTIN values masked in logs (NFR-19).

---

## TST-FUN-012 DLQ inspect, fix and replay

| Field | Value |
|---|---|
| Objective | Operators find DLQ records in the Integration Ops Console, fix the root cause, dry-run and replay them; the replay is audited and cannot create duplicates. |
| Requirements | FR-17, FR-14 |
| Error codes | ERR-LOAD-003 (422 `BUSINESS_RULE_VIOLATION` -> BEQ), ERR-MAP-002 (-> DLQ) |
| Priority | P1 |
| Preconditions | Ops Console (Azure AD SSO) with test users in `INT-OPS-OPERATOR` and `INT-OPS-APPROVER`; D4 section 8.6 replay procedure. |
| Test data | 20 records: 10 ERR-MAP-002 caused by a deliberately wrong date-format rule in `transformVersion` `gl-1.4.0`; 10 ERR-LOAD-003 from a mock rule "posting date in closed FinSight period". |
| Automation | pytest against the Ops Console API (list, dry-run, replay endpoints). |

**Steps**
1. Filter DLQ by domain `gl` and error code; open one record (payload from S3, PII masked, lineage, trace link).
2. Deploy corrected mapping `gl-1.4.1`; dry-run the 10 ERR-MAP-002 records; replay them.
3. Replay the 10 ERR-LOAD-003 records without fixing.
4. Replay the 10 fixed records a second time.

**Expected result / pass criteria**
- Dry run reports 10/10 pass with `gl-1.4.1`; replay loads 10/10 with the original `Idempotency-Key`, original `X-Correlation-ID`, and new batch ID suffix `-R1`.
- Unfixed ERR-LOAD-003 records return to the GL BEQ (no retry loop); attempt count incremented.
- Second replay creates 0 new target records (key found as LOADED in `integration_control.idempotency_keys`); status `RESOLVED_SKIPPED`.
- Each replay writes an audit event (who, when, why, linked change ticket) to `integration.audit.v1`; DLQ depth on MON-005 falls by 10; recon re-runs for the affected date.
- Payloads cannot be edited in the console (UI and API reject edits).

---

## TST-FUN-013 Historical initial load (FY2024-25 + current FY)

| Field | Value |
|---|---|
| Objective | The historical load (D0 section 6.3) runs only in allowed windows, stays within SAP, network and FinSight limits, is resumable per package, and reconciles by period. |
| Requirements | FR-04, NFR-05, NFR-26 |
| Priority | P1 |
| Preconditions | QAS with a scaled FY2024-25 data set (10% of PRD: ~2.5M GL lines); Airflow DAG `hist_load` with window calendar (weekend nights Fri 19:00 - Sat 01:00 and Sat 04:45 - Sat 09:00, outside SAP maintenance); off-hours cap 300 Mbps. |
| Test data | GL, AP, AR, Tier 2 domains for MC01-03, GJAHR 2024 periods 001-016 and GJAHR 2025 periods 001-current; all open AP/AR items regardless of age. |
| Automation | Airflow run + pytest per-period recon (`recon_period_totals`). |

**Steps**
1. Start `airflow dags trigger hist_load --conf '{"fromFY":2024,"toFY":2025,"domains":["gl","ap","ar"]}'`.
2. Confirm pauses at the window ends and the 01:00 batch-window start; kill the agent once mid-package.
3. Compare totals per company code x period x GL account with SAP (FAGLB03 / ACDOCA totals).

**Expected result / pass criteria**
- SAP requests by `INT_FINSIGHT` outside the window calendar = 0 (STAD/ODQMON).
- After the agent kill, the load resumes from the last confirmed package (no restart from zero, no duplicates).
- Bandwidth <= 300 Mbps; RFC <= 40; FinSight <= 480 req/min per tenant normal load + <= 60 req/min retries (D1 section 11.6, D4 section 4.4), historical traffic tagged so live Tier 1 traffic keeps priority.
- Totals per company code x period x GL account match with INR 0.00 variance, special periods included.
- Measured throughput extrapolated to the PRD volume and recorded in the D8 historical load plan.

---

## TST-NFR-006 5x festival-season volume spike

| Field | Value |
|---|---|
| Objective | Absorb a sudden 5x spike (350,000 transactions/day, ≈875,000 records/day) for 8 hours without data loss, keep recon accurate and CFO dashboards within SLA; show the path to 10x. |
| Requirements | NFR-06, NFR-07, NFR-01, NFR-02, FR-27 |
| Priority | P1 |
| Preconditions | PERF environment; KEDA scaling on consumer lag; alert thresholds per D6 (MON-011 lag > 50K = P2). |
| Test data | Baseline pace for 1 h -> 5x for 8 h (Diwali sales: SO, AR, GL heavy) -> 10x for 30 min -> baseline. Busiest 30-minute GL delta at 5x ≈ 30,000 lines. |
| Automation | SAP replay stub + k6 `SCENARIO=spike` for the target leg. |

**Expected result / pass criteria**
- Zero data loss (source = target + DLQ); every batch `RECONCILED`.
- Tier 1 freshness P95 <= 45 min and Tier 2 <= 60 min throughout the 5x phase; during 10x Tier 1 <= 60 min, back to <= 45 min within 1 hour.
- Consumer lag peak < 50,000 messages at 5x (no ALR for lag); HPA/KEDA scales `transform-gl` within its max replicas.
- FinSight calls <= 480 req/min per tenant (+ <= 60 req/min retries); SAP sessions <= 40; MSK broker CPU < 60%.
- ALR-020 (consumer lag > 50,000 for 10 min) does not fire at 5x; it fires during the 10x step only if lag exceeds the threshold, and clears afterwards.
- Only the expected capacity alerts fire; no P1.

---

## TST-NFR-007 Batch window, maintenance and bandwidth guard

| Field | Value |
|---|---|
| Objective | The scheduler never extracts during 01:00-04:30 IST or SAP maintenance (2nd/4th Saturday 22:00-06:00); ODP requests are >= 30 min apart per provider; bandwidth stays <= 100 Mbps in business hours. |
| Requirements | FR-21, FR-22, NFR-05, NFR-26 |
| Priority | P1 |
| Preconditions | QAS scheduler calendar (`integration_control`) loaded with a simulated 2nd Saturday. |
| Test data | Continuous postings in S4Q 00:30-05:00 and Saturday 21:30 - Sunday 06:30. |
| Automation | pytest over Airflow task instances, SAP STAD/ODQMON request log for `INT_FINSIGHT`, agent shaper metrics, MPLS NetFlow. |

**Expected result / pass criteria**
- SAP requests by `INT_FINSIGHT` between 01:00 and 04:30 = 0; between Saturday 22:00 and Sunday 06:00 = 0. A manual trigger during a blackout is refused and logged.
- Catch-up starts at 04:45 (and 06:00 after maintenance) and clears the backlog within 45 minutes; `integration_extraction_paused{reason="sap_maintenance"}` = 1 during the window and ODP alerts are muted.
- Minimum gap between delta requests per provider >= 30:00 min; provider offsets as D0 section 6.2 (GL :00, AP :03, AR :06, Bank :09, ...).
- Agent egress 09:00-19:00 Mon-Sat: P99 of 1-minute averages <= 100 Mbps (22% of 450 Mbps); off-hours <= 300 Mbps.
- ALR-007 (batch window violation) and ALR-008 (bandwidth) stay silent; each fires within 5 minutes when a violation is injected on purpose (forced request at 01:30, shaper disabled for 10 minutes).

---

## TST-NFR-008 Deployment rollback rehearsal and smoke tests

| Field | Value |
|---|---|
| Objective | Blue-green switch, 5% canary per domain and full rollback run exactly as in D8; rollback completes in < 15 minutes; smoke tests finish in < 5 minutes. |
| Requirements | NFR-25, FR-25 |
| Priority | P1 |
| Preconditions | QAS Argo CD applications `mer-int-transform-gl`, `mer-int-loader-gl`; Argo Rollouts blue-green; previous release tag available. |
| Test data | Live QAS trickle load; release N+1 with a deliberate defect (500 on 10% of records). |
| Automation | D8 runbook commands executed by `rehearse_rollback.sh`; timestamps from Argo CD events. |

**Expected result / pass criteria**
- Smoke suite (`pytest -m smoke`, 12 checks) completes in <= 5 minutes after deploy.
- Canary at 5% for GL detects error rate > 2% within 10 minutes; automatic abort.
- Manual rollback (`argocd app rollback` + `domain.gl.enabled` flag) < 15 minutes from decision to healthy; Kafka offsets resume; duplicates 0.
- Database migration is expand-only, so the old version runs on the new schema without revert.

---

## TST-FIN-006 Support pack changes CDS view I_JournalEntry

| Field | Value |
|---|---|
| Objective | Detect a structure change in `I_JournalEntry` / `I_JournalEntryItem`, alert operations, and keep the rest of the pipeline running (graceful degradation) while the mapping is updated. |
| Requirements | FR-20, FR-25, FR-16 |
| Error codes / classes | ERR-EXT-009 (`$metadata` fingerprint), ERR-EXT-003 (ODP subscription invalidated), ERR-MAP-007 (schema registry), CLS-PRM-02; ALR-021 |
| Priority | P1 |
| Preconditions | Basis imports a test transport into S4Q that changes the custom GL extraction view: case A adds a nullable field; case B changes the length of a mapped field; case C removes a mapped field, invalidating the ODP subscription. |
| Test data | Normal GL, AP, AR trickle. |
| Automation | pytest checking fingerprint job results, Glue Schema Registry versions, flag state, alert receipt. |

**Expected result / pass criteria**
- The fingerprint mismatch is detected at the next 30-minute cycle, before data is transformed.
- Case A (additive): GL keeps loading; unmapped field kept in raw payload; ERR-EXT-009 at P3 with a mapping ticket.
- Case B and C (breaking): ALR-021 (P1) to FDE on-call, Integration Lead, Priya Deshmukh and Marcus Wei; `domain.gl.enabled=false` for the transformation stage; AP, AR and the other 9 domains keep loading (verified by freshness on MON-009). Case B: GL data keeps arriving in `sap.raw.gl.v1` (buffered, 7 days). Case C: ERR-EXT-003, extraction stops, delta token not advanced.
- CFO office receives the notice "GL figures frozen as of {timestamp}; AP/AR/bank unaffected".
- After the mapping fix (`transformVersion` bump, BACKWARD-compatible schema) and flag re-enable (and, for case C, delta re-init + gap fill), all GL records since the last good token are loaded in order; recon by posting date shows 0 variance.

---

## TST-FIN-007 FinSight maintenance, TENANT_LOCKED and 5xx

| Field | Value |
|---|---|
| Objective | The Loader pauses for planned FinSight maintenance (1st Sunday 02:00-06:00) and tenant lock, and applies the Appendix B policy for 500/503/504 and missing webhooks. |
| Requirements | FR-21, FR-23, FR-16, NFR-11 |
| Error codes / classes | ERR-LOAD-020 (maintenance), ERR-LOAD-002 (503), ERR-LOAD-016 (504), ERR-LOAD-015 (500), ERR-LOAD-008 (`TENANT_LOCKED`), ERR-LOAD-019 (no webhook); CLS-TRN-03, CLS-PRM-03, CLS-SYS-01, CLS-TRN-01; ALR-016, ALR-022 |
| Priority | P1 |
| Preconditions | WireMock stubs; calendar entry for a simulated 1st Sunday; Alertmanager `finsight-maintenance` time interval. |
| Test data | 30-minute Tier 1 cycle volume for MC01-03 plus the 04:45 catch-up. |

**Expected result / pass criteria**
- Planned maintenance: loader groups paused from 01:55; 0 requests 02:00-06:00; breakers not tripped; FinSight-side alerts muted. At 06:00 health probe, then 50% of share for 15 minutes, then 100%, Tier 1 first; backlog drained by 06:30.
- Unplanned 503: RP-LIN60x5 (60, 120, 180, 240, 300 s), then `cb-finsight-{tenant}` opens and ALR-016 (P2); no DLQ.
- 504: batch status checked with `GET /batches/{batchId}` first; one retry after 30 s; then DLQ with `timeoutFlag=true`; no duplicates if the first call had succeeded.
- 500: RP-EXP3 (base 2 s, 3 attempts), then DLQ.
- `TENANT_LOCKED` on MC02 only: MC02 paused (no retries), MC01/MC03 continue; ALR-022 to project manager.
- Webhook suppressed for one batch: status polled after 15 minutes (ERR-LOAD-019) and batch closed correctly.

---

## TST-FIN-008 RFC pool exhaustion, empty and locked ODP delta

| Field | Value |
|---|---|
| Objective | The integration never takes the last SAP RFC connections, and empty or locked delta requests are handled without data loss. |
| Requirements | NFR-05, FR-05, FR-16 |
| Error codes | ERR-EXT-002 (RP-FIX60), ERR-EXT-004 (RP-ONCE), ERR-EXT-008, ERR-EXT-011; CLS-TRN-02, CLS-TRN-04, CLS-PRM-03; ALR-005, ALR-006 |
| Priority | P1 |
| Preconditions | Agent global SAP session limit 40 (28 OData + 12 RFC, JCo RFC pool 12) with per-domain/group quotas (D1 section 13.4, D4 section 6); Basis-approved load tool opens competing RFC sessions from a separate test user. |
| Test data | High-rate vendor/customer enrichment reads; one ODP provider with known postings but an artificially emptied delta (QAS only); one provider with a request kept running. |

**Expected result / pass criteria**
- Agent never exceeds 40 sessions (OData + RFC) or 12 RFC sessions; a domain at its quota waits (ERR-EXT-002, 60 s fixed, max 3) and cannot borrow from another; ALR-005 fires at pool > 35.
- SAP dialog users unaffected: SM04 test logons succeed throughout; free dialog work processes never 0.
- Empty delta while the control `$count` shows changes: ERR-EXT-004, one retry after 5 minutes, then ALR-006 with ODQMON/RSA1 instruction; delta token not advanced.
- Request still running: no parallel delta started (ERR-EXT-008), backoff and retry.
- Delta token deleted in ODQ: ERR-EXT-011, domain halted; controlled re-init + gap fill approved by Integration Lead; recon shows no gap.

---

## TST-FIN-009 Duplicate delivery and concurrent modification

| Field | Value |
|---|---|
| Objective | Re-delivered messages (consumer rebalance, replay, backfill) never create duplicates; same key with a different payload is caught. |
| Requirements | FR-14, FR-16, FR-26 |
| Error codes / classes | ERR-LOAD-004 (`DUPLICATE_ENTRY`), ERR-LOAD-013 (`CONCURRENT_MODIFICATION`, RP-FIX5); CLS-DQ-02, CLS-TRN-04; ALR-003 |
| Priority | P1 |
| Test data | 1,000 GL lines; Loader pod killed mid-batch (rebalance); full replay of the batch; on-demand backfill of the same date range (FR-26); 1 line with same key and changeSeq but different amount; 1 older changeSeq arriving after a newer one. |
| Automation | pytest + Chaos Mesh `PodChaos`; unit test `test_idempotency_key_deterministic_and_distinct`. |

**Expected result / pass criteria**
- Target count = 1,000 after rebalance, replay and backfill (duplicates 0); recon shows "Records Skipped (Idempotent Duplicates)".
- 409 `DUPLICATE_ENTRY` with identical payload hash -> skipped and marked loaded; with different payload -> DLQ reason `DUPLICATE_DIFFERENT_PAYLOAD` and alert.
- 409 `CONCURRENT_MODIFICATION` -> retry after 5 s with re-read, succeeds within 3 attempts.
- Older changeSeq skipped by the stale-update guard and logged.

---

## TST-FIN-010 Infrastructure faults

| Field | Value |
|---|---|
| Objective | Pod crashes, low disk, control-store failover, S3/Schema Registry outages and loss of the Pune-AWS link do not lose data and raise the right alerts. |
| Requirements | NFR-09, NFR-10, NFR-11 |
| Error codes / classes | ERR-SYS-002, ERR-SYS-003, ERR-SYS-004, ERR-SYS-005, ERR-SYS-007, ERR-SYS-008; CLS-SYS-01; ALR-018, ALR-028, ALR-029, ALR-030 |
| Priority | P2 |
| Test data | Normal QAS load. |
| Automation | Chaos Mesh `PodChaos` (kill one Transformation pod per minute for 10 min); `fallocate` on a node and the agent VM to 92% disk; `aws rds reboot-db-instance --db-instance-identifier mer-int-qa-control --force-failover`; Chaos Mesh `NetworkChaos` blocking the S3 and Glue endpoints for 5 min; agent egress route withdrawn for 30 min (QAS link simulation). |

**Expected result / pass criteria**
- Pod kills: no lost or duplicated records; lag recovers within 5 minutes; a message that crashes a consumer 3 times goes to DLQ (ERR-MAP-014) with ERR-SYS-004 / ALR-029.
- Disk < 10% free: ERR-SYS-002 / ALR-018 within 2 minutes; log archival frees space; agent applies back-pressure instead of dropping data.
- RDS Multi-AZ failover completes in <= 120 s; loaders pause during it (ERR-SYS-003, ALR-028) and resume without duplicates.
- S3 outage: ERR-SYS-005 retries, affected domain halts after exhaustion, no data loss; Schema Registry outage: serde cache used (ERR-SYS-008), processing continues.
- Link down 30 min: ERR-SYS-007 / ALR-030 (P1); agent spools locally, delta tokens frozen; after restore spool drains and Tier 1 freshness recovers within 1 hour.

---

## TST-SEC-004 Data residency check

| Field | Value |
|---|---|
| Objective | Show that all storage and processing stays in India (Pune DC, ap-south-1, DR ap-south-2). |
| Requirements | NFR-17 |
| Priority | P1 |
| Preconditions | Read-only auditor role; AWS Config enabled in `mer-int-dev`, `mer-int-qa`, `mer-int-prod`. |
| Automation | pytest + AWS CLI: `aws resourcegroupstaggingapi get-resources` per enabled region; `aws s3api get-bucket-location`; `aws s3api get-bucket-replication`; `aws organizations describe-policy` for the region SCP; VPC Flow Logs query in OpenSearch. |

**Expected result / pass criteria**
- Resources tagged `project=mer-int` exist only in ap-south-1 and ap-south-2; count in any other region = 0.
- S3 buckets in ap-south-1; replication only to ap-south-2; MSK, RDS, EKS, OpenSearch, Managed Prometheus, MWAA in ap-south-1.
- Organisation SCP denies actions outside `ap-south-1`/`ap-south-2` for these accounts.
- VPC Flow Logs over 24 h: egress only to FinSight (ap-south-1), AWS endpoints in India and the Pune DC CIDR. PagerDuty, Teams and email notifications carry alert text only, no financial payload (20 samples checked).

---

## TST-REC-003 End-to-end audit lineage trace

| Field | Value |
|---|---|
| Objective | For any FinSight record the auditor can trace back to the SAP document line, and forward from a SAP document to FinSight, with immutable evidence. |
| Requirements | FR-18, FR-17, NFR-18 |
| Priority | P1 |
| Preconditions | Audit store populated by wire tap; Object Lock COMPLIANCE on `mer-int-audit-aps1`; auditor user in `AUDIT-READONLY`. |
| Test data | 25 lines sampled by Internal Audit (Dr. Sanjay Kulkarni's team) from the TST-FUN-010 day, including 2 reversals and 2 DLQ-replayed records. |

**Expected result / pass criteria**
- 25/25 traced both directions using the 8 lineage fields (sapDocumentNumber, companyCode, fiscalYear, lineItem, extractionBatchId, kafkaOffset, transformVersion, finsightRecordId); <= 2 minutes per record in the Ops Console.
- Replayed records show original and replay events, operator, approver (if any) and reason.
- Deleting or overwriting an audit object fails with `AccessDenied` (Object Lock, 8-year retention).
