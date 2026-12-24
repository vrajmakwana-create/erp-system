# D4 - Error Handling & Retry Framework

| Field | Value |
|---|---|
| Document ID | D4 |
| Title | Error Handling & Retry Framework - SAP S/4HANA to Zetheta FinSight Integration |
| Project | 493560B - Custom API Integration between Client's ERP (SAP S/4HANA) and Financial Analytics Platform (Zetheta FinSight) |
| Client | Meridian Manufacturing Ltd. (company codes MC01, MC02, MC03) |
| Version | v1.0 |
| Date | Project Day 8 |
| Author | `Vinet Kakadea`, Forward Deployed Engineer (FDE), Zetheta |
| Status | Complete - submitted for review |
| Related | D2 Architecture, D3 Data Mapping (`MAP-*`), D5 Reconciliation & DQ (`DQ-*`), D6 Monitoring & Alerting (`docs/D6_Monitoring_Alerting_Specification_v1.md`, `ALR-*`), D7 Test Plan (`TST-FIN-*`), D8 Deployment Runbook (`RB-*` operational runbooks) |

---

## 1. Purpose and scope

This document defines how every failure in the pipeline is classified, retried, isolated, parked, notified and replayed. It covers all components named in the design baseline: SAP Extraction Agent, SAP Web Dispatcher + SAP Gateway (as a dependency), Ingestion Gateway, Kafka (Amazon MSK + Glue Schema Registry), Transformation Engine, FinSight Loader, Scheduler/Orchestrator (MWAA), Reconciliation Service, Control & State Store (`integration_control`), Raw & Audit Store (S3) and Monitoring Stack.

Design principles:

1. **Classify once, act consistently.** Every error is mapped at the point of detection to one error code (`ERR-*`), which maps to exactly one class (`CLS-*`), which determines the retry policy, routing and notification.
2. **Never lose, never double-post.** No message is acknowledged (Kafka offset committed, ODP delta token advanced) until it has been loaded, skipped as an identical duplicate, or written to the DLQ. All FinSight writes carry an `Idempotency-Key`, so retries and replays are safe.
3. **Retry only what can succeed.** Transient and system errors are retried with bounded backoff. Permanent and data-quality errors are not retried blindly. They are fixed at the source (SAP master data, mapping config) and then replayed.
4. **Contain the blast radius.** Bulkheads per domain and per tenant, plus circuit breakers per downstream, mean that a GL failure does not stop AP and a MC02 tenant lock does not stop MC01.
5. **Financial data is corrected in SAP, not in the pipeline.** Operators can replay, re-map or discard (with four-eyes approval). They cannot edit amounts. This keeps SAP the single source of truth for audit (Companies Act sec 128).

---

## 2. Error taxonomy

### 2.1 Categories

| Category | Definition | Retry? | Default destination after exhaustion |
|---|---|---|---|
| TRANSIENT | Temporary condition; the same request is expected to succeed later without any change | Yes, bounded (Section 4) | DLQ `dlq.{domain}.v1` |
| PERMANENT | Request can never succeed as sent; needs a change to config, credentials, contract or code | No (except one token refresh for 401 TOKEN_EXPIRED) | DLQ, or halt the domain/tenant |
| DATA_QUALITY | Record content is invalid or references data that does not (yet) exist | No blind retry; one auto-correction attempt or park-and-re-evaluate | Business exception queue (BEQ) or DLQ |
| SYSTEM | Failure of our own infrastructure (Kafka, DB, pods, disk, network links, secrets) | Yes, handled by platform (Kubernetes restart, MSK/RDS failover) plus backoff | Circuit breaker + P1/P2 alert |

### 2.2 The 10 error classes

| Class | Name | Category | Sub-categories | Detection signals | Examples |
|---|---|---|---|---|---|
| CLS-TRN-01 | Network / timeout | TRANSIENT | Connect timeout, read timeout, TCP reset, TLS handshake failure, truncated payload, DNS failure | Socket/HTTP client exception; elapsed > timeout (Section 7); row count != `$inlinecount`; gzip CRC error | SAP OData package read > 60 s; FinSight read > 30 s; RFC timeout 30 s (ERR-EXT-001) |
| CLS-TRN-02 | Rate limited / quota | TRANSIENT | FinSight HTTP 429; RFC pool or domain quota exhausted; retry budget exhausted | HTTP 429 + `Retry-After`; `X-RateLimit-Remaining`=0; JCo pool wait timeout | `RATE_LIMITED` (ERR-LOAD-001); 40/40 SAP sessions or 12/12 RFC sessions in use (ERR-EXT-002) |
| CLS-TRN-03 | Service unavailable / maintenance | TRANSIENT | HTTP 503, HTTP 504, planned maintenance, upstream overload | HTTP 503/504; scheduler maintenance calendar flag; FinSight status page | `SERVICE_UNAVAILABLE` (ERR-LOAD-002); `GATEWAY_TIMEOUT` (ERR-LOAD-016); SAP Gateway 503 (ERR-EXT-006) |
| CLS-TRN-04 | Concurrency / lock | TRANSIENT | Optimistic-lock conflict, SAP enqueue lock, ODQ request in progress, uncommitted LUW | HTTP 409 `CONCURRENT_MODIFICATION`; ODQ "request locked" message; empty delta vs control count | ERR-LOAD-013; ERR-EXT-008; ERR-EXT-004 |
| CLS-PRM-01 | Authentication / authorisation | PERMANENT | Expired/invalid token, missing scope, invalid client secret, SAP cert expired, SAP user locked | HTTP 401/403 with `TOKEN_EXPIRED`, `INVALID_TOKEN`, `INSUFFICIENT_SCOPE`; OAuth `invalid_client`; SAP HTTP 401/403 or RFC logon error | ERR-LOAD-005/006/007/021; ERR-EXT-007 |
| CLS-PRM-02 | Schema / contract violation | PERMANENT | JSON schema failure at FinSight, Avro incompatibility, CDS structure change, ODP subscription invalidated, poison message, mapping rule defect | HTTP 400 `INVALID_REQUEST`; Glue Schema Registry compatibility check fails; `$metadata` fingerprint diff; Avro deserialisation exception | ERR-LOAD-009; ERR-EXT-003; ERR-EXT-009; ERR-MAP-007; ERR-MAP-014 |
| CLS-PRM-03 | Tenant / configuration | PERMANENT | Tenant locked, company code without tenant mapping, missing feature flag/config, delta token lost | HTTP 403 `TENANT_LOCKED`; lookup miss in tenant map; ODQ unknown pointer | ERR-LOAD-008; ERR-MAP-008; ERR-EXT-011; ERR-RECON-009 |
| CLS-DQ-01 | Validation failure | DATA_QUALITY | NULL in mandatory field, invalid format (date, currency), range/precision, unbalanced document, GST inconsistency, FinSight business rule | DQ rule failure in Transformation Engine (`DQ-*` from D5); HTTP 400 `INVALID_DATE_FORMAT`/`INVALID_CURRENCY_CODE`; HTTP 422 `BUSINESS_RULE_VIOLATION` | ERR-MAP-001/002/004/010/015/016/018/020/022/023; ERR-LOAD-003/010/011; ERR-RECON-007/008 |
| CLS-DQ-02 | Referential integrity | DATA_QUALITY | Unknown GL account, cost centre, profit centre, vendor/customer; master data not yet synced; orphan in target; duplicate key with different payload | Lookup miss against master-data cache; HTTP 404 `RESOURCE_NOT_FOUND`; HTTP 422 `REFERENTIAL_INTEGRITY`; HTTP 409 `DUPLICATE_ENTRY` with different payload hash | ERR-MAP-003/009/013/017/019/021; ERR-LOAD-012/014; ERR-RECON-003 |
| CLS-SYS-01 | Infrastructure | SYSTEM | Kafka broker, PostgreSQL, pod crash/OOM, disk, S3, Secrets Manager/Vault, Direct Connect/MPLS link, FinSight 500 | MSK/RDS CloudWatch + exporter metrics; Kubernetes events; node_exporter; HTTP 500 `INTERNAL_ERROR` | ERR-SYS-001..009; ERR-LOAD-015 |

**Category vs class note.** Appendix J fixes the *category* of its listed codes, and we keep those values verbatim. For example, ERR-LOAD-003 (422) and ERR-LOAD-004 (409 duplicate) are PERMANENT in Appendix J. Their *class* (CLS-DQ-01 / CLS-DQ-02) decides the handling, here business exception routing rather than an engineering DLQ. Both mean "do not retry as is".

---

## 3. Error code registry (Appendix J format, extended)

Retry policy IDs are defined in Section 4.3. Alert IDs refer to D6 Section 6. Severity is the severity of the notification raised when the code occurs (or when the threshold of the linked alert is crossed).

### 3.1 Extraction (SAP side) - ERR-EXT

| Code | Category | Class | Source | Description | Default action | Retry policy | Alert ID | Severity |
|---|---|---|---|---|---|---|---|---|
| ERR-EXT-001 | TRANSIENT | CLS-TRN-01 | SAP RFC | RFC connection timeout after 30 seconds | Retry with exponential backoff, max 3 attempts; on exhaustion keep previous master-data snapshot and DLQ the read request | RP-EXP3 | ALR-002 | P3 |
| ERR-EXT-002 | TRANSIENT | CLS-TRN-02 | SAP RFC | RFC connection pool exhausted. SAP allows 50 connections; our global session limit of 40 (28 OData + 12 RFC, D1 section 13.4) or the domain/group quota (Section 6) is reached | Wait 60 s and retry; trigger pool utilisation alert; the budget is never grown beyond 40 | RP-FIX60 | ALR-005 | P1 |
| ERR-EXT-003 | PERMANENT | CLS-PRM-02 | SAP ODP | ODP subscription invalidated (provider structure changed) | Alert integration team; halt extraction for this domain only; other domains continue (Section 10) | RP-NONE | ALR-021 | P1 |
| ERR-EXT-004 | TRANSIENT | CLS-TRN-04 | SAP ODP | ODP delta request returned empty despite known changes (control `$count` on the non-delta service for the same change window > 0) | Retry once after 5 min; if still empty, check ODP monitor (RSA1 / ODQMON) with SAP Basis | RP-ONCE | ALR-006 | P2 |
| ERR-EXT-005 | TRANSIENT | CLS-TRN-01 | SAP OData | OData package read timeout (60 s) or TCP reset / TLS failure via Web Dispatcher | Retry same `$skiptoken` package; delta token not advanced until all packages succeed | RP-EXP5 | ALR-002 | P3 |
| ERR-EXT-006 | TRANSIENT | CLS-TRN-03 | SAP OData | HTTP 503/504 from Web Dispatcher/Gateway outside planned maintenance | Linear 60 s x 5, then open `cb-sap-odata`; planned windows are paused by the scheduler and never retried | RP-LIN60x5 | ALR-016 | P2 |
| ERR-EXT-007 | PERMANENT | CLS-PRM-01 | SAP OData / RFC | HTTP 401/403 or RFC logon failure (technical user `INT_FINSIGHT` certificate expired, user locked, missing authorisation) | Stop extraction for affected services; no retry; alert SAP Basis | RP-NONE | ALR-025 | P2 |
| ERR-EXT-008 | TRANSIENT | CLS-TRN-04 | SAP ODP | ODQ request locked: previous delta request for the same subscriber still running, or no free work process | Never start a parallel delta for the same provider; backoff and retry | RP-EXP5 | ALR-006 | P3 |
| ERR-EXT-009 | PERMANENT | CLS-PRM-02 | SAP OData | `$metadata` fingerprint differs from registered contract (field added, removed, renamed, type/length changed) | Additive nullable field: continue, raise mapping ticket (P3). Breaking change: halt domain transformation (Section 10) (P1) | RP-NONE | ALR-021 (breaking) / ALR-034 (additive) | P1 / P3 |
| ERR-EXT-010 | TRANSIENT | CLS-TRN-01 | SAP OData | Package integrity failure: row count differs from `$inlinecount`, truncated JSON or gzip CRC error | Re-request the package; after 3 failures DLQ the batch reference | RP-EXP3 | ALR-002 | P3 |
| ERR-EXT-011 | PERMANENT | CLS-PRM-03 | SAP ODP | Delta token unknown/expired in ODQ (subscription reset or ODQ cleanup) | Halt domain; controlled delta re-init (init without data transfer + gap fill by change date) approved by Integration Lead | RP-NONE | ALR-006 | P2 |

### 3.2 Transformation - ERR-MAP

| Code | Category | Class | Source | Description | Default action | Retry policy | Alert ID | Severity |
|---|---|---|---|---|---|---|---|---|
| ERR-MAP-001 | DATA_QUALITY | CLS-DQ-01 | Transformation | Source field is NULL but target requires NOT NULL | Apply default if defined in D3 mapping, else route to DLQ | RP-NONE | ALR-003 | P3 |
| ERR-MAP-002 | DATA_QUALITY | CLS-DQ-01 | Transformation | Date format invalid (not YYYYMMDD or not a valid date, e.g. `00000000`, `20250231`), including inconsistent validity intervals (`validFrom` > `validTo`, overlapping intervals, DQ-033) | Attempt format correction (D3 rule); if it fails, route to DLQ | RP-FIX1 | ALR-003 | P3 |
| ERR-MAP-003 | DATA_QUALITY | CLS-DQ-02 | Transformation | Referenced cost centre not found in master data | Route to business exception queue, notify functional (Controlling) team; park and re-evaluate | RP-PARK | ALR-024 | P3 |
| ERR-MAP-004 | DATA_QUALITY | CLS-DQ-01 | Transformation | Currency code not found in ISO 4217 lookup | Check common typos (`RS`/`Rs` -> `INR`) via correction table; else DLQ | RP-FIX1 | ALR-003 | P3 |
| ERR-MAP-005 | DATA_QUALITY | CLS-DQ-02 | Transformation | Exchange rate (TCURR, type M) not found for currency pair and date | Use the nearest earlier TCURR rate, else the nearest later rate, and set `fx.isStaleRate=true`; record continues. A rate more than 4 days older than the conversion date is also flagged. No rate at all for the pair (including triangulation via INR): DLQ (D3 s.4.5) | RP-NONE | ALR-031 | P4 |
| ERR-MAP-006 | PERMANENT | CLS-PRM-02 | Transformation | Transformation rule execution error (division by zero, overflow) | Log full context, route to DLQ, alert engineering | RP-NONE | ALR-002 | P2 |
| ERR-MAP-007 | PERMANENT | CLS-PRM-02 | Schema Registry | Avro schema not BACKWARD compatible on register, or writer schema ID cannot be resolved | Halt the domain; no publish to `finsight.ready.{domain}.v1` | RP-NONE | ALR-021 | P1 |
| ERR-MAP-008 | PERMANENT | CLS-PRM-03 | Transformation | Company code has no FinSight tenant mapping (e.g. new company code) | Route to DLQ; alert config owner; no load | RP-NONE | ALR-022 | P2 |
| ERR-MAP-009 | DATA_QUALITY | CLS-DQ-02 | Transformation | GL account not found in GL mapping table / FinSight chart of accounts | Business exception queue (GL owner); park | RP-PARK | ALR-024 | P3 |
| ERR-MAP-010 | DATA_QUALITY | CLS-DQ-01 | Transformation | Journal entry not balanced (sum of HSL over all lines of `{BUKRS}-{GJAHR}-{BELNR}` != 0, DQ-022), or a line's sign contradicts its debit/credit indicator (DQ-023) | Quarantine the whole document to business exception queue (GL owner) | RP-NONE | ALR-024 | P3 |
| ERR-MAP-011 | DATA_QUALITY | CLS-DQ-01 | Transformation | Numeric overflow/precision: amount exceeds DECIMAL(23,2) or quantity exceeds target scale | Route to DLQ | RP-NONE | ALR-003 | P3 |
| ERR-MAP-012 | DATA_QUALITY | CLS-DQ-01 | Transformation | Fiscal period invalid (not 001-016) or posting date outside fiscal year (V3) | Route to DLQ | RP-NONE | ALR-003 | P3 |
| ERR-MAP-013 | DATA_QUALITY | CLS-DQ-02 | Transformation | Referenced profit centre not found in master data | Business exception queue (Controlling); park | RP-PARK | ALR-024 | P3 |
| ERR-MAP-014 | PERMANENT | CLS-PRM-02 | Transformation | Poison message: cannot deserialise (bad magic byte, unknown schema ID, corrupt Avro) or crashes the consumer 3 times | Write raw bytes to S3, DLQ envelope, commit offset (Section 11) | RP-NONE | ALR-003 | P2 |
| ERR-MAP-015 | DATA_QUALITY | CLS-DQ-01 | Transformation | GST components inconsistent (IGST together with CGST/SGST on one line, or tax components do not sum to the tax line) | Business exception queue (AP/AR owner); never net or recompute GST | RP-NONE | ALR-024 | P3 |
| ERR-MAP-016 | DATA_QUALITY | CLS-DQ-01 | Transformation | Tax identifier invalid: GSTIN format or check digit, PAN format, GSTIN does not contain the PAN, GSTIN state code differs from the vendor region, or one GSTIN shared by several vendors (DQ-007..011, DQ-041) | Vendor: `gstinStatus='INVALID_QUARANTINED'`, quarantine the vendor record, notify AP owner; open items still load with the flag. Customer: warn only, GSTR-1 risk reported to AR (D3 s.12) | RP-NONE | ALR-024 | P3 |
| ERR-MAP-017 | DATA_QUALITY | CLS-DQ-02 | Transformation | Hierarchy integrity problem in the cost or profit centre hierarchy: cycle, duplicate parent, orphan leaf, or depth > 7 levels (DQ-032) | Cycle: reject the new hierarchy version and keep the previous one. Orphan: `level1=root`, `level2='UNASSIGNED'`, `isOrphan=true`, warn. Depth > 7: full `path` kept, warn. Postings are not blocked | RP-NONE | ALR-024 | P3 |
| ERR-MAP-018 | DATA_QUALITY | CLS-DQ-01 | Transformation | Lookup value not mapped: the source code has no entry in a D3 lookup table (document type, category, segment, unit of measure, status, bank format, ...) | Optional enum: map to `OTHER`/`UNASSIGNED` and raise a mapping ticket (warn). Mandatory value (e.g. controlling area, unit of measure, price control): route to DLQ | RP-NONE | ALR-003 (DLQ cases) | P4 (P3 when routed to DLQ) |
| ERR-MAP-019 | DATA_QUALITY | CLS-DQ-02 | Transformation | Duplicate business key within one batch (DQ-029) | Keep the record with the highest `changeSeq`; log and drop the others (counted as `filtered` in the D5 completeness equation) | RP-NONE | - | P4 |
| ERR-MAP-020 | DATA_QUALITY | CLS-DQ-01 | Transformation | Implausible date: posting date in the future (DQ-015; Appendix D label ERR-VAL-007) or document date more than 30 days after the posting date (DQ-016) | Business exception queue (GL/AP/AR owner); not loaded until confirmed or corrected in SAP | RP-NONE | ALR-024 | P3 |
| ERR-MAP-021 | DATA_QUALITY | CLS-DQ-02 | Transformation | Referenced business partner (vendor/customer), material or original document (for a reversal) not found in the master-data cache (DQ-020) | Park up to 2 cycles and trigger an on-demand single-key read (I_Supplier, I_Customer, material); then business exception queue. Optional references (e.g. sales order on a receivable): warn only | RP-PARK | ALR-024 | P3 |
| ERR-MAP-022 | DATA_QUALITY | CLS-DQ-01 | Transformation | Other control-total mismatch inside a record set: bank statement opening + items != closing (DQ-031), pricing conditions vs net value, ML stock value vs standard price (DQ-036), GR over-delivery (DQ-037), asset values (DQ-038), schedule-line quantities | Bank statement and fixed assets: hold the statement/record in the business exception queue. Informational checks (ML, PO, SO): warn, as stated per mapping row | RP-NONE | ALR-024 | P3 |
| ERR-MAP-023 | DATA_QUALITY | CLS-DQ-01 | Transformation | Text encoding invalid: not valid UTF-8, not NFC, or contains control characters (DQ-039) | Clean (NFC normalise, strip control characters), log `correctedFields`, warn; record continues | RP-NONE | - | P4 |

### 3.3 Load (FinSight side) - ERR-LOAD

| Code | Category | Class | Source | Description | Default action | Retry policy | Alert ID | Severity |
|---|---|---|---|---|---|---|---|---|
| ERR-LOAD-001 | TRANSIENT | CLS-TRN-02 | FinSight API | HTTP 429 Too Many Requests (`RATE_LIMITED`) | Honour `Retry-After` header, else backoff with jitter; loader token bucket lowers rate by 20% for 5 min | RP-RA | ALR-015 | P3 |
| ERR-LOAD-002 | TRANSIENT | CLS-TRN-03 | FinSight API | HTTP 503 Service Unavailable (`SERVICE_UNAVAILABLE`) | Linear backoff 60 s intervals, max 5 attempts, then open circuit `cb-finsight-{tenant}` | RP-LIN60x5 | ALR-016 | P2 |
| ERR-LOAD-003 | PERMANENT | CLS-DQ-01 | FinSight API | HTTP 422 Business Rule Violation (`BUSINESS_RULE_VIOLATION`) | Log full context with rule name; route to business exception queue; no retry | RP-NONE | ALR-024 | P3 |
| ERR-LOAD-004 | PERMANENT | CLS-DQ-02 | FinSight API | HTTP 409 Duplicate Entry (`DUPLICATE_ENTRY`) (idempotent) | Compare payload SHA-256: skip and mark loaded if identical; if different, DLQ with reason `DUPLICATE_DIFFERENT_PAYLOAD` and alert | RP-NONE | ALR-003 | P3 |
| ERR-LOAD-005 | PERMANENT | CLS-PRM-01 | FinSight API | HTTP 401 Authentication Failure (`TOKEN_EXPIRED`) | Refresh token once (refresh_token grant, else client credentials) and retry; if still failing alert security team | RP-TOKEN | ALR-012 | P2 |
| ERR-LOAD-006 | PERMANENT | CLS-PRM-01 | FinSight API | HTTP 401 `INVALID_TOKEN` (malformed, revoked, wrong issuer) | Discard cached tokens; re-authenticate from scratch once; do not auto-retry the request; alert security team | RP-NONE | ALR-012 | P2 |
| ERR-LOAD-007 | PERMANENT | CLS-PRM-01 | FinSight API | HTTP 403 `INSUFFICIENT_SCOPE` | Pause affected domain for the tenant; alert platform admin to add the scope (e.g. `finsight.gl.write`); do not retry | RP-NONE | ALR-012 | P2 |
| ERR-LOAD-008 | PERMANENT | CLS-PRM-03 | FinSight API | HTTP 403 `TENANT_LOCKED` | Pause all domains for this tenant (open `cb-finsight-{tenant}` manually); alert project manager; do not retry; Kafka retains data | RP-NONE | ALR-022 | P2 |
| ERR-LOAD-009 | PERMANENT | CLS-PRM-02 | FinSight API | HTTP 400 `INVALID_REQUEST` (JSON schema validation failure) | Parse validation errors, log specifics, route to DLQ, do not retry | RP-NONE | ALR-003 | P2 |
| ERR-LOAD-010 | DATA_QUALITY | CLS-DQ-01 | FinSight API | HTTP 400 `INVALID_DATE_FORMAT` (not ISO 8601 `YYYY-MM-DD`) | Re-transform date and retry once; if still failing, DLQ | RP-FIX1 | ALR-003 | P3 |
| ERR-LOAD-011 | DATA_QUALITY | CLS-DQ-01 | FinSight API | HTTP 400 `INVALID_CURRENCY_CODE` | Check currency mapping table; apply correction if known and retry once; else DLQ | RP-FIX1 | ALR-003 | P3 |
| ERR-LOAD-012 | DATA_QUALITY | CLS-DQ-02 | FinSight API | HTTP 404 `RESOURCE_NOT_FOUND` (referenced master data missing in target) | Check master-data sync status; route to business exception queue; park | RP-PARK | ALR-024 | P3 |
| ERR-LOAD-013 | TRANSIENT | CLS-TRN-04 | FinSight API | HTTP 409 `CONCURRENT_MODIFICATION` | Retry after 5 s with optimistic locking check (re-read resource version), max 3 | RP-FIX5 | ALR-002 | P3 |
| ERR-LOAD-014 | DATA_QUALITY | CLS-DQ-02 | FinSight API | HTTP 422 `REFERENTIAL_INTEGRITY` (cost centre, GL account missing) | Trigger master-data sync for the referenced entity (DST-004/005), park and re-evaluate | RP-PARK | ALR-024 | P3 |
| ERR-LOAD-015 | SYSTEM | CLS-SYS-01 | FinSight API | HTTP 500 `INTERNAL_ERROR` | Retry with exponential backoff (base 2 s, max 3 attempts), then DLQ | RP-EXP3 | ALR-002 | P2 |
| ERR-LOAD-016 | TRANSIENT | CLS-TRN-03 | FinSight API | HTTP 504 `GATEWAY_TIMEOUT` | Check `GET /batches/{batchId}` first (may have succeeded); retry once after 30 s, then DLQ with `timeoutFlag=true` | RP-ONCE30 | ALR-003 | P3 |
| ERR-LOAD-017 | TRANSIENT | CLS-TRN-01 | FinSight API | Connect timeout (5 s), read timeout (30 s) or connection reset | Exponential backoff; idempotency key makes the retry safe | RP-EXP5 | ALR-011 | P3 |
| ERR-LOAD-018 | PERMANENT | CLS-PRM-02 | FinSight Loader | Client-side guard: batch > 1,000 records or > 5 MB | Auto-split into halves and resubmit (split is not counted as a retry) | RP-NONE | - | P4 |
| ERR-LOAD-019 | TRANSIENT | CLS-TRN-01 | FinSight API | Batch status unknown: no `batch.completed`/`batch.failed` webhook within 15 min | Poll `GET /batches/{batchId}`; if unknown, resubmit with the same idempotency keys | RP-EXP3 | ALR-002 | P3 |
| ERR-LOAD-020 | TRANSIENT | CLS-TRN-03 | Scheduler | Request attempted inside FinSight planned maintenance (1st Sun 02:00-06:00 IST) | Loader paused by calendar; attempt not counted; alerts muted (Section 13) | RP-NONE | - | P4 |
| ERR-LOAD-021 | PERMANENT | CLS-PRM-01 | FinSight OAuth | Token endpoint returns `invalid_client` / `unauthorized_client` (secret rotated or expired) | Stop loading for the tenant; alert security + platform; rotate secret in Secrets Manager | RP-NONE | ALR-013 | P1 |
| ERR-LOAD-022 | TRANSIENT | CLS-TRN-01 | FinSight OAuth | Token endpoint timeout or 5xx | Keep using the current token until expiry; retry with backoff | RP-EXP5 | ALR-013 | P3 (P1 via ALR-013 when token expiry < 300 s) |

Partial batches: a `batch.failed` webhook or batch status with per-record errors is split. Accepted records are committed. Each rejected record is classified individually using its FinSight error code and the rows above.

### 3.4 Reconciliation - ERR-RECON

| Code | Category | Class | Source | Description | Default action | Retry policy | Alert ID | Severity |
|---|---|---|---|---|---|---|---|---|
| ERR-RECON-001 | DATA_QUALITY | CLS-DQ-01 | Reconciliation | Record count mismatch between source and target | Generate break report, trigger investigation workflow | RP-NONE | ALR-004 | P2 |
| ERR-RECON-002 | DATA_QUALITY | CLS-DQ-01 | Reconciliation | Checksum variance exceeds tolerance threshold | Generate break report, escalate to data steward | RP-NONE | ALR-004 | P2 |
| ERR-RECON-003 | DATA_QUALITY | CLS-DQ-02 | Reconciliation | Referential integrity violation in target | Identify missing master data, trigger master data resync | RP-NONE | ALR-004 | P2 |
| ERR-RECON-004 | SYSTEM | CLS-SYS-01 | Reconciliation | Daily recon job not completed by 08:00 IST | Airflow re-run; alert so breaks can still be cleared by T+1 09:00 | RP-EXP3 | ALR-027 | P2 |
| ERR-RECON-005 | DATA_QUALITY | CLS-DQ-02 | Reconciliation | Orphan record in target (in FinSight, not in SAP, e.g. reversal not propagated) | Break report; trace lineage via `finsightRecordId` | RP-NONE | ALR-004 | P2 |
| ERR-RECON-006 | DATA_QUALITY | CLS-DQ-01 | Reconciliation | Timeliness: records visible in FinSight after the tier freshness SLA | Report in timeliness dimension (D5); feed SLO error budget | RP-NONE | ALR-009 | P3 |
| ERR-RECON-007 | DATA_QUALITY | CLS-DQ-01 | Reconciliation | Cross-domain consistency variance: AP/AR subledger open items differ from the GL balance of the reconciliation account (DQ-043), or intercompany pairs do not net | Break report to the GL/AP/AR owner (BRK-03); daily | RP-NONE | ALR-004 | P2 |
| ERR-RECON-008 | DATA_QUALITY | CLS-DQ-01 | Reconciliation | Trial balance variance: monthly SAP trial balance differs from FinSight by account and period (BRK-09) | Drill down to records and classify into BRK-01..04; entry in the monthly audit report (D5 s.6.3) | RP-NONE | ALR-004 | P2 |
| ERR-RECON-009 | PERMANENT | CLS-PRM-03 | Reconciliation | Tenant contamination: record found in a FinSight tenant other than its company code's tenant (BRK-10) | Stop the Loader for the tenant (`cb-finsight-{tenant}` forced open), purge the wrong records with the FinSight platform team, fix the tenant map, replay; escalate as P1 | RP-NONE | ALR-004 | P1 |

### 3.5 System - ERR-SYS

| Code | Category | Class | Source | Description | Default action | Retry policy | Alert ID | Severity |
|---|---|---|---|---|---|---|---|---|
| ERR-SYS-001 | SYSTEM | CLS-SYS-01 | Infrastructure | Kafka broker unreachable | Trigger circuit breaker on producers; Ingestion Gateway returns 503 and agent spools locally; alert infrastructure team P1 | RP-EXP5 | ALR-017 | P1 |
| ERR-SYS-002 | SYSTEM | CLS-SYS-01 | Infrastructure | Disk space below 10% on processing node | Alert infrastructure, archive old logs, request expansion | RP-NONE | ALR-018 | P2 |
| ERR-SYS-003 | SYSTEM | CLS-SYS-01 | Infrastructure | PostgreSQL `integration_control` unavailable (Multi-AZ failover typically 60-120 s) | Pause loaders (no idempotency check, so no load); retry connection with backoff | RP-EXP5 | ALR-028 | P1 |
| ERR-SYS-004 | SYSTEM | CLS-SYS-01 | Infrastructure | Pod CrashLoopBackOff / OOMKilled | Kubernetes restart; poison-message check (Section 11); scale or roll back | RP-NONE | ALR-029 | P2 |
| ERR-SYS-005 | SYSTEM | CLS-SYS-01 | Infrastructure | S3 claim-check read/write failure (`mer-int-claimcheck-aps1`) | Retry with backoff; halt domain after exhaustion | RP-EXP5 | ALR-002 | P2 |
| ERR-SYS-006 | SYSTEM | CLS-SYS-01 | Infrastructure | Secret retrieval failure (AWS Secrets Manager / Vault agent) | Use cached secret until its expiry; retry with backoff | RP-EXP5 | ALR-012 | P2 |
| ERR-SYS-007 | SYSTEM | CLS-SYS-01 | Infrastructure | MPLS / Direct Connect path down: agent cannot reach Ingestion Gateway | Agent spools to local disk (50 GB) and does not advance delta tokens; ODQ retains data | RP-EXP5 | ALR-030 | P1 |
| ERR-SYS-008 | SYSTEM | CLS-SYS-01 | Infrastructure | Glue Schema Registry unavailable | Use serde schema cache (24 h); new schemas cannot be registered | RP-EXP5 | ALR-002 | P3 |
| ERR-SYS-009 | SYSTEM | CLS-SYS-01 | Infrastructure | Ingestion Gateway 5xx / unavailable | Agent retries with backoff; `cb-ingestion` opens; agent spools locally | RP-EXP5 | ALR-016 | P2 |

**Registry total: 74 codes** (EXT 11, MAP 23, LOAD 22, RECON 9, SYS 9). ERR-MAP-016..023 and ERR-RECON-007..009 were added for the D3 mappings (`mappings/MAP_All_Domains_v1.md`, Lookups L-12) and the D5 rules. All 20 Appendix J codes are included with their Appendix J category, source, description and default action.

### 3.6 Appendix B FinSight error code mapping

| HTTP | FinSight error code | ERR code | Class | Action | Retry policy |
|---|---|---|---|---|---|
| 400 | INVALID_REQUEST | ERR-LOAD-009 | CLS-PRM-02 | Parse validation errors, log, DLQ | RP-NONE |
| 400 | INVALID_DATE_FORMAT | ERR-LOAD-010 | CLS-DQ-01 | Re-transform date, retry once, else DLQ | RP-FIX1 |
| 400 | INVALID_CURRENCY_CODE | ERR-LOAD-011 | CLS-DQ-01 | Currency mapping correction if known, else DLQ | RP-FIX1 |
| 401 | TOKEN_EXPIRED | ERR-LOAD-005 | CLS-PRM-01 | Refresh token (refresh_token grant) and retry | RP-TOKEN |
| 401 | INVALID_TOKEN | ERR-LOAD-006 | CLS-PRM-01 | Re-authenticate from scratch, alert security, no auto-retry | RP-NONE |
| 403 | INSUFFICIENT_SCOPE | ERR-LOAD-007 | CLS-PRM-01 | Alert platform admin, request scope, no retry | RP-NONE |
| 403 | TENANT_LOCKED | ERR-LOAD-008 | CLS-PRM-03 | Alert PM, pause tenant, no retry | RP-NONE |
| 404 | RESOURCE_NOT_FOUND | ERR-LOAD-012 | CLS-DQ-02 | Check master-data sync, business exception queue | RP-PARK |
| 409 | DUPLICATE_ENTRY | ERR-LOAD-004 | CLS-DQ-02 | Identical payload: skip; different: DLQ + alert | RP-NONE |
| 409 | CONCURRENT_MODIFICATION | ERR-LOAD-013 | CLS-TRN-04 | Retry after 5 s with optimistic lock check | RP-FIX5 |
| 422 | BUSINESS_RULE_VIOLATION | ERR-LOAD-003 | CLS-DQ-01 | Log rule context, business exception queue | RP-NONE |
| 422 | REFERENTIAL_INTEGRITY | ERR-LOAD-014 | CLS-DQ-02 | Sync master data first, park and re-evaluate | RP-PARK |
| 429 | RATE_LIMITED | ERR-LOAD-001 | CLS-TRN-02 | Honour Retry-After, backoff with jitter | RP-RA |
| 500 | INTERNAL_ERROR | ERR-LOAD-015 | CLS-SYS-01 | Backoff base 2 s, max 3 attempts, then DLQ | RP-EXP3 |
| 503 | SERVICE_UNAVAILABLE | ERR-LOAD-002 | CLS-TRN-03 | Linear 60 s, max 5, then circuit break | RP-LIN60x5 |
| 504 | GATEWAY_TIMEOUT | ERR-LOAD-016 | CLS-TRN-03 | Retry once after 30 s, then DLQ with timeout flag | RP-ONCE30 |

Any FinSight code not in this table is classified by HTTP status: other 4xx goes to CLS-PRM-02 (DLQ, no retry), other 5xx goes to CLS-SYS-01 (RP-EXP3). The unknown code is logged with `error_code=ERR-LOAD-009` or `ERR-LOAD-015` plus `finsight_error_code` so the registry can be extended.

---

## 4. Retry strategy specification

### 4.1 Formula

Exponential backoff with jitter (brief A2.3):

```
wait(attempt) = min(cap, random_uniform(base, base * 2^attempt))
attempt = 1, 2, 3, ... (attempt n is the n-th retry after the initial call)
base = 2 s, cap = 300 s
```

Randomising between `base` and `base * 2^attempt` spreads retries from the 12 domain consumers and 3 tenants, so they do not hit a recovering service at the same instant (thundering herd).

### 4.2 Worked table (base 2 s, cap 300 s)

| Retry attempt | base x 2^attempt | Min wait (s) | Max wait (s) | Max cumulative wait (s) |
|---|---|---|---|---|
| 1 | 4 | 2 | 4 | 4 |
| 2 | 8 | 2 | 8 | 12 |
| 3 | 16 | 2 | 16 | 28 |
| 4 | 32 | 2 | 32 | 60 |
| 5 | 64 | 2 | 64 | 124 |
| 6 | 128 | 2 | 128 | 252 |
| 7 | 256 | 2 | 256 | 508 |
| 8 | 512 | 2 | 300 (capped) | 808 |
| 9 | 1,024 | 2 | 300 (capped) | 1,108 |
| 10 | 2,048 | 2 | 300 (capped) | 1,408 |

With the default maximum of 5 transient attempts, the worst-case delay before a message is sent to the DLQ is 124 s of waiting plus 5 x the call timeout. Attempts 6-10 are listed only to show where the cap applies. Only the SAP Extraction Agent's spool drain (RP-EXP5 with unlimited attempts at cap, ERR-SYS-007) goes beyond attempt 5.

### 4.3 Retry policies per error class

| Policy ID | Rule | Max attempts | Used by (class / codes) |
|---|---|---|---|
| RP-EXP5 | Exponential backoff with jitter, base 2 s, cap 300 s | 5 | CLS-TRN-01, CLS-TRN-04 (SAP), CLS-SYS-01 infra (ERR-SYS-001/003/005..009) |
| RP-EXP3 | Exponential backoff with jitter, base 2 s, cap 300 s | 3 | ERR-EXT-001, ERR-EXT-010, ERR-LOAD-015 (500), ERR-LOAD-019, ERR-RECON-004 |
| RP-RA | Wait `Retry-After` (seconds or HTTP date) if present, else RP-EXP5 timing; +0-1 s jitter | 5 | CLS-TRN-02: ERR-LOAD-001 (429) |
| RP-FIX60 | Fixed 60 s wait (+0-5 s jitter) | 3 | CLS-TRN-02: ERR-EXT-002 (RFC pool) |
| RP-LIN60x5 | Linear 60 s, 120 s, 180 s, 240 s, 300 s, then open circuit | 5 | CLS-TRN-03: ERR-LOAD-002 (503), ERR-EXT-006 |
| RP-ONCE30 | Single retry after 30 s, then DLQ with `timeoutFlag=true` | 1 | CLS-TRN-03: ERR-LOAD-016 (504) |
| RP-ONCE | Single retry after 5 min (next poll slot if sooner) | 1 | ERR-EXT-004 |
| RP-FIX5 | Fixed 5 s wait with optimistic-lock re-read before each attempt | 3 | CLS-TRN-04: ERR-LOAD-013 |
| RP-TOKEN | Refresh token once, then repeat the request once | 1 | CLS-PRM-01: ERR-LOAD-005 |
| RP-FIX1 | Apply deterministic correction (D3 rule), then retry once | 1 | CLS-DQ-01: ERR-MAP-002/004, ERR-LOAD-010/011 |
| RP-PARK | Park in business exception queue; re-evaluate every 30 min after master-data sync events; escalate after 5 business days | until resolved | CLS-DQ-02: ERR-MAP-003/009/013, ERR-LOAD-012/014 |
| RP-NONE | No retry; DLQ / BEQ / halt as per code | 0 | CLS-PRM-01/02/03, remaining CLS-DQ-01/02 |

Linear 503 note: Appendix B says "linear backoff, 60 s intervals". We use an increasing linear step (60 s x n), so 5 attempts span 15 min, which covers a typical FinSight restart. A flat 60 s interval would give up after 5 min.

### 4.4 Retry budget

- **Rule:** per downstream (`sap-odata`, `sap-rfc`, `finsight-TNT-MER-MC01`, `finsight-TNT-MER-MC02`, `finsight-TNT-MER-MC03`, `ingestion-gateway`), retries may be at most **10% of requests per minute**, measured over a sliding 60 s window. There is a floor of 3 retries/min so that low-traffic periods can still retry. For each FinSight tenant the budget is a fixed **60 req/min** (10% of the 600 limit).
- **FinSight capacity split (per tenant):** 480 req/min for normal load (first attempts, per-domain quotas in Section 6 = D1 section 11.6) + 60 req/min retry budget = **540 req/min**, leaving **60 req/min headroom** of the 600 limit (token calls, other Zetheta clients). Retries therefore cannot push the tenant into 429.
- **When the budget is exhausted:** the retry is not sent. The partition is paused and the attempt is re-scheduled for the next window. Budget waits do not count as attempts. If the budget stays exhausted for 5 continuous minutes, the circuit breaker for that downstream is forced open.
- **Metric:** `integration_retry_budget_remaining_ratio{downstream}` (D6). The ratio of `integration_retries_total` to `integration_requests_total` drives ALR-015 / ALR-002.

### 4.5 Python reference implementation (Transformation Engine / Loader)

```python
import random, time
from collections import deque

BASE_S, CAP_S = 2.0, 300.0

def backoff(attempt: int, base: float = BASE_S, cap: float = CAP_S) -> float:
    """wait = min(cap, random(base, base * 2^attempt)); attempt starts at 1."""
    return min(cap, random.uniform(base, base * (2 ** attempt)))

class RetryBudget:
    """Retries <= 10% of requests in a sliding 60 s window, floor 3/min (per downstream)."""
    def __init__(self, ratio=0.10, window_s=60.0, floor=3, cap=None):   # FinSight tenant: cap=60
        self.ratio, self.window, self.floor, self.cap = ratio, window_s, floor, cap
        self.requests, self.retries = deque(), deque()

    def _trim(self, now):
        for q in (self.requests, self.retries):
            while q and now - q[0] > self.window:
                q.popleft()

    def record_request(self):
        self.requests.append(time.monotonic())

    def try_acquire_retry(self) -> bool:
        now = time.monotonic(); self._trim(now)
        allowed = max(self.floor, int(len(self.requests) * self.ratio))
        if self.cap is not None: allowed = self.cap      # fixed 60 req/min per FinSight tenant
        if len(self.retries) < allowed:
            self.retries.append(now); return True
        return False

def call_with_retry(send, policy_max_attempts, budget, breaker, retry_after=None):
    """send() returns a response or raises a ClassifiedError carrying .error_code/.retryable/.retry_after."""
    attempt = 0
    while True:
        breaker.before_call()                     # raises CircuitOpen -> partition paused
        budget.record_request()
        try:
            resp = send(); breaker.on_success(); return resp
        except ClassifiedError as e:
            breaker.on_failure(e)
            attempt += 1
            if not e.retryable or attempt > policy_max_attempts:
                raise                             # caller routes to DLQ / BEQ per registry
            if not budget.try_acquire_retry():
                raise RetryDeferred(e)            # pause partition, re-schedule next window
            time.sleep(e.retry_after or backoff(attempt))  # loader uses scheduled resume, not sleep
```

In production the loader does not call `sleep` inside the Kafka poll loop. It calls `consumer.pause(partitions)`, schedules the resume time and keeps polling, so heartbeats continue and no rebalance is triggered.

---

## 5. Circuit breaker

### 5.1 State machine

```mermaid
stateDiagram-v2
    [*] --> Closed
    Closed --> Open: failure rate >= 50% over last 20 calls (min 10 calls)<br/>OR 5 consecutive failures<br/>OR retry budget exhausted 5 min<br/>OR manual open (TENANT_LOCKED)
    Open --> HalfOpen: open timer expires<br/>(60 s, doubled per repeated trip, max 15 min)
    HalfOpen --> Closed: 3 consecutive probe successes<br/>(reset trip counter)
    HalfOpen --> Open: any probe failure<br/>(trip counter + 1, open duration x 2)
    Open --> Closed: manual close by operator (Ops Console, audited)
    Closed --> Closed: success / non-counting error (DQ, 4xx)
    note right of Open
        Calls rejected immediately (no network call)
        Kafka partitions paused, offsets not committed
        circuit_breaker_state = 1, ALR-016 fires after 1 min
    end note
    note right of HalfOpen
        Max 3 concurrent probe calls
        Other calls still rejected
        circuit_breaker_state = 2
    end note
```

### 5.2 Parameters

| Parameter | Value | Notes |
|---|---|---|
| Sliding window type / size | Count-based, last 20 calls | Per breaker instance |
| Minimum calls before rate is evaluated | 10 | Avoids tripping on 1 of 2 failures |
| Failure-rate threshold | >= 50% | |
| Consecutive-failure threshold | 5 | Trips faster during hard outages |
| Open duration | 60 s initial; x2 on each repeated trip (60, 120, 240, 480, 900 s); max 15 min | Trip counter resets after the circuit has been Closed for 15 min |
| Half-open probe calls | 3 (max concurrent 3) | Probes are real requests from the head of the paused partition |
| Success threshold to close | 3 consecutive successes | |
| Counted as failure | CLS-TRN-01, CLS-TRN-03, CLS-SYS-01 (5xx, timeouts, connection errors) | 429 is handled by the rate limiter. 4xx/DQ errors are the caller's fault and do not count |
| State metric | `circuit_breaker_state{service}`: 0 = Closed, 1 = Open, 2 = Half-Open | D6 MON-012 |

### 5.3 Instances (per dependency)

| Instance (`service` label) | Protects | Owner component | Effect when Open |
|---|---|---|---|
| `cb-sap-odata` | SAP Web Dispatcher + Gateway (all ODP OData services) | SAP Extraction Agent | All ODP pollers pause; delta tokens frozen; data stays in ODQ |
| `cb-sap-rfc` | SAP RFC/BAPI via JCo (master-data reads) | SAP Extraction Agent | RFC reads paused; transformations use last master-data snapshot |
| `cb-ingestion` | Ingestion Gateway (agent -> AWS) | SAP Extraction Agent | Agent spools to local disk; delta tokens not advanced |
| `cb-kafka-producer` | Amazon MSK (producer side) | Ingestion Gateway, Transformation Engine | Gateway returns 503 to agent; transformer pauses consumption |
| `cb-finsight-TNT-MER-MC01` | FinSight tenant MC01 | FinSight Loader | `cg-loader-*-mc01` consumer groups paused; MC02/MC03 continue |
| `cb-finsight-TNT-MER-MC02` | FinSight tenant MC02 | FinSight Loader | As above for MC02 |
| `cb-finsight-TNT-MER-MC03` | FinSight tenant MC03 | FinSight Loader | As above for MC03 |

The baseline downstreams are SAP OData, SAP RFC and FinSight per tenant. `cb-ingestion` and `cb-kafka-producer` are internal instances added so that ERR-SYS-001 and ERR-SYS-009 can "trigger circuit breaker" as Appendix J requires. The OAuth token endpoint shares the tenant breaker of the tenant whose token is being requested.

---

## 6. Bulkheads

### 6.1 Per-domain consumer groups and pools

Each domain has its own consumer groups, pod deployment, thread pool, SAP session quota (OData/RFC) and FinSight request share. A slow or failing domain can only exhaust its own resources. The loader uses one consumer group per domain and tenant (it reads the domain topic and filters on `companyCode`). The 3x read amplification is negligible at 700K records/day, and it lets a tenant circuit pause only that tenant.

| Domain slug | Transform consumer group | Loader consumer groups | Partitions | SAP parallel requests (per provider) | SAP OData sessions | SAP RFC sessions | FinSight req/min share (per tenant) |
|---|---|---|---|---|---|---|---|
| gl | `cg-transform-gl` | `cg-loader-gl-{mc01,mc02,mc03}` | 24 | 4 | 4 | 0 | 120 |
| ap | `cg-transform-ap` | `cg-loader-ap-{...}` | 12 | 4 | 4 | 0 | 60 |
| ar | `cg-transform-ar` | `cg-loader-ar-{...}` | 12 | 4 | 4 | 0 | 60 |
| bank | `cg-transform-bank` | `cg-loader-bank-{...}` | 6 | 4 | 4 | 0 | 40 |
| matledger | `cg-transform-matledger` | `cg-loader-matledger-{...}` | 6 | 2 | Tier 2 group: 4 (2 each, staggered, max 4 concurrent) | 0 | 25 |
| po | `cg-transform-po` | `cg-loader-po-{...}` | 6 | 2 | (Tier 2 group) | 0 | 25 |
| so | `cg-transform-so` | `cg-loader-so-{...}` | 6 | 2 | (Tier 2 group) | 0 | 25 |
| inventory | `cg-transform-inventory` | `cg-loader-inventory-{...}` | 6 | 2 | (Tier 2 group) | 0 | 25 |
| costcentre | `cg-transform-costcentre` | `cg-loader-costcentre-{...}` | 6 | 4 | Tier 3 group: 4 (05:00, sequential) | Tier 3 group: 4 | 25 |
| profitcentre | `cg-transform-profitcentre` | `cg-loader-profitcentre-{...}` | 6 | 4 | (Tier 3 group) | (Tier 3 group) | 25 |
| fixedasset | `cg-transform-fixedasset` | `cg-loader-fixedasset-{...}` | 6 | 4 | (Tier 3 group) | (Tier 3 group) | 25 |
| budget | `cg-transform-budget` | `cg-loader-budget-{...}` | 6 | 4 | (Tier 3 group) | (Tier 3 group) | 25 |
| (shared) recon totals job, on-demand backfill | - | - | - | - | 4 | 0 | - |
| (shared) hierarchy reads (costcentre, profitcentre BAPIs) / reserve | - | - | - | - | 0 | 8 | - |
| **Total** | 12 groups | 36 groups | 108 | - | **28** | **12** | **480** first attempts + **60** retry budget = **540** |

- **SAP session budget:** 40 sessions in total = 28 OData + 12 RFC, the same split as D1 section 13.4 (GL 4; AP, AR, Bank 4 each; Tier 2 group 4; Tier 3 group 4 OData + 4 RFC; recon/backfill 4 OData; hierarchy reads/reserve 8 RFC). The JCo RFC pool is capped at 12 and the agent's global semaphore counts OData and RFC sessions together, so the total never exceeds 40 even if a quota is misconfigured. That leaves 10 of SAP's 50 connections for other consumers. A domain or group that has used its quota waits (ERR-EXT-002); it cannot borrow from another. SAP work-process health for MON-007 is read from SAP Host Agent (`sapcontrol` `ABAPGetWPTable` over HTTPS), not via RFC, so monitoring does not use the budget.
- **FinSight share:** per tenant, 480 req/min for normal load (the per-domain shares above, which include batch status polls `GET /batches/{batchId}`) + 60 req/min retry budget (Section 4.4) = 540 of 600 req/min, leaving 60 req/min headroom. Burst is capped at 50 per tenant, as FinSight enforces.
- **Compute:** each domain has its own Kubernetes Deployment with CPU/memory requests and limits and a HorizontalPodAutoscaler on consumer lag (KEDA Kafka scaler). A memory leak in `transform-gl` cannot evict `transform-ap` pods because the requests are guaranteed.

---

## 7. Timeouts

| Call | Connect timeout | Read / overall timeout | Error code on expiry | Notes |
|---|---|---|---|---|
| Agent -> SAP OData (per package of 50,000 rows) | 5 s | 60 s | ERR-EXT-005 | Server-side paging with `$skiptoken` keeps packages under 60 s |
| Agent -> SAP RFC/BAPI (JCo) | 5 s | 30 s | ERR-EXT-001 | JCo pool wait for a free connection: 10 s, then ERR-EXT-002 |
| Agent -> Ingestion Gateway (push) | 5 s | 30 s | ERR-SYS-009 | mTLS; gzip payloads |
| Loader -> FinSight batch `POST ...:batch` | 5 s | 30 s | ERR-LOAD-017 | A2.3 "30 s for batch operations" |
| Loader -> FinSight single `PUT`/`GET` (master upsert, batch status) | 5 s | 5 s | ERR-LOAD-017 | A2.3 "5 s for API calls" |
| Loader -> OAuth `POST /oauth2/token` | 5 s | 10 s | ERR-LOAD-022 | Refresh at 80% of 3600 s TTL (2,880 s) |
| Kafka producer | - | `request.timeout.ms` 30,000; `delivery.timeout.ms` 120,000 | ERR-SYS-001 | acks=all, idempotent producer |
| Kafka consumer | - | `session.timeout.ms` 45,000; `max.poll.interval.ms` 300,000 | ERR-SYS-004 | Retries use pause/resume, so the poll loop never blocks |
| PostgreSQL (control store) | 5 s | `statement_timeout` 10 s | ERR-SYS-003 | Recon jobs: 300 s statement timeout |
| S3 (claim check, DLQ payload) | 5 s | 30 s | ERR-SYS-005 | SDK standard retry mode disabled; our policy applies |
| Glue Schema Registry | 5 s | 10 s | ERR-SYS-008 | Serde cache 24 h |
| Airflow extraction task | - | `execution_timeout` 25 min | ERR-EXT-005 | Must finish inside the 30 min ODP cycle |
| FinSight async batch completion | - | 15 min (webhook or status) | ERR-LOAD-019 | |

---

## 8. Dead Letter Queue architecture

### 8.1 Flow

```mermaid
flowchart LR
    subgraph Pipeline
        RAW[(sap.raw.domain.v1)] --> TE[Transformation Engine]
        TE --> READY[(finsight.ready.domain.v1)]
        READY --> LD[FinSight Loader]
        LD -->|2xx / identical 409| FS[FinSight API]
    end
    TE -->|DQ / PRM error or retries exhausted| DLQW[DLQ Writer]
    LD -->|retries exhausted / PRM / DQ| DLQW
    DLQW -->|payload > 0 bytes| S3[(S3 mer-int-raw-aps1/dlq/...)]
    DLQW -->|envelope| DLQ[(dlq.domain.v1<br/>30-day retention)]
    DLQW -->|index row| IDX[(integration_control.dlq_index)]
    DLQ --> IDXC[DLQ Indexer] --> IDX
    IDX -->|class CLS-DQ-01/02| BEQ[Business Exception Queue<br/>AP / AR / GL owners]
    IDX -->|class TRN / PRM / SYS| OPS[Ops Console<br/>Inspect / Replay / Discard]
    BEQ -->|fixed in SAP or master synced| RPL[Replay Service]
    OPS -->|replay approved| RPL
    RPL -->|re-run current transform on original payload<br/>same Idempotency-Key| READY
    RPL --> AUD[(integration.audit.v1 -> S3 audit, Object Lock 8 years)]
    IDX --> MET[integration_dlq_depth metric] --> MON[D6 MON-005 / ALR-003]
```

### 8.2 DLQ message envelope (JSON Schema, draft 2020-12)

The envelope is the value of the Kafka record on `dlq.{domain}.v1` (key = original key `{companyCode}|{documentKey}`). The original payload is stored in S3 and referenced (claim check), so the DLQ topic stays small and PII stays in the encrypted bucket.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://schemas.meridian.local/integration/dlq-envelope/v1.json",
  "title": "DLQ envelope v1",
  "type": "object",
  "required": ["dlqId", "domain", "companyCode", "tenantId", "stage", "errorCode", "errorClass",
               "errorCategory", "errorMessage", "attempts", "firstFailureAt", "lastFailureAt",
               "correlationId", "batchId", "idempotencyKey", "businessKey", "originalPayloadRef",
               "source", "status"],
  "properties": {
    "dlqId":          {"type": "string", "format": "uuid"},
    "domain":         {"enum": ["gl","ap","ar","costcentre","profitcentre","matledger","po","so","fixedasset","bank","budget","inventory"]},
    "companyCode":    {"enum": ["MC01","MC02","MC03"]},
    "tenantId":       {"type": ["string","null"], "pattern": "^TNT-MER-MC0[1-3](-SBX)?$"},
    "stage":          {"enum": ["EXTRACT","INGEST","TRANSFORM","LOAD","RECON"]},
    "errorCode":      {"type": "string", "pattern": "^ERR-(EXT|MAP|LOAD|RECON|SYS)-[0-9]{3}$"},
    "errorClass":     {"type": "string", "pattern": "^CLS-(TRN|PRM|DQ|SYS)-[0-9]{2}$"},
    "errorCategory":  {"enum": ["TRANSIENT","PERMANENT","DATA_QUALITY","SYSTEM"]},
    "errorMessage":   {"type": "string", "maxLength": 2000},
    "httpStatus":     {"type": ["integer","null"]},
    "finsightErrorCode": {"type": ["string","null"]},
    "dqRuleId":       {"type": ["string","null"], "pattern": "^DQ-[0-9]{3}$"},
    "attempts":       {"type": "integer", "minimum": 0},
    "timeoutFlag":    {"type": "boolean", "default": false},
    "firstFailureAt": {"type": "string", "format": "date-time"},
    "lastFailureAt":  {"type": "string", "format": "date-time"},
    "correlationId":  {"type": "string", "format": "uuid"},
    "traceparent":    {"type": ["string","null"]},
    "batchId":        {"type": "string", "pattern": "^BATCH-[A-Z]+-[0-9]{12}-[0-9]{3}$"},
    "idempotencyKey": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
    "businessKey":    {"type": "string"},
    "changeSeq":      {"type": ["integer","null"]},
    "transformVersion": {"type": ["string","null"]},
    "originalPayloadRef": {
      "type": "object",
      "required": ["bucket", "key", "sha256", "sizeBytes"],
      "properties": {
        "bucket":    {"const": "mer-int-raw-aps1"},
        "key":       {"type": "string"},
        "sha256":    {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "sizeBytes": {"type": "integer"},
        "contentType": {"type": "string"}
      }
    },
    "source": {
      "type": "object",
      "required": ["topic", "partition", "offset"],
      "properties": {"topic": {"type": "string"}, "partition": {"type": "integer"}, "offset": {"type": "integer"}}
    },
    "route":  {"enum": ["OPS","BUSINESS_EXCEPTION"]},
    "parkedBehind": {"type": ["string","null"], "description": "dlqId of an earlier message with the same key (ordering, Section 12)"},
    "status": {"enum": ["OPEN","PARKED","REPLAY_REQUESTED","REPLAYED","RESOLVED_SKIPPED","DISCARDED"]}
  },
  "additionalProperties": false
}
```

S3 payload key: `dlq/{domain}/{yyyy}/{mm}/{dd}/{dlqId}.json.gz` (SSE-KMS).

### 8.3 DLQ index (Control & State Store)

```sql
CREATE TABLE dlq_index (
  dlq_id UUID PRIMARY KEY, domain TEXT NOT NULL, company_code CHAR(4) NOT NULL,
  error_code TEXT NOT NULL, error_class TEXT NOT NULL, route TEXT NOT NULL,
  business_key TEXT NOT NULL, idempotency_key CHAR(64) NOT NULL, change_seq BIGINT,
  attempts INT NOT NULL, first_failure_at TIMESTAMPTZ NOT NULL, last_failure_at TIMESTAMPTZ NOT NULL,
  correlation_id UUID NOT NULL, batch_id TEXT NOT NULL, payload_s3_key TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'OPEN', owner_group TEXT, assigned_to TEXT,
  resolved_at TIMESTAMPTZ, resolution_note TEXT, approved_by TEXT);
CREATE INDEX ON dlq_index (domain, status);
CREATE INDEX ON dlq_index (business_key) WHERE status IN ('OPEN','PARKED','REPLAY_REQUESTED');
```

### 8.4 Retention

| Store | Retention | Reason |
|---|---|---|
| Kafka `dlq.{domain}.v1` | 30 days | Extended retention compared with 7 days for raw/ready |
| S3 DLQ payloads (`mer-int-raw-aps1/dlq/`) | 400 days (lifecycle to Glacier Instant Retrieval after 30 days) | Covers a full fiscal year plus statutory audit |
| `dlq_index` rows | 400 days in PostgreSQL, then exported to `mer-int-audit-aps1` | Operational search |
| DLQ lifecycle events (created, replayed, discarded, approver) | 8 years in `mer-int-audit-aps1` (Object Lock, compliance mode) via `integration.audit.v1` | Companies Act sec 128 audit trail |

### 8.5 Inspection UI (Integration Ops Console)

- Web UI on EKS behind an internal ALB, with Azure AD SSO (OIDC). Every action is written to `integration.audit.v1`.
- **Views:** DLQ list filtered by domain, company code, error code/class, age and status; message detail (envelope, decoded payload from S3 with PII masked per D6 Section 4.4, error history, lineage, Jaeger trace link by `traceparent`); grouping by error code for bulk actions.
- **Roles (Azure AD groups):**

| Role | Can do |
|---|---|
| `INT-OPS-VIEWER` | View all |
| `INT-OPS-OPERATOR` (FDE on-call, Integration Lead) | Replay; bulk replay up to 1,000 messages |
| `INT-OPS-APPROVER` (Integration Lead, Marcus Wei) | Approve bulk replay > 1,000 messages and any discard (four-eyes: approver != requester) |
| `FIN-STEWARD-{GL,AP,AR,CO,TRY,FA,PRC,SLS,INV,FPA}` | View and comment on business exceptions for their domain; mark "fixed in SAP" |
| `AUDIT-READONLY` (Dr. Sanjay Kulkarni's team) | View all, including history |

- **No payload editing.** Financial corrections are made in SAP. Technical corrections are made in mapping config (versioned, D3) and applied on replay.

### 8.6 Replay procedure (dedupe via idempotency key)

1. **Identify the root cause** and fix it: a SAP master-data change, mapping release (new `transformVersion`), credential or scope fix, or FinSight recovery. Link the fix (change ticket / Git commit) in the console.
2. **Select messages:** by `dlqId`, or by filter (domain + error code + time range). The console shows count, oldest/newest and affected business keys.
3. **Dry run:** the Replay Service fetches each original payload from S3, verifies the `sha256`, and runs the current Transformation Engine version in validate-only mode. Records that still fail are reported and stay in the DLQ.
4. **Approval:** more than 1,000 messages, or any discard, requires an `INT-OPS-APPROVER`.
5. **Ordering:** messages are replayed per business key in ascending `changeSeq`. Messages parked behind them (`parkedBehind`) are released in the same order (Section 12).
6. **Publish:** records go to `finsight.ready.{domain}.v1` with the **original `Idempotency-Key`** (SHA-256 of `S4H|{domain}|{businessKey}|{changeSeq}`) and a new `X-Batch-ID` with suffix `-R{n}`, keeping the original `X-Correlation-ID`. Replay traffic is limited to 50% of the domain's FinSight share.
7. **Dedupe:** the loader checks `integration_control.idempotency_keys` (7-day TTL). If the key is marked LOADED, the record is skipped. After 7 days, FinSight dedupes within its own 72 h window, or it returns 409 `DUPLICATE_ENTRY`, which is handled by payload-hash comparison (ERR-LOAD-004). A replay therefore cannot create a duplicate posting.
8. **Close:** status is set to REPLAYED or RESOLVED_SKIPPED and a lineage update is written. The Reconciliation Service re-runs for the affected domain/date (D5).

### 8.7 Business exception queue (BEQ) routing

DLQ index rows with class CLS-DQ-01 or CLS-DQ-02 and `route=BUSINESS_EXCEPTION` are assigned to a finance owner group by domain and company code.

| Domain | Owner group (client Finance) | Typical codes | Channel | SLA |
|---|---|---|---|---|
| gl | GL Accounting lead per company code (MC01/MC02/MC03) | ERR-MAP-009, ERR-MAP-010, ERR-MAP-020, ERR-MAP-021 (reversal original), ERR-LOAD-003 | Teams `#fin-gl-exceptions` + 08:00 IST email digest | Ack 1 business day; resolve 2 business days; same day during month-end close (WD-3 to WD+3) |
| ap | Accounts Payable lead | ERR-MAP-015, ERR-MAP-016 (vendor GSTIN/PAN quarantine), ERR-MAP-021 (vendor), ERR-LOAD-012 (vendor), ERR-LOAD-003 | Teams `#fin-ap-exceptions` + digest | As GL |
| ar | Accounts Receivable / Credit lead | ERR-MAP-015, ERR-MAP-021 (customer), ERR-LOAD-012 (customer) | Teams `#fin-ar-exceptions` + digest | As GL |
| costcentre, profitcentre, budget | Controlling (CO) / FP&A | ERR-MAP-003, ERR-MAP-013, ERR-MAP-017 (hierarchy), ERR-LOAD-014 | Teams `#fin-co-exceptions` + digest | As GL |
| bank | Treasury | ERR-MAP-022 (statement balance), ERR-LOAD-003 | Teams `#fin-treasury-exceptions` | Ack 4 business hours |
| fixedasset, matledger, inventory, po, so | Asset accounting / Cost accounting / Procurement / Sales ops | ERR-MAP-001..004, ERR-MAP-021 (material), ERR-MAP-022 (asset values), ERR-LOAD-012 | Teams + digest | As GL |

Exceptions not acknowledged within 1 business day open an ITSM ticket and raise ALR-024 (P3). Parked items (RP-PARK) are re-evaluated automatically every 30 min after master-data sync events. Items open for 5 business days are escalated to the CFO office in the weekly review.

---

## 9. Error notification matrix

| Class | Default severity (escalated severity, trigger) | Channel | Recipient (persona / team) | Ack SLA | Resolve SLA |
|---|---|---|---|---|---|
| CLS-TRN-01 Network/timeout | P3 (P1 if error rate > 5% for 5 min, ALR-002) | Teams `#int-ops`; PagerDuty when P1 | FDE on-call | P3: next business day; P1: 5 min | P3: 3 business days; P1: 1 h |
| CLS-TRN-02 Rate limited | P3 (P2 when headroom < 10%, ALR-014; P1 RFC pool > 35, ALR-005) | Teams; PagerDuty for P1/P2 | FDE on-call; Marcus Wei (FinSight quota); Priya Deshmukh (RFC pool) | P2: 15 min; P1: 5 min | P2: 4 h; P1: 1 h |
| CLS-TRN-03 Unavailable/maintenance | P2 (circuit open, ALR-016) | PagerDuty (business hours) + Teams | FDE on-call; Marcus Wei (FinSight) or Priya Deshmukh (SAP) | 15 min | 4 h |
| CLS-TRN-04 Concurrency/lock | P3 (P2 if ODP delta missed, ALR-006) | Teams; ITSM ticket | FDE on-call; SAP Basis for ODQ locks | Next business day / 15 min | 3 business days / 4 h |
| CLS-PRM-01 Auth | P2 (P1 for ERR-LOAD-021 tenant-wide token failure) | PagerDuty + email to security | FDE on-call; client Security team; Zetheta platform (Marcus Wei); SAP Basis for ERR-EXT-007 | 15 min / 5 min | 4 h / 1 h |
| CLS-PRM-02 Schema/contract | P1 for breaking schema change (ALR-021); P2 for 400 INVALID_REQUEST and rule defects | PagerDuty + Teams + email | FDE on-call; Zetheta Integration Lead; Priya Deshmukh (support pack) | 5 min / 15 min | Containment (domain halted, others running) 1 h; mapping fix within 2 business days |
| CLS-PRM-03 Tenant/config | P2 (ALR-022) | PagerDuty + email | Project manager; Marcus Wei; Rajesh Venkataraman informed | 15 min | 4 h, or as soon as FinSight unlocks |
| CLS-DQ-01 Validation | P3 | BEQ: Teams per finance team + 08:00 digest; ITSM ticket if not acked in 1 business day | GL/AP/AR/CO owners (Section 8.7) | 1 business day | 2 business days (same day at month-end) |
| CLS-DQ-02 Referential | P3 (P2 if recon break, ALR-004) | BEQ; recon break: PagerDuty business hours | Master-data owners; data steward; FDE on-call for recon breaks | 1 business day / 15 min | 2 business days / break explained by T+1 09:00 IST |
| CLS-SYS-01 Infrastructure | P1 (Kafka broker, control store, DC link); P2 (disk, pods, resources) | PagerDuty 24x7 + Teams; NRDP passive check to client Nagios | FDE on-call -> Zetheta Integration Lead -> Marcus Wei (AWS) / Rajesh Venkataraman (on-prem, network) | 5 min / 15 min | 1 h / 4 h |

Severity definitions follow the baseline: P1 page 24x7 (ack 5 min, resolve 1 h); P2 page in business hours (ack 15 min, resolve 4 h); P3 ticket (next business day); P4 weekly review. The CFO (Ananya Krishnan) gets an email when a Tier 1 domain is stale beyond 4 h, or when a schema change halts GL. Escalation steps follow D6 Section 10.

---

## 10. Schema change handling: SAP support pack changes I_JournalEntry

Scenario (brief case study 4): a SAP support pack changes the structure of CDS view `I_JournalEntry` (header). The same procedure applies to `I_JournalEntryItem` used by SRC-001.

### 10.1 Detection (three independent signals)

| # | Signal | Where | Code | Timing |
|---|---|---|---|---|
| 1 | `$metadata` fingerprint diff: before each ODP cycle the agent fetches the service `$metadata` and computes SHA-256 over (property name, EDM type, MaxLength, Precision, Scale, Nullable) of the entity type. It compares this with the registered contract in `integration_control.source_contract` | SAP Extraction Agent | ERR-EXT-009 | Next 30 min cycle after the transport is imported |
| 2 | ODP subscription invalidated (provider structure changed) returned by ODQ | SAP Extraction Agent | ERR-EXT-003 | First delta request after import |
| 3 | Schema registry diff: the new raw schema version fails the BACKWARD compatibility check in Glue Schema Registry, or the Transformation Engine meets an unknown or missing mapped field | Ingestion Gateway / Transformation Engine | ERR-MAP-007 | On first record |
| (Preventive) | SAP Basis (Priya Deshmukh) adds the integration to the support-pack change checklist. QAS (S4Q 300) is upgraded first, so signal 1 fires in QAS days before PRD | Change management | - | Before PRD import |

### 10.2 Decision

| Change type | Example | Action |
|---|---|---|
| Additive, nullable field | New field added to `I_JournalEntry` | Continue loading. Unmapped field is kept in raw payload. ERR-EXT-009 at P3; mapping ticket created |
| Breaking | Field removed/renamed, type or length changed, key change, ODP subscription invalidated | Halt GL domain (below), P1 ALR-021 |

### 10.3 Graceful degradation (breaking change)

1. **Halt only the affected domain.** Set feature flag `domain.gl.enabled=false` for the transformation stage, and pause `cg-transform-gl`. The other 11 domains (AP, AR, bank, ...) keep extracting and loading. AP/AR open items still reach FinSight, so working-capital dashboards stay current.
2. **Buffer, do not drop.**
   - If ODP still delivers (signal 1 or 3 only): the agent keeps extracting GL into `sap.raw.gl.v1`. The raw envelope keeps the SAP row plus `sourceSchemaFingerprint`, so no field is lost. Data is buffered in Kafka for 7 days, with a copy in `mer-int-raw-aps1`.
   - If the subscription is invalidated (signal 2): extraction stops. Unconfirmed deltas stay in SAP ODQ because the delta token is not advanced. Recovery is a delta re-init (init without data transfer) plus a gap fill by change date window from the last successful token timestamp.
3. **Alert.** ALR-021 (P1) pages the FDE on-call, with a Teams post to `#int-ops` and an email to Zetheta Integration Lead, Priya Deshmukh and Marcus Wei. The CFO office gets a notice: "GL figures in FinSight frozen as of {timestamp}; AP/AR/bank unaffected". MON-001 shows GL as RED, MON-009 shows its freshness, and MON-012 shows no open circuit (this is a halt, not an outage).
4. **Fix.** Update mapping (D3) to the new structure, register the new Avro schema version (BACKWARD compatible on `finsight.ready.gl.v1`), and deploy the new `transformVersion` through DEV -> QAS -> PRD with blue-green deployment (D8). Target: within 2 business days.
5. **Resume.** Re-enable the flag. `cg-transform-gl` resumes from its committed offset, so buffered records are transformed with the new version in original order. Lineage records the `transformVersion` per record.
6. **Retention guard.** If the fix will take more than 5 days, raise `retention.ms` on `sap.raw.gl.v1` to 14 days (change approved by Integration Lead). Otherwise, after the fix, replay from the S3 raw copy.
7. **Verify.** Run an ad-hoc reconciliation for GL on the affected posting dates (D5), then close ALR-021. Test coverage: D7 TST-FIN (malformed data / schema change injection).

---

## 11. Poison message handling

A poison message is one that can never be processed and would otherwise block a partition or crash consumers.

- **Deserialisation failure** (bad magic byte, unknown schema ID, corrupt Avro): the consumer catches it, writes the raw bytes to S3 and a DLQ envelope (ERR-MAP-014), commits the offset and continues. There is no retry.
- **Crash-causing message** (OOM or unhandled exception kills the pod): before processing, each consumer writes `(group, topic, partition, offset)` to `integration_control.inflight` and clears it on commit. On start-up, if the same in-flight offset has been seen 3 times, the consumer skips it to the DLQ (ERR-MAP-014) and raises ERR-SYS-004.
- **Oversized message** (> 1 MB without claim check): rejected at the Ingestion Gateway and stored via claim check. A message > 10 MB goes to the DLQ.
- **Retry loop guard:** each record carries an `attempts` header. Any record with more attempts than its policy allows goes to the DLQ, regardless of the stage that sees it.

---

## 12. Ordering guarantees during retries

- **Kafka:** key = `{companyCode}|{documentKey}`, so all changes of one document land on one partition in order. Producers are idempotent with acks=all, which prevents reordering on producer retry.
- **In-place retries** (transient, within budget): the partition is paused and the head message retried. Later messages on that partition wait (head-of-line blocking). This holds for at most 124 s (RP-EXP5) or 15 min (RP-LIN60x5). When a tenant circuit is open, all messages of that tenant wait in Kafka, which preserves order.
- **When a message goes to the DLQ:** later messages with the **same business key** must not overtake it. The transformer and loader check an in-memory set of open DLQ keys, refreshed from `dlq_index` every 30 s and updated synchronously by the local DLQ writer. A match is diverted to the DLQ as `PARKED`, with `parkedBehind` = the blocking `dlqId`. Messages with other keys continue.
- **Replay:** in ascending `changeSeq` per key (Section 8.6).
- **Stale-update guard:** the loader stores the last loaded `changeSeq` per business key. A record with a lower `changeSeq` is skipped and logged. Its idempotency key differs, so FinSight would otherwise accept it as an older version.
- **Across domains:** there is no global ordering. Referential dependencies (for example, a cost centre must exist before a GL line that uses it) are handled with RP-PARK and master-data-first scheduling (Tier 3 at 05:00, before business hours).

---

## 13. FinSight maintenance window handling

- **Planned:** 1st Sunday of each month, 02:00-06:00 IST. The scheduler calendar sets `integration_domain_paused{domain, reason="finsight_maintenance"}=1` for all domains from 01:55 until 06:00, followed by 45 min `catchup_grace`. The loader pauses all `cg-loader-*` groups before the window, so no requests are sent (ERR-LOAD-020 logged only if a request slips through). Circuit breakers are not tripped, and 503s inside the window are not counted.
- **Alert suppression:** an Alertmanager `time_intervals` entry `finsight-maintenance` (Asia/Kolkata, Sunday, days 1-7, 02:00-06:30 including 30 min drain) mutes all alerts labelled `scope="finsight"`: ALR-012..016 (ALR-016 only for `cb-finsight-*`), ALR-026 and ALR-032 (see `monitoring/alertmanager_routes.yaml`). Freshness and health alerts (ALR-001, ALR-009, ALR-010) do not fire because they exclude domains with `integration_domain_paused == 1`.
- **Extraction during the window:** the SAP batch window (01:00-04:30) blackout applies anyway. From 04:45 extraction resumes and Kafka buffers (7-day retention).
- **Drain:** at 06:00 the loader runs a `GET` health probe per tenant, then resumes at 50% of the domain share for 15 min, then 100%. The order is Tier 1 first (gl, ap, ar, bank), then Tier 2, then Tier 3. The expected Sunday backlog is under 20K records, which drains in under 15 min at 540 req/min x 1,000 records/batch.
- **Overrun or unplanned outage:** 503 -> RP-LIN60x5 -> circuit open. The behaviour is the same (pause, buffer, drain). After 6 h of outage, ALR-001 shows RED for Tier 1 domains and the CFO office is informed.
- **SAP maintenance** (2nd/4th Sat 22:00-06:00): the scheduler pauses extraction the same way, `integration_domain_paused{reason="sap_maintenance"}=1`, and `scope="sap"` alerts (ALR-005, ALR-006, ALR-025, ALR-016 for `cb-sap-*`) are muted until Sunday 06:30 IST.

---

## 14. Traceability

| Brief requirement (Day 8 / A2.3 / Appendix B, J) | Section |
|---|---|
| Taxonomy TRANSIENT / PERMANENT / DATA QUALITY / SYSTEM with sub-categories | 2 |
| Backoff formula with jitter | 4.1-4.2 |
| Circuit breaker state machine and parameters | 5 |
| Bulkhead per domain | 6 |
| Timeouts (5 s API / 30 s batch) | 7 |
| Retry budget | 4.4 |
| DLQ with extended retention, inspection, reprocessing | 8 |
| Error notification matrix | 9 |
| All Appendix B codes handled | 3.3, 3.6 |
| All Appendix J codes in registry | 3 |
| Case study schema change (I_JournalEntry) | 10 |
| Failure-injection tests | D7 `TST-FIN-001..005` |

## 15. References

- Hohpe, G. and Woolf, B., *Enterprise Integration Patterns* (Dead Letter Channel, Invalid Message Channel, Idempotent Receiver, Claim Check, Guaranteed Delivery).
- AWS Architecture Blog, "Exponential Backoff and Jitter" (M. Brooker), and AWS Builders' Library, "Timeouts, retries, and backoff with jitter".
- Nygard, M., *Release It!*, 2nd ed. (Circuit Breaker, Bulkhead, Timeouts).
- Google SRE Book, ch. 22 "Addressing Cascading Failures" (retry budgets).
- SAP Help Portal: Operational Data Provisioning (ODP) and ODQ monitor (ODQMON); SAP Gateway OData `$metadata`; SAP JCo connection pooling.
- Apache Kafka documentation: idempotent producer, consumer pause/resume.
- AWS Glue Schema Registry: compatibility modes.
