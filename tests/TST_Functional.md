| Field | Value |
|---|---|
| Document ID | D7-TST-FUN |
| Title | Functional Test Scenarios TST-FUN-001 to TST-FUN-010 |
| Version | v1.0 |
| Date | Project Day 11 |
| Author | `Vinet Kakadea` |
| Status | Draft for review |

Parent document: [D7 Integration Testing Plan](../docs/D7_Integration_Testing_Plan_v1.md). Requirement IDs (FR-/NFR-) are those of D0 (`docs/D0_Requirements_v1.md`); error codes and alert IDs follow D4 (`docs/D4_Error_Handling_Retry_Framework_v1.md`); mapping and DQ rule IDs follow D3 (`mappings/MAP_All_Domains_v1.md`). Appendix G of the brief names these tests `TST-FNC-NNN`; this repository uses the baseline prefix `TST-FUN-NNN` with the same numbers (TST-FNC-001 = TST-FUN-001).

Default environment for this file: **QAS** (SAP S4Q client 300, AWS account `mer-int-qa`, FinSight tenants `TNT-MER-MC0x-SBX`). Priority scale: P1 = must pass for go-live, P2 = must pass or have an approved workaround, P3 = nice to have.

Common preconditions (apply to every scenario below, not repeated):
- CP-1: Helm release of all integration services healthy in EKS namespace `integration` (`kubectl -n integration get pods` all `Running`, readiness 100%).
- CP-2: ODP subscriptions for the scenario's providers exist and are active in ODQMON (subscriber `INT_FINSIGHT`, subscription type delta).
- CP-3: Synthetic data set `SYN-MER-01` (D7 section 5) loaded; master data (cost centres, profit centres, GL accounts, vendors, customers) synced to the SBX tenants.
- CP-4: Reconciliation Service and `recon_db` reachable; Grafana dashboards MON-001..MON-012 visible.
- CP-5: Correlation ID and `BATCH-*` ID of every run captured in the test log (pytest `--junitxml` attachment).

---

## TST-FUN-001 Happy path GL extraction

| Field | Value |
|---|---|
| Appendix G ID | TST-FNC-001 |
| Objective | Prove one complete GL delta cycle (SRC-001 -> `sap.raw.gl.v1` -> `finsight.ready.gl.v1` -> DST-001) loads every line exactly once with matching checksums and full lineage. |
| Requirements | FR-01, FR-05, FR-08, FR-14, FR-18, FR-19, FR-23, FR-24, NFR-01, NFR-22, NFR-23 |
| Mappings / rules | MAP-GL-001 (document key), MAP-GL-013 (line key), MAP-GL-011/016 (period), DQ-001, DQ-029; recon count + debit/credit checksum (D5) |
| Priority | P1 |
| Preconditions | CP-1..CP-5. ODP provider for `I_JournalEntryItem` initialised (delta init done) so only new postings are returned. |
| Test data | 100 GL line items = 40 documents in MC01 (FB50/BAPI_ACC_DOCUMENT_POST via pyrfc), posting date in period 001 of GJAHR 2025, mix of 2-line and 4-line documents, total debit = total credit = INR 1,23,45,678.90. Two documents have BELNR with leading zeros (`0100000123`). |
| Automation | pytest (`tests/automation/test_transformations.py` for key/period oracle) + pytest integration suite `it_gl_happy_path.py` (pyrfc posting, kcat count, FinSight batch status GET, recon_db query). Run in Airflow-triggered CI job on QAS. |

**Steps**
1. Post the 40 documents in S4Q; record BELNR list from BAPI return.
2. Trigger the ODP delta manually: `airflow dags trigger odp_delta_gl --conf '{"companyCode":"MC01"}'` (outside the 30-minute schedule tick, respecting the 30-minute provider guard).
3. Count messages on `sap.raw.gl.v1` and `finsight.ready.gl.v1` for the run's `X-Batch-ID` (kcat with header filter).
4. Poll `GET /tenants/TNT-MER-MC01-SBX/batches/{batchId}` until `status=COMPLETED`.
5. Run `airflow dags trigger recon_batch --conf '{"batchId":"<id>"}'` and read the result from `recon_db.recon_result`.
6. For 5 random lines, follow lineage: SAP document -> Kafka offset -> FinSight record ID.

**Expected result / pass criteria**
- Raw topic = 100 messages, ready topic = 100 messages, FinSight `recordsAccepted` = 100, `recordsRejected` = 0, DLQ = 0.
- Target debit sum = target credit sum = source HSL sums (variance INR 0.00). Recon status `RECONCILED`.
- Document keys follow MAP-GL-001, e.g. `MC01-2025-100000123`; line keys follow MAP-GL-013, e.g. `MC01-2025-100000123-001`.
- Every record has all 8 lineage fields non-null.
- Delta token in `integration_control.delta_tokens` advanced only after all packages were acknowledged by Kafka (FR-05).
- Every log line of the run has the 12 mandatory fields; one Jaeger trace links extraction -> load for a sampled record (`traceparent` propagated).
- FinSight "data as of" timestamp for GL/MC01 updated to the extraction time of this batch (FR-24).
- Posting-to-visible time for the batch <= 45 minutes (measured from BKPF CPUDT/CPUTM to FinSight `acceptedAt`).

---

## TST-FUN-002 AP open items, multi-currency

| Field | Value |
|---|---|
| Appendix G ID | TST-FNC-002 |
| Objective | Verify AP open items in INR, USD, EUR (and one JPY edge case) carry LC/TC/GC amounts correctly, ageing buckets are right and vendor master enrichment is complete. |
| Requirements | FR-01, FR-09, FR-10, NFR-20 |
| Mappings / rules | MAP-AP-004 (GSTIN), MAP-AP-009 (ageing), MAP-AP-010/011 (amounts), MAP-AP-012 (GST) |
| Error codes | ERR-MAP-005 (missing rate -> nearest earlier rate, else nearest later, + `fx.isStaleRate=true`, ALR-031 P4), ERR-MAP-015 (GST components inconsistent) |
| Priority | P1 |
| Preconditions | TCURR rate type M loaded in S4Q for USD/INR, EUR/INR, JPY/INR for the posting dates; one date deliberately has no EUR rate. Vendors exist in LFA1/LFC1 with GSTIN in STCD3 (Indian tax number field per client config). |
| Test data | 50 AP vendor invoices (FB60/MIRO) in MC01: 20 INR, 15 USD, 12 EUR, 3 JPY. Due dates spread to fill ageing buckets `NOT_DUE`, `D0_30`, `D31_60`, `D61_90`, `D91_180`, `D180_PLUS`. 10 invoices carry GST: 6 intra-state (CGST 9% + SGST 9%), 4 inter-state (IGST 18%). 1 extra test-only record injected into `sap.raw.ap.v1` carrying both IGST and CGST on one line. |
| Automation | pytest integration `it_ap_multicurrency.py`; oracles `round_amount()` and `implied_exchange_rate()` in `tests/automation/transform_reference.py`. |

**Steps**
1. Post invoices; extract SRC-002 via ODP delta; let Loader post to DST-002.
2. For each item compare `amountLC` with BSIK/ACDOCA HSL, `amountTC` with WSL + RWCUR, `amountGC` with KSL.
3. Recompute implied rate WSL x TCURR(M, BUDAT) and compare with HSL.
4. Compute ageing bucket from net due date vs key date and compare with target `ageingBucket`.
5. Check vendor enrichment fields (name, GSTIN, region, reconciliation account AKONT, payment terms ZTERM).
6. Check GST fields `cgstAmount`, `sgstAmount`, `igstAmount` per item.

**Expected result / pass criteria**
- 50/50 records loaded; `amountLC` equals SAP HSL exactly (SAP amounts are carried as-is, never re-converted).
- |WSL x rate - HSL| <= INR 0.01 for every item; JPY amounts have 0 decimals.
- Item posted on the date without EUR rate carries `fx.isStaleRate=true`, rate of nearest earlier date, and ERR-MAP-005 logged at WARN (not DLQ).
- Ageing bucket correct for 50/50 items (MAP-AP-009, DQ-027).
- Vendor enrichment fields populated for 50/50; GST components present separately and CGST+SGST (intra) or IGST (inter) equals tax line totals; no netting.
- The IGST+CGST test record goes to the AP business exception queue with ERR-MAP-015 and is not loaded.

---

## TST-FUN-003 Master data delta sync (cost centre)

| Field | Value |
|---|---|
| Appendix G ID | TST-FNC-003 |
| Objective | A new or changed cost centre in SAP appears in FinSight within one extraction cycle. |
| Requirements | FR-03, FR-26, NFR-03 |
| Priority | P1 |
| Preconditions | Cost centre master for MCCA already synced to `TNT-MER-MC01-SBX`. |
| Test data | Create `MC01PL0199` (KS01, validity 01.04.2025-31.12.9999, Devanagari long text "पुणे असेंब्ली लाइन 9"); change description of `MC01PL0101` (KS02); set DATBI of `MC01PL0102` to 31.03.2026. |
| Automation | pytest integration + Airflow on-demand run `md_costcentre_daily`. |

**Steps**
1. Make the three changes in S4Q.
2. Trigger one cycle: `airflow dags trigger md_costcentre_daily` (the same DAG that runs at 05:00 IST).
3. `GET` each cost centre from FinSight (or batch status for DST-004 PUT calls).

**Expected result / pass criteria**
- All 3 changes visible after one cycle; run completes in <= 15 minutes.
- New cost centre created via `PUT /cost-centres/{costCentreId}`; Devanagari text preserved byte-for-byte (UTF-8 NFC).
- Validity end date shown as `2026-03-31`.
- Unchanged cost centres not re-sent (delta check by hash), verified by DST-004 call count = 3.

---

## TST-FUN-004 Multi-company-code batch and tenant routing

| Field | Value |
|---|---|
| Appendix G ID | TST-FNC-004 |
| Objective | Mixed MC01/MC02/MC03 data routes to the correct FinSight tenant with zero cross-contamination; unknown company code is rejected. |
| Requirements | FR-07, FR-15, NFR-08 |
| Error codes / classes | ERR-MAP-008 (no tenant mapping), CLS-PRM-03, ALR-022 |
| Priority | P1 |
| Preconditions | Tenant map in `integration_control.tenant_map`: MC01->TNT-MER-MC01-SBX, MC02->TNT-MER-MC02-SBX, MC03->TNT-MER-MC03-SBX. |
| Test data | 300 GL lines: 100 MC01 (PL01-03), 100 MC02 (PL04-05), 100 MC03 (PL06-07). Plus 1 synthetic message with company code `MC04` injected directly into `sap.raw.gl.v1`. |
| Automation | pytest integration `it_tenant_routing.py`. |

**Steps**
1. Post the 300 lines; extract in one delta run.
2. Query batch results per tenant.
3. Inject the MC04 message; observe routing.
4. Add `MC04 -> TNT-MER-MC04-SBX` to the tenant map by configuration only (Helm values + `tenant_map` row, no code change) and replay the MC04 message.

**Expected result / pass criteria**
- Each tenant receives exactly 100 records; count of records where `companyCode` differs from tenant's company code = 0.
- OAuth token used per tenant call carries only that tenant's audience (verified from Loader debug log, token claims redacted).
- MC04 message routed to `dlq.gl.v1` with ERR-MAP-008 / CLS-PRM-03 and ALR-022 raised; no FinSight call made for it.
- After the configuration change the replayed MC04 message loads to `TNT-MER-MC04-SBX` (proves NFR-08: new company code by configuration).

---

## TST-FUN-005 Fiscal period mapping (V3, periods 001-016)

| Field | Value |
|---|---|
| Appendix G ID | TST-FNC-005 |
| Objective | Periods 001-012 map to the correct calendar month; 013-016 map to period 012 (March) with `isSpecialPeriod=true` and `adjustmentPeriod` 13-16. |
| Requirements | FR-08 |
| Mappings / rules | MAP-GL-011, MAP-GL-016, DQ-013, DQ-024; invalid period -> ERR-MAP-012 |
| Priority | P1 |
| Preconditions | Posting periods 001-016 of GJAHR 2025 open in OB52 for MC01 (QAS only). |
| Test data | 16 balanced documents in MC01, one per period 001-016 (special periods via FB50 with period field). |
| Automation | Unit: `test_transformations.py::test_regular_periods_map_to_calendar` and `::test_special_periods_map_to_march_with_flag` (16 cases). Integration: pytest on loaded records. |

**Steps**
1. Run unit tests (`python -m pytest tests/automation -k period`).
2. Post and extract the 16 documents; read `fiscalYear`, `fiscalPeriod`, `calendarYear`, `calendarMonth`, `isSpecialPeriod`, `adjustmentPeriod` from target.

**Expected result / pass criteria**
- Unit tests 100% pass.
- 001 -> 2025-04 ... 009 -> 2025-12, 010 -> 2026-01, 011 -> 2026-02, 012 -> 2026-03; all `fiscalYear="FY2025-26"`.
- 013-016 -> `fiscalPeriod=12`, calendar 2026-03, `isSpecialPeriod=true`, `adjustmentPeriod` = 13..16.
- Injected record with period `017` -> DLQ with ERR-MAP-012.

---

## TST-FUN-006 7-level cost centre hierarchy flattening

| Field | Value |
|---|---|
| Appendix G ID | TST-FNC-006 |
| Objective | Standard hierarchy of controlling area MCCA (7 levels, ragged) is flattened to Level1..Level7 columns with every column populated. |
| Requirements | FR-11 |
| Mappings / rules | MAP-CC-009 (custom CDS `Z_C_COSTCENTERHIERFLAT`), DQ-032; ERR-MAP-017 (orphan warn, cycle rejects the version) |
| Priority | P1 |
| Preconditions | Standard hierarchy `MCCA_STD` maintained in OKEON (SETNODE/SETLEAF). |
| Test data | 7 levels: L1 MCCA_STD, L2 company code (3), L3 plant (7), L4 function (Production/Maintenance/Quality/Admin), L5 department, L6 section, L7 cost centre group; 420 leaf cost centres, 30 of them attached at level 5 (ragged). One node with Devanagari text. |
| Automation | pytest comparing FinSight DST-004 hierarchy payload against an expected CSV generated from SETNODE/SETLEAF by a reference walker. |

**Steps**
1. Run `md_costcentre_daily` (hierarchy task).
2. Export the flattened hierarchy from target; compare with expected CSV.

**Expected result / pass criteria**
- 420 rows, one per leaf; Level1..Level7 non-null for 420/420 (ragged leaves fill down the last node into deeper columns, MAP-CC-009).
- A cost centre not attached to the hierarchy appears with `level2='UNASSIGNED'`, `isOrphan=true`.
- Parent-child path of every leaf matches SAP; no cycles; node count per level matches SAP exactly.

---

## TST-FUN-007 P2P flow tracing (PO -> GR -> invoice -> payment)

| Field | Value |
|---|---|
| Appendix G ID | TST-FNC-007 |
| Objective | All four P2P stages are extracted and linked; statuses map correctly. |
| Requirements | FR-01, FR-02, FR-06 |
| Priority | P2 |
| Preconditions | Vendor `V100045` (GSTIN 27..., Pune) and material with valuation in PL01. |
| Test data | 5 POs (ME21N) in MC01/PL01: 2 fully processed (GR 101 in MIGO, MIRO invoice, F110 payment), 1 partial GR, 1 GR without invoice, 1 open. |
| Automation | pytest integration `it_p2p_trace.py` joining DST-007, DST-001 and DST-002 records on PO number (EBELN on ACDOCA) and clearing document (AUGBL). |

**Steps**
1. Execute the P2P steps in S4Q.
2. Run deltas for SRC-007, SRC-001, SRC-002.
3. Trace each PO through PO record, GR/IR GL lines, invoice payable, payment clearing.

**Expected result / pass criteria**
- 5/5 POs traceable; PO status mapping per D3: open = `OPEN`, partial GR = `PARTIALLY_RECEIVED`, GR without invoice = `RECEIVED`, invoiced = `INVOICED`, paid = `CLOSED`.
- Paid invoices show `clearingDocument` and `clearingDate`; payables for them are `CLEARED`.
- GR/IR clearing account balance for fully processed POs = INR 0.00 in target.

---

## TST-FUN-008 Bank statement load (matched and unmatched)

| Field | Value |
|---|---|
| Appendix G ID | TST-FNC-008 |
| Objective | A 50-item electronic bank statement loads to DST-010 with correct clearing status. |
| Requirements | FR-01, FR-23 |
| Priority | P1 |
| Preconditions | House bank `HDFC1` / account `MC01HDFC01` configured; statement import via IDoc FINSTA01 (or FF_5 with MT940) in S4Q. |
| Test data | 1 statement, 50 items: 35 match open items via reference (auto-posted, clearing document created), 15 have no match (stay in post-processing FEBAN). |
| Automation | pytest integration; statement file generated by `gen_mt940.py` from SYN-MER-01. |

**Steps**
1. Import the statement (IDoc FINSTA01 inbound, WE19 in QAS).
2. Run SRC-010 delta (custom CDS `Z_C_BANKSTATEMENTITEM`) and load DST-010.
3. Compare item status with FEBEP posting status and clearing document.

**Expected result / pass criteria**
- 50/50 items loaded; 35 `CLEARED` with clearing document reference, 15 `OPEN`.
- Statement opening balance + sum(items) = closing balance (FEBKO) with variance INR 0.00 (DQ-031; a mismatch would hold the statement with ERR-MAP-022).
- After clearing 5 of the open items in FEBAN and the next cycle, those 5 change to `CLEARED` (update, not duplicate).

---

## TST-FUN-009 Budget vs actual variance

| Field | Value |
|---|---|
| Appendix G ID | TST-FNC-009 |
| Objective | Budget and actual values for 5 cost centres match SAP report S_ALR_87013611 (Cost Centres: Actual/Plan/Variance). |
| Requirements | FR-03, NFR-20 |
| Priority | P2 |
| Preconditions | Plan version 000 maintained (KP06) for GJAHR 2025; actual postings exist (WRTTP 04). |
| Test data | 5 cost centres in MC02 (PL04/PL05), 6 cost elements each, periods 001-006, including one cost centre with plan but no actuals and one with actuals but no plan. |
| Automation | pytest comparing DST-011 payload with S_ALR_87013611 output exported to CSV (spool, or via the same custom CDS `Z_C_COBUDGETACTUAL`). |

**Steps**
1. Run S_ALR_87013611 for the 5 cost centres, periods 1-6, version 0; export.
2. Run `md_budget_daily` (SRC-011, full) and load DST-011.
3. Compare plan, actual, variance and variance % per cost centre x cost element x period.

**Expected result / pass criteria**
- Plan, actual and absolute variance equal to report values (INR 0.00 tolerance) for 180/180 cells.
- Variance % equal to 2 decimals; plan = 0 cells show `variancePct = null` (no division by zero, no ERR-MAP-006).

---

## TST-FUN-010 End-of-day full reconciliation (12 domains)

| Field | Value |
|---|---|
| Appendix G ID | TST-FNC-010 |
| Objective | After a full business day of data across all 12 domains, the EOD reconciliation shows zero breaks on every domain and dimension. |
| Requirements | FR-06, FR-19, NFR-01, NFR-02, NFR-03, NFR-20, NFR-21 |
| Error codes (must not occur) | ERR-RECON-001, ERR-RECON-002, ERR-RECON-003, ERR-RECON-004, ERR-RECON-005, ERR-RECON-007, ERR-RECON-009 |
| Priority | P1 |
| Preconditions | One full synthetic business day (SYN-MER-01 day profile, ~70,000 transactions across MC01-03) replayed into S4Q over 10 hours. |
| Test data | Day profile in D7 section 5.2; includes reversals, foreign currency and special-period postings. |
| Automation | Airflow DAG `recon_eod_full`; pytest asserts on `recon_db` + generated Appendix D report (PDF/CSV in `mer-int-audit-aps1` QA prefix). |

**Steps**
1. Run all 12 extractions on their normal schedules for the day (Tier 1/2 every 30 min, Tier 3 at 05:00 next day).
2. Execute `recon_eod_full` at 07:15 IST next day.
3. Review report per domain: counts, debit/credit checksums, per-company-code totals, per-period totals, RI checks.

**Expected result / pass criteria**
- 12/12 domains `RECONCILED`; unexplained breaks = 0; records in DLQ are counted and explained (not breaks).
- Dimensions checked: count, amount checksum (LC and TC), company code, fiscal period, GL account totals (GL), open-item totals (AP/AR), statement balance (bank).
- Report available by 09:00 IST T+1 and stored in audit bucket with Object Lock.
- Reversal pairs (FB08) present as two records each (original + reversal), none deleted (FR-06).
- DQ scorecard meets NFR-20: completeness > 99.5%, validity > 99%, uniqueness 100%.
