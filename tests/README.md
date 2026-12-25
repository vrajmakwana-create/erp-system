| Field | Value |
|---|---|
| Document ID | D7-TST-IDX |
| Title | Test Scenario Index and Automation Guide |
| Version | v1.0 |
| Date | Project Day 11 |
| Author | `Vinet Kakadea` |
| Status | Draft for review |

Requirement IDs come from D0, error/alert IDs from D4, mapping/DQ IDs from D3. The test strategy, test data, traceability matrix and schedule are in [D7 Integration Testing Plan](../docs/D7_Integration_Testing_Plan_v1.md). This folder holds the detailed scenarios and runnable automation.

## Files

| File | Contents | Scenarios |
|---|---|---|
| [TST_Functional.md](TST_Functional.md) | Functional (Appendix G TST-FNC-001..010) | TST-FUN-001..010 |
| [TST_NonFunctional.md](TST_NonFunctional.md) | Performance, concurrency, latency, scalability, endurance | TST-NFR-001..005 |
| [TST_FailureInjection.md](TST_FailureInjection.md) | Failure injection (Appendix G TST-FLR-001..005) | TST-FIN-001..005 |
| [TST_Security.md](TST_Security.md) | Token expiry, unauthorised access, encryption | TST-SEC-001..003 |
| [TST_Reconciliation.md](TST_Reconciliation.md) | INR 1.50 break, orphan cost centre | TST-REC-001..002 |
| [TST_Additional.md](TST_Additional.md) | Case-study and constraint scenarios beyond the mandatory 25 | TST-FUN-011..013, TST-NFR-006..008, TST-FIN-006..010, TST-SEC-004, TST-REC-003 |
| [automation/](automation/) | pytest reference transformations, k6 load sketch | see below |

Totals: 25 mandatory + 13 additional = **38 scenarios**.

## Scenario index

| ID | Title | Priority | Primary tool |
|---|---|---|---|
| TST-FUN-001 | Happy path GL extraction | P1 | pytest |
| TST-FUN-002 | AP open items multi-currency | P1 | pytest |
| TST-FUN-003 | Master data delta sync | P1 | pytest + Airflow |
| TST-FUN-004 | Multi-company-code batch / tenant routing | P1 | pytest |
| TST-FUN-005 | Fiscal period mapping 001-016 | P1 | pytest (unit + integration) |
| TST-FUN-006 | 7-level hierarchy flatten | P1 | pytest |
| TST-FUN-007 | P2P flow tracing | P2 | pytest |
| TST-FUN-008 | Bank statement load | P1 | pytest |
| TST-FUN-009 | Budget vs actual variance | P2 | pytest |
| TST-FUN-010 | End-of-day full reconciliation | P1 | Airflow + pytest |
| TST-NFR-001 | Peak load 500K GL entries | P1 | Replay stub + k6 |
| TST-NFR-002 | 12 extractions concurrently | P1 | Airflow + Prometheus |
| TST-NFR-003 | 500 concurrent FinSight requests | P1 | k6 |
| TST-NFR-004 | Scalability 1K-100K | P2 | Replay stub + Prometheus |
| TST-NFR-005 | 24-hour endurance | P1 | Replay stub + Prometheus |
| TST-FIN-001 | SAP connection failure mid-batch | P1 | Toxiproxy |
| TST-FIN-002 | FinSight HTTP 429 | P1 | WireMock |
| TST-FIN-003 | Kafka broker failure 1 of 3 | P1 | MSK reboot-broker / Chaos Mesh |
| TST-FIN-004 | 10 malformed in 100 | P1 | pytest producer |
| TST-FIN-005 | 5-minute network partition | P1 | Chaos Mesh |
| TST-SEC-001 | Token expiry during run | P1 | pytest + WireMock |
| TST-SEC-002 | Invalid/expired/missing tokens | P1 | Postman/Newman + OWASP ZAP |
| TST-SEC-003 | Encryption verification | P1 | testssl.sh + AWS CLI |
| TST-REC-001 | INR 1.50 discrepancy | P1 | pytest |
| TST-REC-002 | Orphan cost centre | P1 | pytest |
| TST-FUN-011 | 15% invalid GSTIN quarantine | P1 | pytest |
| TST-FUN-012 | DLQ fix and replay | P1 | pytest (ops API) |
| TST-FUN-013 | Historical initial load | P1 | Airflow + pytest |
| TST-NFR-006 | 5x festival spike | P1 | k6 + replay stub |
| TST-NFR-007 | Batch window / maintenance / bandwidth guard | P1 | pytest |
| TST-NFR-008 | Rollback rehearsal < 15 min | P1 | Argo CD script |
| TST-FIN-006 | I_JournalEntry schema change | P1 | pytest + test transport |
| TST-FIN-007 | FinSight maintenance / TENANT_LOCKED / 5xx | P1 | WireMock |
| TST-FIN-008 | RFC pool exhaustion / empty delta | P1 | pytest + SAP load tool |
| TST-FIN-009 | Duplicate delivery / concurrent modification | P1 | Chaos Mesh + pytest |
| TST-FIN-010 | Pod crash / disk pressure | P2 | Chaos Mesh |
| TST-SEC-004 | Data residency | P1 | AWS CLI + pytest |
| TST-REC-003 | End-to-end audit lineage | P1 | ops UI + pytest |

## Running the automation

```powershell
cd tests/automation
python -m pip install -r requirements.txt
python -m pytest -v
```

| File | Purpose |
|---|---|
| `automation/finance_checks.py` | Finance checks from the test plan that the GL pipeline does not call: GSTIN format + check digit, GST supply type, debit/credit balance, implied exchange rate, DECIMAL(23,2) guard, TCURR GDATU inversion. The functions the pipeline does use (fiscal periods, document and line keys, SAP dates, rounding, backoff, idempotency key) are tested directly from `sim/common/transforms.py`. |
| `automation/test_transformations.py` | 79 pytest cases tracing to TST-FUN-001/002/005/011, TST-FIN-002/004/009, TST-REC-001. |
| `automation/k6_load_test.js` | k6 sketch for DST-001 with `peak` (TST-NFR-001), `concurrency` (TST-NFR-003) and `spike` (TST-NFR-006) scenarios. Run only against SBX tenants or the mock. |
| `automation/requirements.txt` | Python test dependencies. |
