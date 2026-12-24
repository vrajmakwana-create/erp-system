| Field | Value |
|---|---|
| Document ID | D7 |
| Title | Integration Testing Plan - SAP S/4HANA to Zetheta FinSight |
| Version | v1.0 |
| Date | Project Day 11 |
| Author | `Vinet Kakadea` (Forward Deployed Engineer, Zetheta) |
| Status | Draft for review |
| Project | 493560B - Meridian Manufacturing Ltd. |

## 1. Purpose and scope

This plan defines how the integration designed in D1 (`docs/D1_Integration_Architecture_v1.md`) is tested before each go-live wave. It covers the 12 source endpoints SRC-001..SRC-012, the 12 destination endpoints DST-001..DST-012, the requirements in D0 (`docs/D0_Requirements_v1.md`), the mappings in D3 (`mappings/MAP_All_Domains_v1.md`, `MAP-{DOMAIN}-NNN`, DQ rule IDs), the error framework in D4 (`docs/D4_Error_Handling_Retry_Framework_v1.md`, `ERR-*`, `CLS-*`, `ALR-*`), reconciliation and data-quality rules in D5 (`DQ-NNN`) and the monitoring in D6 (`ALR-NNN`, panels MON-001..MON-012).

In scope: extraction from SAP (ODP OData and RFC via JCo), Ingestion Gateway, MSK topics and schema registry, Transformation Engine, FinSight Loader, Airflow scheduling, Reconciliation Service, control and audit stores, alerting, deployment and rollback.
Out of scope: FinSight internal analytics correctness (owned by the Zetheta platform team), SAP standard functionality, Salesforce/MES/Snowflake flows.

Detailed scenarios are in `tests/` (index: [tests/README.md](../tests/README.md)). This document summarises them and holds the strategy, data, criteria and traceability.

## 2. Requirements under test

Requirements are defined in D0 (`docs/D0_Requirements_v1.md`): FR-01..FR-27 and NFR-01..NFR-26. Every one of them is traced to at least one scenario in section 9.1. Short titles used in this plan:

| ID | Short title | ID | Short title |
|---|---|---|---|
| FR-01 | Tier 1 ODP delta (GL, AP, AR, Bank) | NFR-01 | Tier 1 freshness P95 <= 45 min |
| FR-02 | Tier 2 ODP delta (ML, PO, SO, Inventory) | NFR-02 | Tier 2 freshness P95 <= 60 min |
| FR-03 | Tier 3 daily 05:00 + on demand | NFR-03 | Tier 3 by 07:00 IST |
| FR-04 | Historical load, resumable | NFR-04 | 10x 30-min delta (70,000 records) <= 10 min |
| FR-05 | Advance delta token only after durable write | NFR-05 | SAP load limits (4 parallel, 60 s, <= 40 sessions) |
| FR-06 | Change modes and reversals as separate records | NFR-06 | 5x festival spike within SLA |
| FR-07 | Company code -> tenant routing | NFR-07 | 10x capacity by scaling only |
| FR-08 | Fiscal year variant V3 mapping | NFR-08 | New company code by configuration |
| FR-09 | Carry LC/TC/GC amounts as extracted | NFR-09 | 99.5% business-hours availability |
| FR-10 | GST components preserved | NFR-10 | RPO/RTO, AZ and region loss |
| FR-11 | Hierarchy flattening | NFR-11 | Link outage tolerance (spool 24 h, Kafka 7 days) |
| FR-12 | DQ rules, quarantine, continue | NFR-12 | TLS 1.3 / mTLS in transit |
| FR-13 | Master data first; hold dependants 2 cycles | NFR-13 | KMS / LUKS at rest |
| FR-14 | Idempotency key and standard headers | NFR-14 | SAP least privilege |
| FR-15 | Batch <= 1,000 records / 5 MB, one tenant/domain | NFR-15 | Secrets management |
| FR-16 | 10 error classes, retry/breaker/DLQ (D4) | NFR-16 | Ops tool access (SSO, RBAC, audit) |
| FR-17 | Ops UI inspect/replay with audit | NFR-17 | Data residency |
| FR-18 | Lineage block on every record | NFR-18 | 8-year immutable audit retention |
| FR-19 | Batch and daily reconciliation by T+1 09:00 | NFR-19 | DPDP: minimal personal data, masking |
| FR-20 | Schema change detection, degrade one domain | NFR-20 | DAMA DQ targets |
| FR-21 | Blackout and maintenance calendar | NFR-21 | Zero unexplained breaks |
| FR-22 | Bandwidth throttling 100/300 Mbps | NFR-22 | 12-field structured logs |
| FR-23 | Webhooks + status polling | NFR-23 | W3C tracing end-to-end |
| FR-24 | "Data as of" timestamp | NFR-24 | 12 panels, alert SLAs |
| FR-25 | Feature flag per domain | NFR-25 | Blue-green, rollback <= 15 min, smoke <= 5 min |
| FR-26 | On-demand backfill without duplicates | NFR-26 | Bandwidth <= 100 Mbps business hours |
| FR-27 | Alerts and notifications per D6 | | |

## 3. Test strategy

### 3.1 Test levels

| Level | What | Where | Tools | Owner |
|---|---|---|---|---|
| L1 Unit | Pure transformation functions, mapping rules, DQ rules, backoff logic | Developer machine, CI | pytest (`tests/automation/`), coverage >= 85% on transform package | Zetheta developers |
| L2 Contract | Requests/responses vs D2 OpenAPI (FinSight and Ingestion Gateway); Avro schema compatibility | CI, DEV | Prism mock, Schemathesis, Glue Schema Registry compatibility check, Spectral lint | Zetheta developers |
| L3 Component integration | One service plus its real neighbours (e.g. Transformation + MSK + control DB) | DEV | pytest, Testcontainers (Kafka, PostgreSQL) | Zetheta developers |
| L4 System integration (E2E) | SAP S4Q -> FinSight sandbox, full chain | QAS | pytest integration suite, Postman/Newman, Airflow | FDE test lead |
| L5 Non-functional | Load, concurrency, latency, scalability, endurance | PERF | k6, SAP replay stub, Prometheus | FDE + Zetheta SRE |
| L6 Resilience | Failure injection | QAS / PERF | Toxiproxy, Chaos Mesh, AWS FIS, WireMock | FDE + Zetheta SRE |
| L7 Security | AuthN/Z, encryption, residency, DAST | QAS | OWASP ZAP, Newman, testssl.sh, AWS CLI/Config | Client InfoSec + FDE |
| L8 Reconciliation & audit | Breaks, lineage, Appendix D report | QAS | pytest, recon service, ops UI | FDE, witnessed by Internal Audit |
| L9 UAT | Finance users validate dashboards vs SAP reports | QAS | Manual scripts, SAP reports (FAGLB03, S_ALR_87013611, FBL1N/FBL5N) | Client finance key users |
| L10 Operational readiness | Deployment, rollback, runbook drills, smoke tests | QAS, then PRD (smoke only) | Argo CD, `pytest -m smoke` | FDE + client operations |

### 3.2 Principles
- Shift left: every mapping in D3 gets a unit test against `transform_reference.py` style oracles before integration tests run.
- Test as in production: same Helm charts and Argo CD apps in every environment; only values files differ.
- Each scenario has measurable pass criteria (counts, amounts to INR 0.00, latencies, times).
- No production data outside PRD. QAS/PERF use the synthetic set SYN-MER-01 (section 5); where a QAS client copy is used, personal data (vendor bank details, contact names) is scrambled with SAP TDMS-style masking before the integration reads it.
- Failure tests are run only with written approval from the system owner and never on PRD.

### 3.3 Automation approach
- CI (GitHub Actions, self-hosted runner in `mer-int-dev` VPC): L1-L3 on every pull request; L4 nightly on QAS at 20:00 IST (outside batch window).
- Newman collections from `api/postman/` (D2) run in CI for contract and negative security tests.
- k6 scripts (`tests/automation/k6_load_test.js`) run on demand in PERF; results pushed to Prometheus remote-write and kept as Grafana snapshots.
- Chaos experiments stored as YAML in `tests/chaos/` (implementation phase) and run by a manual GitHub workflow requiring approval.
- Evidence (JUnit XML, Grafana snapshots, recon reports) archived to `s3://mer-int-audit-aps1/qa/test-evidence/` for Internal Audit.

## 4. Test environments

| Env | SAP | AWS account / namespace | FinSight tenant | Purpose | Data |
|---|---|---|---|---|---|
| DEV | S4D client 100 | `mer-int-dev` / `integration` | `TNT-MER-MC01-SBX` (shared, low quota) | L1-L3, developer E2E | SYN-MER-01 small (1% volume) |
| QAS | S4Q client 300 | `mer-int-qa` / `integration` | `TNT-MER-MC01-SBX`, `-MC02-SBX`, `-MC03-SBX` | L4, L6, L7, L8, L9, L10 rehearsal | SYN-MER-01 full functional set + day profile |
| PERF (PRD-like) | S4Q client 300 (SAP-touching runs, Basis-approved slots) + SAP replay stub | `mer-int-qa` / `integration-perf`, node groups and MSK sized as PRD | SBX tenants (bounded runs) + FinSight mock (Prism + WireMock with 600 req/min, burst 50) | L5, L6 at volume | Recorded ODP packages, 500K-5M records |
| PRD | S4P client 500 | `mer-int-prod` / `integration` | `TNT-MER-MC01..03` | Smoke tests and hypercare checks only | Real data |

Network for QAS/PERF mirrors PRD: MPLS -> Direct Connect -> Transit Gateway, mTLS agent to Ingestion Gateway. The PERF bandwidth test (TST-NFR-007) is run over the real MPLS link in an agreed slot.

## 5. Test data requirements

### 5.1 Synthetic data set SYN-MER-01
Generated by a seeded generator (seed 493560) that posts through SAP BAPIs/IDocs in S4Q (so SAP validations apply) and also writes the same records as recorded ODP packages to `s3://mer-int-raw-aps1/qa/replay/` for the replay stub. All amounts are fictional; all GSTINs are synthetic with valid or deliberately invalid check digits.

Master data:

| Object | Volume | Notes |
|---|---|---|
| GL accounts | 1,200 | incl. GR/IR, GST input/output accounts per tax type |
| Vendors (LFA1/LFC1) | 1,000 | 15% invalid GSTIN (150); 10% foreign (USD/EUR/JPY); 40 with Devanagari names |
| Customers (KNA1/KNC1) | 800 | 30 with Tamil or Devanagari names; 50 export customers (USD/EUR) |
| Cost centres (CSKS/CSKT) | 420 | 7-level hierarchy MCCA_STD, 30 ragged leaves |
| Profit centres (CEPC) | 60 | |
| Materials (MBEW/MARD) | 2,500 | across PL01-PL07 |
| Fixed assets (ANLA) | 900 | |
| House banks / accounts | 4 / 12 | |

Transactional "day profile" (one business day at average volume: 70,000 SAP transactions ≈ 175,000 extracted records at 2.5 records per transaction, D0 ASM-03; domain shares from D0 section 6.1):

| Domain | Transactions/day | Records/day | MC01 (51.4%) | MC02 (19.5%) | MC03 (29.1%) |
|---|---|---|---|---|---|
| GL (SRC-001) | 24,500 | 61,250 | 31,500 | 11,960 | 17,790 |
| AP (SRC-002) | 8,400 | 21,000 | 10,800 | 4,100 | 6,100 |
| AR (SRC-003) | 7,000 | 17,500 | 9,000 | 3,420 | 5,080 |
| Material ledger (SRC-006) | 5,600 | 14,000 | 7,200 | 2,730 | 4,070 |
| Purchase orders (SRC-007) | 5,600 | 14,000 | 7,200 | 2,730 | 4,070 |
| Sales orders (SRC-008) | 6,300 | 15,750 | 8,100 | 3,080 | 4,580 |
| Bank statements (SRC-010) | 2,100 | 5,250 | 2,700 | 1,020 | 1,530 |
| Inventory (SRC-012) | 8,400 | 21,000 | 10,800 | 4,100 | 6,100 |
| Fixed assets (SRC-009, daily) | 700 | 1,750 | 900 | 340 | 510 |
| Budget/actual (SRC-011, daily full) | 700 | 1,750 totals rows | 900 | 340 | 510 |
| Cost / profit centre changes (SRC-004/005) | ~25 | ~25 | | | |

Company-code split follows plant volumes in brief B8.2 (MC01 1.08M, MC02 0.41M, MC03 0.61M of 2.1M per month). Volume sets: x0.01 (DEV), x1 day profile (QAS), x5 spike and 500K single batch (PERF), 24 h at x1.5 (endurance).

### 5.2 Mandatory edge cases

| # | Edge case | Volume in SYN-MER-01 | Tests |
|---|---|---|---|
| EDG-01 | Special periods 013-016 (GJAHR 2025) | 4 documents each period, MC01 | TST-FUN-005, TST-FUN-013 |
| EDG-02 | Reversals (FB08, STBLG filled; negative postings) | 0.5% of GL documents | TST-FUN-010, TST-REC-003 |
| EDG-03 | Foreign currency USD, EUR, JPY (JPY 0 decimals) | 2% of GL, 10% of AP | TST-FUN-002 |
| EDG-04 | Missing TCURR rate for a date (stale-rate path) | 1 date for EUR | TST-FUN-002 (ERR-MAP-005) |
| EDG-05 | GST intra-state (CGST+SGST, e.g. Pune vendor 27 -> MC01 27) | 60% of GST invoices | TST-FUN-002, TST-FUN-011 |
| EDG-06 | GST inter-state (IGST, e.g. Gujarat vendor 24 -> MC01 27) | 40% of GST invoices; 1% with Cess | TST-FUN-002 |
| EDG-07 | Invalid GSTIN | 15% of vendors (150) | TST-FUN-011 |
| EDG-08 | Orphan cost centre reference (exists in SAP, not yet in FinSight) | 12 + 3 GL lines | TST-REC-002 |
| EDG-09 | Devanagari / Tamil text (NAME1, SGTXT, KTEXT) | 70 masters, 500 line texts | TST-FUN-003, TST-FUN-006 |
| EDG-10 | BELNR with leading zeros; all-zero edge | all documents (10-digit) | TST-FUN-001, unit tests |
| EDG-11 | SAP initial dates `00000000`, leap day `20240229` | 1% of AP/AR (clearing date) | unit tests |
| EDG-12 | Malformed records (bypassing SAP) | 10 per 100 in fault batch | TST-FIN-004 |
| EDG-13 | Large amounts (13 integer digits) and zero-amount lines | 20 lines | TST-FUN-010 |
| EDG-14 | Cleared vs open items (AUGDT/AUGBL) | 50% of AP/AR | TST-FUN-002, TST-FUN-007 |
| EDG-15 | Ragged 7-level hierarchy | 30 leaves | TST-FUN-006 |
| EDG-16 | Plan without actuals and actuals without plan | 2 cost centres | TST-FUN-009 |

### 5.3 Data management
- Refresh: QAS data reset by re-running the generator into a new fiscal-year-period range; FinSight SBX tenants purged via platform admin API before each full E2E cycle (requested from Marcus Wei, see D9c).
- Expected results are generated by the same seeded generator (golden files) so pass criteria are exact.
- Test data never contains real GSTINs, bank accounts or personal data.

## 6. Entry and exit criteria

| Level | Entry criteria | Exit criteria |
|---|---|---|
| L1-L3 | Code merged to `develop`; D3 mapping version tagged | 100% unit tests pass; coverage >= 85% transform package; 0 Spectral errors on OpenAPI; schema compatibility checks pass |
| L4 System | DEV exit met; QAS deployed by Argo CD; ODP subscriptions active in S4Q; SBX tenants and scopes provisioned; SYN-MER-01 loaded | All P1 functional scenarios pass; no open S1/S2 defects; S3 defects have workaround |
| L5 Non-functional | L4 exit met; PERF sized as PRD; Basis slot booked | TST-NFR-001..008 pass criteria met; capacity report signed by Zetheta SRE |
| L6 Resilience | L4 exit met; chaos approvals | TST-FIN-001..010 pass; no data loss observed in any run |
| L7 Security | L4 exit met; InfoSec approval for scans | TST-SEC-001..004 pass; 0 High/Medium open findings |
| L8 Recon & audit | L4 exit met | TST-REC-001..003 pass, witnessed and signed by Internal Audit (Dr. Sanjay Kulkarni or delegate) |
| L9 UAT | L4-L8 exit met | Finance sign-off (CFO office) on GL/AP/AR dashboards; Operations sign-off (Fatima Al-Hassan) on budget vs actual and material ledger |
| Go-live (per wave) | All above for the wave's domains; D8 rollback rehearsal (TST-NFR-008) passed | CAB approval; go/no-go checklist in D8 signed |

Suspension: stop a test cycle if an S1 defect blocks > 30% of scenarios, if SAP QAS is unavailable > 4 h, or if any test shows data loss. Resume after fix is deployed and TST-FUN-001 + TST-FUN-010 re-pass.

## 7. Defect severity

| Severity | Definition | Example | Fix target | Go-live rule |
|---|---|---|---|---|
| S1 Critical | Data loss, wrong financial amounts in target, security breach, SAP production impact | Duplicate journal entries; RFC pool > 40 | Fix within 1 business day | Blocks go-live |
| S2 High | Core flow fails without workaround; SLA breached; recon cannot run | Tier 1 freshness > 45 min at average load | 3 business days | Blocks go-live |
| S3 Medium | Function impaired, workaround exists; non-critical domain | Hierarchy text missing for 1 language | Next sprint | Allowed with documented workaround and CAB acceptance |
| S4 Low | Cosmetic, docs, log wording | Wrong label on Grafana panel | Backlog | Allowed |

Defects are logged in Jira project `MERINT` with scenario ID, correlation ID and batch ID. Severity disputes are decided by the Zetheta Integration Lead with the client test manager.

## 8. Scenario catalogue

38 scenarios: the 25 mandatory from Appendix G plus 13 additional. Appendix G uses prefixes `TST-FNC` and `TST-FLR`; this repository uses the baseline prefixes `TST-FUN` and `TST-FIN` with the same numbers. Every scenario uses the standard format: ID, title, objective, requirements traced, error codes, priority, preconditions, test data, steps, expected result with measurable pass criteria, automation approach.

| ID | Appendix G | Title | Requirements (D0) | Priority | Tool | File |
|---|---|---|---|---|---|---|
| TST-FUN-001 | TST-FNC-001 | Happy path GL extraction | FR-01, FR-05, FR-08, FR-14, FR-18, FR-19, FR-23, FR-24, NFR-01, NFR-22, NFR-23 | P1 | pytest | [TST_Functional](../tests/TST_Functional.md) |
| TST-FUN-002 | TST-FNC-002 | AP open items multi-currency | FR-01, FR-09, FR-10, NFR-20 | P1 | pytest | [TST_Functional](../tests/TST_Functional.md) |
| TST-FUN-003 | TST-FNC-003 | Master data delta sync | FR-03, FR-26, NFR-03 | P1 | pytest + Airflow | [TST_Functional](../tests/TST_Functional.md) |
| TST-FUN-004 | TST-FNC-004 | Multi-company-code batch | FR-07, FR-15, NFR-08 | P1 | pytest | [TST_Functional](../tests/TST_Functional.md) |
| TST-FUN-005 | TST-FNC-005 | Fiscal period mapping | FR-08 | P1 | pytest | [TST_Functional](../tests/TST_Functional.md) |
| TST-FUN-006 | TST-FNC-006 | 7-level hierarchy flatten | FR-11 | P1 | pytest | [TST_Functional](../tests/TST_Functional.md) |
| TST-FUN-007 | TST-FNC-007 | P2P flow tracing | FR-01, FR-02, FR-06 | P2 | pytest | [TST_Functional](../tests/TST_Functional.md) |
| TST-FUN-008 | TST-FNC-008 | Bank statement load | FR-01, FR-23 | P1 | pytest | [TST_Functional](../tests/TST_Functional.md) |
| TST-FUN-009 | TST-FNC-009 | Budget vs actual variance | FR-03, NFR-20 | P2 | pytest | [TST_Functional](../tests/TST_Functional.md) |
| TST-FUN-010 | TST-FNC-010 | End-of-day full reconciliation | FR-06, FR-19, NFR-01, NFR-02, NFR-03, NFR-20, NFR-21 | P1 | Airflow + pytest | [TST_Functional](../tests/TST_Functional.md) |
| TST-NFR-001 | TST-NFR-001 | Peak load 500K GL entries | NFR-04, NFR-07, FR-15 | P1 | replay stub + k6 | [TST_NonFunctional](../tests/TST_NonFunctional.md) |
| TST-NFR-002 | TST-NFR-002 | All 12 extractions concurrently | NFR-05, FR-01, FR-02, FR-03 | P1 | Airflow + Prometheus | [TST_NonFunctional](../tests/TST_NonFunctional.md) |
| TST-NFR-003 | TST-NFR-003 | 500 concurrent FinSight requests | FR-15, NFR-04 | P1 | k6 | [TST_NonFunctional](../tests/TST_NonFunctional.md) |
| TST-NFR-004 | TST-NFR-004 | Scalability 1K -> 100K | NFR-07, NFR-04 | P2 | replay stub | [TST_NonFunctional](../tests/TST_NonFunctional.md) |
| TST-NFR-005 | TST-NFR-005 | 24-hour endurance | NFR-09, NFR-05, NFR-01, FR-21 | P1 | replay stub + S4Q trickle | [TST_NonFunctional](../tests/TST_NonFunctional.md) |
| TST-FIN-001 | TST-FLR-001 | SAP connection failure mid-batch | FR-05, FR-16, NFR-05, NFR-10 | P1 | Toxiproxy | [TST_FailureInjection](../tests/TST_FailureInjection.md) |
| TST-FIN-002 | TST-FLR-002 | FinSight HTTP 429 | FR-16, FR-15 | P1 | WireMock | [TST_FailureInjection](../tests/TST_FailureInjection.md) |
| TST-FIN-003 | TST-FLR-003 | Kafka broker failure (1 of 3) | NFR-10, NFR-11, FR-05 | P1 | MSK reboot-broker | [TST_FailureInjection](../tests/TST_FailureInjection.md) |
| TST-FIN-004 | TST-FLR-004 | 10 malformed in batch of 100 | FR-12, FR-16, FR-17 | P1 | pytest producer | [TST_FailureInjection](../tests/TST_FailureInjection.md) |
| TST-FIN-005 | TST-FLR-005 | 5-minute network partition | NFR-11, NFR-01, FR-16 | P1 | Chaos Mesh | [TST_FailureInjection](../tests/TST_FailureInjection.md) |
| TST-SEC-001 | TST-SEC-001 | Token expiry during run | FR-16, NFR-15 | P1 | pytest + WireMock | [TST_Security](../tests/TST_Security.md) |
| TST-SEC-002 | TST-SEC-002 | Invalid/expired/missing tokens, unauthorised access | NFR-12, NFR-14, NFR-16, FR-16 | P1 | Newman + OWASP ZAP | [TST_Security](../tests/TST_Security.md) |
| TST-SEC-003 | TST-SEC-003 | Encryption verification | NFR-12, NFR-13, NFR-19 | P1 | testssl.sh + AWS CLI | [TST_Security](../tests/TST_Security.md) |
| TST-REC-001 | TST-REC-001 | Deliberate INR 1.50 discrepancy | FR-19, FR-27, NFR-21, NFR-24 | P1 | pytest | [TST_Reconciliation](../tests/TST_Reconciliation.md) |
| TST-REC-002 | TST-REC-002 | Orphan cost centre | FR-12, FR-13, FR-19 | P1 | pytest | [TST_Reconciliation](../tests/TST_Reconciliation.md) |
| TST-FUN-011 | - | 15% invalid GSTIN quarantine (Case Study 3) | FR-12, FR-10, NFR-19 | P1 | pytest | [TST_Additional](../tests/TST_Additional.md) |
| TST-FUN-012 | - | DLQ inspect, fix, replay | FR-17, FR-14 | P1 | pytest | [TST_Additional](../tests/TST_Additional.md) |
| TST-FUN-013 | - | Historical initial load | FR-04, NFR-05, NFR-26 | P1 | Airflow + pytest | [TST_Additional](../tests/TST_Additional.md) |
| TST-NFR-006 | - | 5x festival spike (Case Study 1) | NFR-06, NFR-07, NFR-01, NFR-02, FR-27 | P1 | k6 + replay stub | [TST_Additional](../tests/TST_Additional.md) |
| TST-NFR-007 | - | Batch window / maintenance / bandwidth guard | FR-21, FR-22, NFR-05, NFR-26 | P1 | pytest | [TST_Additional](../tests/TST_Additional.md) |
| TST-NFR-008 | - | Rollback rehearsal < 15 min | NFR-25, FR-25 | P1 | Argo CD script | [TST_Additional](../tests/TST_Additional.md) |
| TST-FIN-006 | - | I_JournalEntry schema change (Case Study 4) | FR-20, FR-25, FR-16 | P1 | pytest + test transport | [TST_Additional](../tests/TST_Additional.md) |
| TST-FIN-007 | - | FinSight maintenance / TENANT_LOCKED / 5xx | FR-21, FR-23, FR-16, NFR-11 | P1 | WireMock | [TST_Additional](../tests/TST_Additional.md) |
| TST-FIN-008 | - | RFC pool exhaustion / empty or locked delta | NFR-05, FR-05, FR-16 | P1 | pytest + SAP load tool | [TST_Additional](../tests/TST_Additional.md) |
| TST-FIN-009 | - | Duplicate delivery / concurrent modification | FR-14, FR-16, FR-26 | P1 | Chaos Mesh + pytest | [TST_Additional](../tests/TST_Additional.md) |
| TST-FIN-010 | - | Infrastructure faults | NFR-09, NFR-10, NFR-11 | P2 | Chaos Mesh, AWS CLI | [TST_Additional](../tests/TST_Additional.md) |
| TST-SEC-004 | - | Data residency | NFR-17 | P1 | AWS CLI | [TST_Additional](../tests/TST_Additional.md) |
| TST-REC-003 | - | End-to-end audit lineage | FR-18, FR-17, NFR-18 | P1 | Ops Console + pytest | [TST_Additional](../tests/TST_Additional.md) |

Runnable automation: `tests/automation/test_transformations.py` (79 pytest cases, all passing on Project Day 11) against `tests/automation/transform_reference.py`, and `tests/automation/k6_load_test.js` for DST-001.

## 9. Traceability matrix

### 9.1 Requirements -> tests (all 27 FR and 26 NFR of D0)

| Req | Tests | Req | Tests |
|---|---|---|---|
| FR-01 | TST-FUN-001, -002, -007, -008, TST-NFR-002 | NFR-01 | TST-FUN-001, TST-FUN-010, TST-NFR-005, TST-NFR-006, TST-FIN-005 |
| FR-02 | TST-FUN-007, TST-NFR-002 | NFR-02 | TST-FUN-010, TST-NFR-006 |
| FR-03 | TST-FUN-003, TST-FUN-009, TST-NFR-002 | NFR-03 | TST-FUN-003, TST-FUN-010 |
| FR-04 | TST-FUN-013 | NFR-04 | TST-NFR-001, TST-NFR-003, TST-NFR-004 |
| FR-05 | TST-FUN-001, TST-FIN-001, TST-FIN-003, TST-FIN-008 | NFR-05 | TST-NFR-002, TST-NFR-005, TST-NFR-007, TST-FIN-001, TST-FIN-008, TST-FUN-013 |
| FR-06 | TST-FUN-007, TST-FUN-010 | NFR-06 | TST-NFR-006 |
| FR-07 | TST-FUN-004 | NFR-07 | TST-NFR-001, TST-NFR-004, TST-NFR-006 |
| FR-08 | TST-FUN-005, TST-FUN-001 | NFR-08 | TST-FUN-004 (config-only tenant add) |
| FR-09 | TST-FUN-002 | NFR-09 | TST-NFR-005, TST-FIN-010 |
| FR-10 | TST-FUN-002, TST-FUN-011 | NFR-10 | TST-FIN-001, TST-FIN-003, TST-FIN-010; region failover drill in D8 section 11 |
| FR-11 | TST-FUN-006 | NFR-11 | TST-FIN-005, TST-FIN-007, TST-FIN-010 |
| FR-12 | TST-FUN-011, TST-FIN-004, TST-REC-002 | NFR-12 | TST-SEC-002, TST-SEC-003 |
| FR-13 | TST-REC-002 | NFR-13 | TST-SEC-003 |
| FR-14 | TST-FUN-001, TST-FUN-012, TST-FIN-009 | NFR-14 | TST-SEC-002 |
| FR-15 | TST-FUN-004, TST-NFR-001, TST-NFR-003, TST-FIN-002 | NFR-15 | TST-SEC-001 |
| FR-16 | TST-FIN-001..010, TST-SEC-001, TST-SEC-002 | NFR-16 | TST-SEC-002 |
| FR-17 | TST-FUN-012, TST-FIN-004, TST-REC-003 | NFR-17 | TST-SEC-004 |
| FR-18 | TST-FUN-001, TST-REC-003 | NFR-18 | TST-REC-003, TST-SEC-003 |
| FR-19 | TST-FUN-001, TST-FUN-010, TST-REC-001, TST-REC-002 | NFR-19 | TST-SEC-003, TST-FUN-011 |
| FR-20 | TST-FIN-006 | NFR-20 | TST-FUN-002, TST-FUN-009, TST-FUN-010 |
| FR-21 | TST-NFR-005, TST-NFR-007, TST-FIN-007 | NFR-21 | TST-FUN-010, TST-REC-001 |
| FR-22 | TST-NFR-007 | NFR-22 | TST-FUN-001 |
| FR-23 | TST-FUN-001, TST-FUN-008, TST-FIN-007 | NFR-23 | TST-FUN-001 |
| FR-24 | TST-FUN-001 | NFR-24 | TST-REC-001, TST-FIN-001, TST-FIN-006 |
| FR-25 | TST-NFR-008, TST-FIN-006 | NFR-25 | TST-NFR-008 |
| FR-26 | TST-FUN-003, TST-FIN-009 | NFR-26 | TST-NFR-007, TST-FUN-013 |
| FR-27 | TST-REC-001, TST-NFR-006 | | |

### 9.2 Error codes -> tests

All 20 Appendix J codes (bold) and the D4 extensions are covered.

| Code | Tests | Code | Tests |
|---|---|---|---|
| **ERR-EXT-001** | TST-FIN-001 | **ERR-LOAD-001** | TST-FIN-002, TST-NFR-003 |
| **ERR-EXT-002** | TST-FIN-008 (TST-NFR-002 negative) | **ERR-LOAD-002** | TST-FIN-007 |
| **ERR-EXT-003** | TST-FIN-006 | **ERR-LOAD-003** | TST-FUN-012 |
| **ERR-EXT-004** | TST-FIN-008 | **ERR-LOAD-004** | TST-FIN-009 |
| ERR-EXT-005, -006, -010 | TST-FIN-001 | **ERR-LOAD-005** | TST-SEC-001 |
| ERR-EXT-007 | TST-SEC-002 | ERR-LOAD-006, -007 | TST-SEC-002 |
| ERR-EXT-008, -011 | TST-FIN-008 | ERR-LOAD-008, -015, -016, -019, -020 | TST-FIN-007 |
| ERR-EXT-009 | TST-FIN-006 | ERR-LOAD-009, -010, -011 | TST-FIN-004 |
| **ERR-MAP-001** | TST-FIN-004 | ERR-LOAD-012, -014 | TST-REC-002 |
| **ERR-MAP-002** | TST-FIN-004, TST-FUN-012 | ERR-LOAD-013 | TST-FIN-009 |
| **ERR-MAP-003** | TST-REC-002, TST-FIN-004 | ERR-LOAD-017 | TST-FIN-005 |
| **ERR-MAP-004** | TST-FIN-004 | ERR-LOAD-018 | TST-NFR-001 |
| **ERR-MAP-005** | TST-FUN-002 | ERR-LOAD-021, -022 | TST-SEC-001 |
| **ERR-MAP-006** | TST-FIN-004 | **ERR-RECON-001** | TST-REC-001, TST-FIN-005 |
| ERR-MAP-007 | TST-FIN-006 | **ERR-RECON-002** | TST-REC-001 |
| ERR-MAP-008 | TST-FUN-004 | **ERR-RECON-003** | TST-REC-002 |
| ERR-MAP-009, -010, -011, -014 | TST-FIN-004 | ERR-RECON-004, -005 | TST-REC-001 |
| ERR-MAP-012 | TST-FUN-005 | ERR-RECON-006 | TST-FIN-005 |
| ERR-MAP-013 | TST-REC-002 | **ERR-SYS-001** | TST-FIN-003 |
| ERR-MAP-015 | TST-FUN-002 | **ERR-SYS-002** | TST-FIN-010 |
| ERR-MAP-016 | TST-FUN-011 | ERR-SYS-003, -004, -005, -007, -008 | TST-FIN-010 |
| ERR-MAP-017 | TST-FUN-006 | ERR-SYS-006 | TST-SEC-001 |
| ERR-MAP-022 | TST-FUN-008 | ERR-SYS-009 | TST-FIN-003 |
| ERR-MAP-018, -019, -020, -021, -023 | L2 component tests per mapping row (D3 test vectors) | ERR-RECON-007, -009 | TST-FUN-010 (must not occur) |
| | | ERR-RECON-008 | L2 component test of the monthly trial balance job |

### 9.3 Error classes and FinSight error codes -> tests

| Error class | Tests |
|---|---|
| CLS-TRN-01 Network/timeout | TST-FIN-001, TST-FIN-005 |
| CLS-TRN-02 Rate limited | TST-FIN-002, TST-FIN-008, TST-NFR-003 |
| CLS-TRN-03 Service unavailable/maintenance | TST-FIN-007, TST-FIN-001 (SAP 503) |
| CLS-TRN-04 Concurrency/lock | TST-FIN-009, TST-FIN-008 |
| CLS-PRM-01 Authentication/authorisation | TST-SEC-001, TST-SEC-002 |
| CLS-PRM-02 Schema/contract | TST-FIN-006, TST-FIN-004 |
| CLS-PRM-03 Tenant/config | TST-FIN-007, TST-FUN-004, TST-FIN-008 |
| CLS-DQ-01 Validation | TST-FIN-004, TST-FUN-011, TST-FUN-002 |
| CLS-DQ-02 Referential integrity | TST-REC-002, TST-FIN-004, TST-FIN-009 |
| CLS-SYS-01 Infrastructure | TST-FIN-003, TST-FIN-010, TST-FIN-007 |

| FinSight code (Appendix B) | D4 code | Tests |
|---|---|---|
| 400 INVALID_REQUEST / INVALID_DATE_FORMAT / INVALID_CURRENCY_CODE | ERR-LOAD-009 / -010 / -011 | TST-FIN-004 |
| 401 TOKEN_EXPIRED | ERR-LOAD-005 | TST-SEC-001 |
| 401 INVALID_TOKEN, 403 INSUFFICIENT_SCOPE | ERR-LOAD-006, -007 | TST-SEC-002 |
| 403 TENANT_LOCKED | ERR-LOAD-008 | TST-FIN-007 |
| 404 RESOURCE_NOT_FOUND, 422 REFERENTIAL_INTEGRITY | ERR-LOAD-012, -014 | TST-REC-002 |
| 409 DUPLICATE_ENTRY, 409 CONCURRENT_MODIFICATION | ERR-LOAD-004, -013 | TST-FIN-009 |
| 422 BUSINESS_RULE_VIOLATION | ERR-LOAD-003 | TST-FUN-012 |
| 429 RATE_LIMITED | ERR-LOAD-001 | TST-FIN-002 |
| 500 INTERNAL_ERROR, 503 SERVICE_UNAVAILABLE, 504 GATEWAY_TIMEOUT | ERR-LOAD-015, -002, -016 | TST-FIN-007 |

### 9.4 Constraints, monitoring panels and alerts -> tests

| B8.3 constraint | Tests | Panel (Appendix F) | Verified in |
|---|---|---|---|
| Batch window 01:00-04:30 | TST-NFR-007, TST-NFR-005 | MON-001 Pipeline Health | TST-FUN-010, TST-FIN-006 |
| RFC pool 50 (we use 40) | TST-NFR-002, TST-FIN-008 | MON-002 Throughput | TST-NFR-004 |
| ODP once / 30 min | TST-NFR-007 | MON-003 Latency | TST-NFR-003 |
| Bandwidth <= 25% | TST-NFR-007, TST-FUN-013 | MON-004 Error Rate | TST-FIN-004 |
| SAP maintenance 2nd/4th Sat | TST-NFR-007 | MON-005 DLQ Depth | TST-FUN-012 |
| FinSight maintenance 1st Sun | TST-FIN-007 | MON-006 Reconciliation Status | TST-REC-001 |
| RBI data residency | TST-SEC-004 | MON-007 SAP System Health | TST-FIN-008, TST-NFR-002 |
| Audit lineage | TST-REC-003, TST-FUN-001 | MON-008 FinSight API Health | TST-FIN-002 |
| GST preservation | TST-FUN-002, TST-FUN-011 | MON-009 Data Freshness | TST-FIN-005, TST-FIN-006 |
| | | MON-010 Resource Utilisation | TST-NFR-001 |
| | | MON-011 Kafka Consumer Lag | TST-NFR-006 |
| | | MON-012 Circuit Breaker Status | TST-FIN-001 |

Alerts referenced by tests (IDs from D4, definitions in D6): ALR-002, ALR-003, ALR-004, ALR-005, ALR-006, ALR-009, ALR-012, ALR-013, ALR-014, ALR-015, ALR-016, ALR-017, ALR-018, ALR-021, ALR-022, ALR-024, ALR-025, ALR-027, ALR-028, ALR-029, ALR-030, ALR-031. Each alert fired during a test must reach the channel defined in D4 section 9 within its SLA; the result is recorded in the test evidence.

## 10. Schedule and roles

### 10.1 Execution schedule (implementation phase; T0 = build complete)

| Week | Activity | Environment | Exit gate |
|---|---|---|---|
| T0+1 | L1-L3 complete, contract tests, SYN-MER-01 generation | DEV | L1-L3 exit |
| T0+2 | L4 functional TST-FUN-001..013 (Wave 1 domains GL/AP/AR first) | QAS | Wave 1 functional pass |
| T0+3 | L6 failure injection TST-FIN-001..010; L8 TST-REC-001..003 witnessed by Internal Audit | QAS | Resilience + recon pass |
| T0+4 | L5 TST-NFR-001..007 (incl. 24 h endurance Tue 09:00 - Wed 09:00); L7 TST-SEC-001..004 | PERF, QAS | Capacity + security sign-off |
| T0+5 | L9 UAT (finance, operations); L10 TST-NFR-008 rollback rehearsal | QAS | UAT sign-off, CAB submission for Wave 1 |
| T0+6 | Wave 1 go-live (MC01 GL/AP/AR) + PRD smoke tests; regression for Wave 2 | PRD, QAS | D8 post-deployment checks |
| T0+8 / T0+10 | Wave 2 and Wave 3: rerun L4 for new domains/company codes, TST-NFR-006 and TST-FUN-010 regression | QAS, PERF | Wave go/no-go |

### 10.2 Roles (RACI: R responsible, A accountable, C consulted, I informed)

| Activity | FDE (test lead) | Zetheta Integration Lead | Zetheta SRE | Priya Deshmukh (SAP Basis) | Client FI/CO consultant | Marcus Wei (Platform) | Client InfoSec (under Rajesh) | Dr. Sanjay Kulkarni (Audit) | Finance / Fatima Al-Hassan |
|---|---|---|---|---|---|---|---|---|---|
| Test plan and data | R | A | C | C | C | C | I | I | I |
| SAP test postings, ODP, transports in S4Q | C | I | I | R/A | R | - | - | - | - |
| Functional E2E | R | A | C | C | C | C | - | I | I |
| Performance and failure injection | R | A | R | C (slots, SAP monitoring) | - | C (sandbox capacity) | I | - | - |
| Security tests | R | A | C | C | - | C | R/A for approval | I | - |
| Reconciliation and audit witness | R | A | - | - | C | - | - | R (witness, sign-off) | I |
| UAT | C | A | - | - | C | - | - | I | R |
| Rollback rehearsal | R | A | R | C | - | I | I | I | - |

## 11. Reporting and metrics
- Daily test status in the Teams channel `#mer-int-testing` (executed / passed / failed / blocked per category, open defects by severity).
- Weekly summary to Rajesh Venkataraman and Zetheta Integration Lead; CFO receives only go/no-go readiness in business terms (D9 communication plan).
- Metrics: pass rate per category, defect density per domain, mean time to detect injected faults, recon break count, freshness P95 per tier.

## 12. Test risks

| Risk | Impact | Mitigation |
|---|---|---|
| S4Q cannot hold PRD-scale volume | NFR tests not representative | Replay stub for volume; S4Q for SAP-impact measurements at 1x-2x |
| FinSight sandbox quotas lower than PRD | Latency/throughput understated | Mock calibrated with sandbox latency; bounded sandbox run agreed with Marcus Wei |
| Basis slots for SAP-heavy tests limited | Schedule slip | Book slots in T0+3 and T0+4 in advance; run outside 01:00-04:30 |
| Synthetic data misses real-world anomalies | Defects found in hypercare | Profile anonymised PRD statistics (counts, value distributions, text scripts) with client approval and tune generator |

## 13. References
- Project brief 493560B: Appendix G (test scenarios), Appendix B (FinSight error codes), Appendix J (error code registry), Appendix D (reconciliation report), B8.3 constraints.
- D1 `docs/D1_Integration_Architecture_v1.md`, D2 API specification (`api/`), D3 mappings (`mappings/`), D4 error handling, D5 reconciliation and DQ rules, D6 monitoring (`monitoring/`), D8 `runbooks/D8_Deployment_Runbook_v1.md`.
- ISTQB Foundation Level Syllabus v4.0 (test levels, entry/exit criteria).
- Google SRE Book, ch. 17 "Testing for Reliability".
- Principles of Chaos Engineering (principlesofchaos.org); Chaos Mesh and Toxiproxy documentation.
- k6 documentation (Grafana Labs); OWASP ZAP and OWASP API Security Top 10 (2023).
- GSTIN structure: CBIC/GSTN published format (15 characters, check digit).
