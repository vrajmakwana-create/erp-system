# D5 - Reconciliation Logic and Data Quality Checks

| Item | Value |
|---|---|
| Document ID | D5 |
| Title | Reconciliation Logic and Data Quality Checks |
| Version | v1.0 |
| Date | Project Day 9 |
| Author | `Vinet Kakadea` (Forward Deployed Engineer, Zetheta) |
| Status | Draft for design review |
| Project | 493560B - Custom API Integration between Meridian Manufacturing SAP S/4HANA and Zetheta FinSight |
| Related | D1 Integration Architecture, D3 Data Transformation Specification (`docs/D3_Data_Transformation_Specification_v1.md`), field mappings `mappings/MAP_All_Domains_v1.md`, D4 Error Handling Framework, D6 Monitoring and Alerting, D7 Integration Testing Plan (TST-REC-001/002, TST-FNC-010) |

---

## 1. Purpose and scope

Reconciliation proves, with numbers an auditor can re-perform, that every SAP record extracted for the 12 domains is either in FinSight with the same values or accounted for in a known exception state (DLQ, business exception queue, parked, filtered, idempotent duplicate). Data quality (DQ) rules stop bad records before they reach FinSight and measure quality against the DAMA targets in brief section A4.

Target: zero unexplained breaks by T+1 09:00 IST (D1 baseline). The Reconciliation Service (EKS + RDS PostgreSQL 16 `recon_db`) runs the checks; Airflow (MWAA) schedules daily and monthly runs.

## 2. Principles

1. **SAP is the system of record.** Every comparison is SAP vs FinSight, never FinSight vs itself.
2. **Accounting equation for every batch:** `extracted = loaded + duplicatesSkipped + dlq + parked + filtered`. A difference in this equation is a break.
3. **Exact amounts.** Amount tolerance is INR 0.00 for SAP-carried amounts (HSL, WSL, KSL, DMBTR, SALK3 and others). The engine uses Decimal arithmetic and never re-converts SAP amounts (D3 s.4.1), so any difference is real. TST-REC-001 (deliberate INR 1.50 discrepancy) must produce a BREAK.
4. **Independent control totals.** The Extraction Agent computes source control totals on the raw ODP package before Kafka. The Loader records what FinSight accepted. The engine cannot change either.
5. **Exception-based human work.** Automation classifies and resolves known patterns. People see only unexplained breaks, with evidence attached.

## 3. Reconciliation dimensions

| Dimension | Question | Method | Formula | Tolerance | Frequency | Error code |
|---|---|---|---|---|---|---|
| Completeness | Did every source record arrive or get accounted for? | Source control record per ODP request (count + key hash) vs Loader acknowledgements + exception tables. Daily: SAP `$count` per company code/posting date vs FinSight accepted count. | `variance = extracted - (loaded + duplicatesSkipped + dlq + parked + filtered)`; key check: `SHA256(sorted source keys) = SHA256(sorted accounted keys)` | 0 records unexplained | Every batch; daily 06:00 for previous day; monthly | ERR-RECON-001 (count), ERR-RECON-002 (key checksum) |
| Accuracy | Are the loaded values the same as SAP? | Control totals on amounts (debit, credit, absolute hash total, GST components) per batch; key-amount checksum; daily re-extraction sample of 1,000 records per domain re-transformed and compared by payload hash; monthly trial balance comparison | `SUM(src debit) - SUM(dlq debit) = SUM(tgt debit)` (same for credit); `SHA256(sorted key + '|' + amountLC)` equal; sample mismatch rate | INR 0.00; sample mismatch < 0.1% (A4 accuracy > 99.9%) | Every batch; daily sample; monthly TB | ERR-RECON-002 |
| Timeliness | Did data arrive within the freshness SLA? | `finsightAcceptedAt - sapCreatedAt` per record (BKPF.CPUDT/CPUTM or CDS change timestamp) | P95 lag per tier; `% batches within SLA window` | Tier 1 <= 45 min, Tier 2 <= 60 min, Tier 3 by 07:00 IST; > 98% batches within SLA (A4) | Continuous (5 min); daily report | ERR-RECON-006 |
| Consistency | Do cross-references and cross-domain totals agree? | Referential checks in target (GL -> CC/PC/account, PO -> vendor); AP/AR subledger vs reconciliation account balances in GL; intercompany pairs; tenant isolation (no record in a tenant other than its company code's) | `orphanCount = 0`; `SUM(open payables by AKONT) = GL balance(AKONT)`; `SUM(IC receivable MC01->MC02) = -SUM(IC payable MC02->MC01)` | 100% cross-references resolve (A4); subledger vs GL INR 0.00; IC differences reported, not blocking | Every batch (RI); daily 06:00 (subledger, IC, tenant) | ERR-RECON-003 (RI), ERR-RECON-005 (orphan in target), ERR-RECON-007 / -009 |

## 4. Control totals per domain

Every control record carries: `batchId`, `domain`, `companyCode`, `odpRequestId`, `recordCount`, and the domain totals below. Hashes are SHA-256 in lower-case hex over keys sorted by byte order (PostgreSQL `COLLATE "C"`, Python `sorted()` on UTF-8 strings), joined with `\n`.

| Domain | Record count | Amount control totals | Document/set checks | Key checksum | Key-amount checksum |
|---|---|---|---|---|---|
| GL | Lines | SUM(HSL) where DRCRK='S'; SUM(HSL) where DRCRK='H'; SUM(ABS(HSL)); SUM(KSL); SUM gst.cgst/sgst/igst/utgst/cess | SUM(HSL) per document = 0 | lineItemId | lineItemId + amountLC |
| AP | Open/cleared items | SUM(amountLC); SUM(amountLC) where OPEN; SUM gst.* | SUM by reconciliation account (subledger vs GL) | payableId | payableId + amountLC |
| AR | Open/cleared items | SUM(amountLC); SUM where OPEN; SUM gst.* | SUM by reconciliation account | receivableId | receivableId + amountLC |
| CC | Records (intervals) | - | hierarchy.version hash; count per level1 node | costCentreId + validFrom | - |
| PC | Records (intervals) | - | hierarchy.version hash; count per segment | profitCentreId + validFrom | - |
| ML | Valuation records | SUM(totalStockValueLC); SUM(priceDifferenceLC) | toInventory + toConsumption = PD per record | valuationId | valuationId + totalStockValueLC |
| PO | Items | SUM(netValueTC) by currency; SUM(grValueLC); SUM(irValueLC) | GR/IR balance by plant | purchaseOrderItemId | itemId + netValueTC |
| SO | Items | SUM(netValueTC) by currency | count by revenueRecognitionStage | salesOrderItemId | itemId + netValueTC |
| FA | Assets x area | SUM(acquisitionValueLC); SUM(accumulatedDepreciationLC) | NBV = APC - accDep | assetId + depreciationArea | assetId + netBookValueLC |
| BNK | Statement lines | SUM(amount) inflow; SUM(amount) outflow per statement | opening + SUM(items) = closing (DQ-031) | bankTransactionId | id + amount |
| BUD | Rows | SUM(planAmountLC); SUM(actualAmountLC) | actual total per CC/period = GL total for the same cost centre and cost element (daily) | budgetActualId | id + actualAmountLC |
| INV | Positions | SUM(totalQty); SUM(stockValueLC) | SUM(stockValueLC per plant/material) = SALK3 | inventoryPositionId | id + stockValueLC |

## 5. Reconciliation data model (`recon_db`)

```sql
CREATE TABLE recon_source_control (      -- written from integration.recon.v1 (agent end-of-request message)
  batch_id text, domain text, company_code text, odp_request_id text,
  record_count int, debit_total numeric(19,2), credit_total numeric(19,2), abs_total numeric(19,2),
  key_hash char(64), key_amount_hash char(64), extracted_at timestamptz,
  PRIMARY KEY (batch_id, company_code, odp_request_id));

CREATE TABLE recon_record_status (       -- one row per source record, written by engine and loader
  batch_id text, domain text, company_code text, tenant_id text, record_key text, document_id text,
  amount_lc numeric(17,2), dc char(6),
  status text CHECK (status IN ('ACCEPTED','DUPLICATE_SKIPPED','DLQ','PARKED','FILTERED','REJECTED')),
  error_code text, payload_hash char(64), finsight_batch_id text, finsight_record_id text,
  sap_created_at timestamptz, accepted_at timestamptz,
  PRIMARY KEY (batch_id, record_key));

CREATE TABLE recon_break (
  break_id bigserial PRIMARY KEY, batch_id text, domain text, company_code text,
  dimension text, break_type text, record_key text, amount_variance numeric(19,2),
  detected_at timestamptz DEFAULT now(), status text DEFAULT 'OPEN',   -- OPEN, AUTO_RESOLVED, ASSIGNED, RESOLVED, WAIVED
  assigned_to text, resolution_code text, resolved_at timestamptz, error_code text, evidence_uri text);

CREATE TABLE tb_sap      (company_code text, gl_account text, fiscal_year int, fiscal_period int, balance_lc numeric(19,2), extracted_at timestamptz);
CREATE TABLE tb_finsight (company_code text, gl_account text, fiscal_year int, fiscal_period int, balance_lc numeric(19,2), exported_at timestamptz);
```

Target-side figures come from (1) FinSight batch status (`GET /tenants/{tenantId}/batches/{batchId}` and the `batch.completed` / `batch.failed` webhook: per-record accepted/rejected status and `finsightRecordId`) stored in `recon_record_status`, and (2) for the monthly audit, an independent FinSight trial balance export loaded into `tb_finsight` (open item OI-R1, section 14).

## 6. Reconciliation levels

### 6.1 Level 1: batch reconciliation report

Generated by the Reconciliation Service when the Loader marks a batch complete (all FinSight batches for the extraction batch in a final state), at most 5 minutes after load completion. Stored as JSON and PDF in `mer-int-audit-aps1/recon/batch/{domain}/{yyyy}/{mm}/{dd}/`, summarised on the D6 reconciliation panel. Format follows Appendix D, with added rows marked (+).

| Field | Example value |
|---|---|
| Batch ID | BATCH-GL-202603150930-001 |
| Correlation ID (+) | 3f6c1a0e-8d2b-4b7e-9a51-2c4d7e9f0b13 |
| Extraction Timestamp | 2026-03-15T09:30:00+05:30 |
| Load Completion Timestamp | 2026-03-15T09:32:45+05:30 |
| Data Domain | General Ledger Journal Entries (SRC-001 -> DST-001) |
| Source System | SAP S/4HANA (PRD S4P, client 500, company code MC01) |
| Target System | Zetheta FinSight 4.2 (tenant TNT-MER-MC01) |
| Extraction Method | ODP delta via CDS I_JournalEntryItem (service ZFI_GL_JOURNALENTRY_ODP_SRV) |
| Delta Token (Previous) | 20260315_090000_000001 |
| Delta Token (Current) | 20260315_093000_000001 |
| transformVersion (+) | 1.0.0 |
| Records Extracted from Source | 6,247 |
| Records Passed Validation | 6,243 |
| Records Failed Validation | 4 (2 documents; whole documents are held so FinSight never receives an unbalanced document) |
| Records Transformed Successfully | 6,243 |
| Records Loaded to Target | 6,241 |
| Records Skipped (Idempotent Duplicates) | 2 |
| Records Parked / Filtered (+) | 0 / 0 |
| Completeness equation (+) | 6,247 = 6,241 + 2 + 4 + 0 + 0 -> variance 0 |
| Source Checksum (SUM of HSL where DRCRK=S), all extracted | INR 24,18,13,842.30 (Debit) |
| Source Checksum (SUM of HSL where DRCRK=H), all extracted | INR 24,18,13,842.30 (Credit) |
| DLQ amounts (+) | INR 24,500.00 debit / INR 24,500.00 credit |
| Expected target debit / credit (+) | INR 24,17,89,342.30 / INR 24,17,89,342.30 |
| Target Checksum (SUM of amountLC where type=DEBIT) | INR 24,17,89,342.30 |
| Target Checksum (SUM of amountLC where type=CREDIT) | INR 24,17,89,342.30 |
| Debit-Credit Balance Variance | INR 0.00 |
| Source-Target Amount Variance (+) | INR 0.00 |
| GST components source / target (+) | CGST 18,42,110.00 / 18,42,110.00; SGST 18,42,110.00 / 18,42,110.00; IGST 9,73,450.00 / 9,73,450.00; UTGST 0.00 / 0.00; Cess 0.00 / 0.00 |
| Key checksum source / accounted (+) | 7d2e...a41c / 7d2e...a41c (match) |
| Key-amount checksum expected / target (+) | 0b9f...33e2 / 0b9f...33e2 (match) |
| Source-Target Record Count Variance | 4 (failed validation, routed to DLQ) |
| Stale FX rate records (+) | 0 |
| Reconciliation Status | RECONCILED (all loaded records match; 4 in DLQ for review) |
| Top Error: ERR-MAP-003 (Invalid cost centre ref) | 2 records (1 document) |
| Top Error: ERR-MAP-020 (Future posting date; Appendix D label ERR-VAL-007) | 2 records (1 document) |
| DLQ Records Routed This Batch | 4 |
| Cumulative DLQ Depth | 17 |
| Open breaks for domain/company code (+) | 0 |
| Total Processing Duration | 2 minutes 45 seconds |
| Extraction Duration | 1 minute 12 seconds |
| Transformation Duration | 0 minutes 48 seconds |
| Loading Duration | 0 minutes 45 seconds |
| Throughput | 37.8 records/second |

Status values (same as D6 panel): **RECONCILED** (equation balances, all amounts and checksums match, differences only in known exception states); **VARIANCE** (difference explained by a self-resolving state: parked records within their 2-cycle window, FinSight batch still processing, stale FX flags); **BREAK** (any unexplained difference; raises ERR-RECON-001/002/003 and a P2 alert).

### 6.2 Level 2: daily reconciliation dashboard

Airflow DAG `recon_daily` runs at 06:00 IST for the previous calendar day (after the 01:00-04:30 SAP batch window and the 05:00 master-data load) and re-runs at 08:30 to confirm the T+1 09:00 target. Grafana dashboard (Azure AD SSO) on `recon_db`, refresh 5 minutes; PDF summary emailed at 08:45 IST to the GL, AP, AR owners, the FDE and Rajesh Venkataraman.

| Section | Content |
|---|---|
| Status matrix | 12 domains x 3 company codes, last status (RECONCILED / VARIANCE / BREAK), colour coded |
| Day totals | SAP count vs FinSight accepted per domain and company code (SAP side from a `$count` query by posting/change date, independent of batch control records) |
| GL day balance | SUM(debit) = SUM(credit) per company code for the day, SAP vs FinSight |
| Subledger vs GL | AP and AR open items by reconciliation account vs GL account balance (DQ-043) |
| Intercompany | Open IC pairs MC01/MC02/MC03 by trading partner with difference |
| Breaks | Open breaks by type, age bucket (< 4 h, 4-24 h, 1-3 days, > 3 days), value at risk; list with owner |
| Exceptions | DLQ depth and age per domain; business exception queue; GSTIN quarantine (count, ageing, GST at risk) |
| Data quality | DQ pass rate per DAMA dimension vs A4 target (section 10); top 10 failing rules |
| Timeliness | P95 freshness per tier vs SLA; % batches within SLA |
| FX | Records with `fx.isStaleRate = true` |

### 6.3 Level 3: monthly audit report (for Dr. Sanjay Kulkarni, Head of Internal Audit)

Produced on working day 3 after SAP period close (and re-run after special periods 13-16 at year end). Signed off by the Zetheta Integration Lead and stored as PDF + CSV evidence in `mer-int-audit-aps1/recon/monthly/` under S3 Object Lock (compliance mode, 8 years).

| # | Section | Content and method |
|---|---|---|
| 1 | Summary | Records processed per domain and company code; breaks raised, auto-resolved, manually resolved, open; DQ scores vs A4 targets |
| 2 | Trial balance comparison | By company code x GL account x fiscal period (including 13-16 separately). SAP side: ACDOCA ledger 0L aggregated (custom CDS Z_C_GLTRIALBALANCE: SUM(HSL) by RBUKRS, RACCT, GJAHR, POPER), cross-checked against FAGLB03 for the 20 largest accounts per company code. FinSight side: trial balance export. Tolerance INR 0.00. Output: every non-zero variance with explanation (section 8 SQL 4). |
| 3 | Debit = credit proof | Per company code and period, SAP and FinSight both balance to 0.00 |
| 4 | Subledger reconciliation | AP and AR open items by reconciliation account vs GL at period end; fixed asset NBV vs asset GL accounts; inventory value (SALK3) vs stock GL accounts |
| 5 | Intercompany | Matched/unmatched IC balances between MC01, MC02, MC03 |
| 6 | Lineage sample | 25 random FinSight records per month traced to SAP (finsightRecordId -> lineage -> raw message in S3 -> SAP document via FB03), with screenshots/exports as evidence; auditor may choose the sample |
| 7 | Exceptions | All breaks of the month: type, value, root cause, resolution, who resolved, time to resolve; waived breaks with approver |
| 8 | DLQ and quarantine | Records still in DLQ/quarantine at month end with value; GSTIN quarantine ageing and GST at risk |
| 9 | Change log | transformVersion changes, mapping rows changed (Mapping IDs), lookup changes, deployments (from Argo CD history) |
| 10 | Access | Who accessed DLQ payloads, replays executed and by whom (audit store events) |

## 7. Automated reconciliation process

### 7.1 Flow

```mermaid
flowchart TD
  A[Batch load complete] --> B[Compute completeness equation, amount totals, checksums]
  B --> C{All match?}
  C -- yes --> R[RECONCILED - report stored]
  C -- no --> D[Create break records per difference]
  D --> E[Classify break type BRK-01..BRK-10]
  E --> F{Auto-resolution rule applies?}
  F -- yes --> G[Apply rule, re-check after next cycle]
  G --> H{Resolved within 2 cycles?}
  H -- yes --> AR[AUTO_RESOLVED - evidence logged]
  H -- no --> I
  F -- no --> I[Assign to domain data steward, P3 ticket, evidence attached]
  I --> J{Resolved by T+1 08:30?}
  J -- yes --> M[RESOLVED with resolution code]
  J -- no --> K[Escalate: P2 to FDE on-call + domain owner]
  K --> L{> 3 business days or value >= INR 1 crore?}
  L -- yes --> N[Escalate to Integration Lead + Rajesh Venkataraman; listed in monthly audit report; CFO informed if > 5 days]
  L -- no --> I
```

### 7.2 Auto-resolution rules

| Rule | Applies to | Condition | Action |
|---|---|---|---|
| AR-01 In-flight | BRK-05 | FinSight batch status `PROCESSING` or record PARKED inside its 2-cycle window | Re-check next cycle; status VARIANCE |
| AR-02 Duplicate explained | BRK-02 | 409 DUPLICATE_ENTRY and identical payload hash | Mark DUPLICATE_SKIPPED; no break |
| AR-03 Late master data | BRK-06 | 422 REFERENTIAL_INTEGRITY (ERR-LOAD-014) / ERR-MAP-003/013/021 | Trigger on-demand master sync (ERR-RECON-003 default action), replay records from DLQ automatically once the master exists |
| AR-04 Transient load failure | BRK-01 | Record rejected with a TRANSIENT class (CLS-TRN-01..04) after retries exhausted | Automatic DLQ replay once circuit closed (max 2 replays) |
| AR-05 Missing in target, present in SAP | BRK-01 | Key present in source hash, absent in all statuses | Targeted re-extraction by key from SAP OData and reprocess |
| AR-06 Reversal pair timing | BRK-08 | Reversal loaded before original update | Wait for original `isReversed` update (2 cycles) |

No auto-resolution rule ever changes an amount. Amount breaks (BRK-03, BRK-07, BRK-09) always go to a person.

### 7.3 Ageing and escalation

| Age of open break | Owner | Channel | Severity (D4/D6) |
|---|---|---|---|
| 0-60 min | Automation | - | - |
| 1-4 h | Domain data steward (GL: GL accountant MC01/02/03; AP/AR: AP/AR lead; CC/PC/BUD: CO controller; others: FDE) | Ticket + Teams | P3 |
| Unresolved at T+1 08:30 IST, or any amount break >= INR 10,00,000 | FDE on-call + domain owner | PagerDuty (business hours) | P2 |
| > 3 business days or >= INR 1,00,00,000 | Zetheta Integration Lead, Rajesh Venkataraman | Email + review meeting | P2 |
| > 5 business days | CFO office (Ananya Krishnan); reported to Dr. Kulkarni | Monthly audit report and exception memo | - |

## 8. Break types and resolution playbook

| Type | Name | Detected by | Typical cause | Resolution steps | Error code |
|---|---|---|---|---|---|
| BRK-01 | Missing in target | Completeness equation / key hash | Lost acknowledgement, loader crash, rejected record | AR-04/AR-05; else check `recon_record_status`, DLQ, Loader logs by correlation ID; replay | ERR-RECON-001 |
| BRK-02 | Extra or duplicate in target | Target count > expected | Replay without idempotency key, changeSeq bug | Compare payload hashes; ask Marcus Wei to delete the extra record via FinSight admin; fix changeSeq rule | ERR-RECON-001 / ERR-RECON-005 / ERR-LOAD-004 |
| BRK-03 | Amount mismatch | Debit/credit totals, key-amount hash | Rounding defect, wrong field mapped, manual change in FinSight | Find records by key-amount diff (SQL 3), re-transform, compare; correct mapping (transformVersion patch) and corrective replay | ERR-RECON-002 |
| BRK-04 | Attribute mismatch | Daily sample payload hash | Lookup change, enrichment from stale cache | Refresh cache, replay sample keys | ERR-RECON-002 |
| BRK-05 | Timing | Record not yet final | FinSight processing, parked record | AR-01; becomes BRK-01 after 2 cycles | - |
| BRK-06 | Orphan reference | RI check, 422 REFERENTIAL_INTEGRITY | Master data created intraday, master load failed | AR-03; check `md_daily` DAG; resync master data | ERR-RECON-003 |
| BRK-07 | Document imbalance in target | SUM(amountLC) per document <> 0 in `recon_record_status` | Partial document load | Identify missing lines; hold document; reload all lines | ERR-RECON-002 |
| BRK-08 | Reversal not linked | Reversal without original update | Delta ordering | AR-06; else manual relink | ERR-RECON-005 |
| BRK-09 | Trial balance variance | Monthly TB comparison | Any of the above not resolved, FinSight manual journals | Drill down by account and period to records; classify into BRK-01..04 | ERR-RECON-008 |
| BRK-10 | Tenant contamination | Daily tenant isolation check | Tenant map error | P1: stop Loader for the tenant, purge wrong records with Marcus Wei, fix map, replay | ERR-RECON-009 |

## 9. Reconciliation SQL examples (PostgreSQL 16, `recon_db`)

```sql
-- 1. Completeness equation per batch and company code (ERR-RECON-001 when variance <> 0)
WITH src AS (
  SELECT batch_id, company_code, SUM(record_count) AS extracted
  FROM recon_source_control WHERE batch_id = :batch_id GROUP BY 1, 2),
st AS (
  SELECT batch_id, company_code,
         COUNT(*) FILTER (WHERE status = 'ACCEPTED')               AS loaded,
         COUNT(*) FILTER (WHERE status = 'DUPLICATE_SKIPPED')      AS duplicates,
         COUNT(*) FILTER (WHERE status = 'DLQ')                    AS dlq,
         COUNT(*) FILTER (WHERE status IN ('PARKED','FILTERED'))   AS parked_filtered,
         COUNT(*) FILTER (WHERE status = 'REJECTED')               AS rejected_unrouted
  FROM recon_record_status WHERE batch_id = :batch_id GROUP BY 1, 2)
SELECT src.*, st.loaded, st.duplicates, st.dlq, st.parked_filtered, st.rejected_unrouted,
       src.extracted - COALESCE(st.loaded + st.duplicates + st.dlq + st.parked_filtered, 0) AS variance
FROM src LEFT JOIN st USING (batch_id, company_code);
-- 2. Debit = credit per document in what FinSight accepted (BRK-07)
SELECT document_id, SUM(amount_lc) AS imbalance
FROM recon_record_status
WHERE batch_id = :batch_id AND domain = 'gl' AND status IN ('ACCEPTED','DUPLICATE_SKIPPED')
GROUP BY document_id
HAVING SUM(amount_lc) <> 0;

-- 3. Key and key-amount checksums of accounted records (compare with recon_source_control; needs pgcrypto)
SELECT encode(digest(string_agg(record_key, E'\n' ORDER BY record_key COLLATE "C"), 'sha256'), 'hex') AS accounted_key_hash,
       encode(digest(string_agg(record_key || '|' || amount_lc::text, E'\n' ORDER BY record_key COLLATE "C")
              FILTER (WHERE status IN ('ACCEPTED','DUPLICATE_SKIPPED')), 'sha256'), 'hex') AS target_key_amount_hash
FROM recon_record_status
WHERE batch_id = :batch_id AND status <> 'REJECTED';

-- 4. Monthly trial balance comparison SAP vs FinSight (BRK-09)
SELECT COALESCE(s.company_code, f.company_code) AS company_code,
       COALESCE(s.gl_account,  f.gl_account)    AS gl_account,
       COALESCE(s.fiscal_year, f.fiscal_year)   AS fiscal_year,
       COALESCE(s.fiscal_period, f.fiscal_period) AS fiscal_period,
       COALESCE(s.balance_lc, 0) AS sap_balance, COALESCE(f.balance_lc, 0) AS finsight_balance,
       COALESCE(s.balance_lc, 0) - COALESCE(f.balance_lc, 0) AS variance
FROM tb_sap s
FULL OUTER JOIN tb_finsight f USING (company_code, gl_account, fiscal_year, fiscal_period)
WHERE COALESCE(s.balance_lc, 0) <> COALESCE(f.balance_lc, 0)
ORDER BY ABS(COALESCE(s.balance_lc, 0) - COALESCE(f.balance_lc, 0)) DESC;

-- 5. Open breaks by type and age bucket (daily dashboard)
SELECT break_type,
       CASE WHEN now() - detected_at < interval '4 hours' THEN '<4h'
            WHEN now() - detected_at < interval '24 hours' THEN '4-24h'
            WHEN now() - detected_at < interval '3 days'  THEN '1-3d' ELSE '>3d' END AS age_bucket,
       COUNT(*) AS breaks, SUM(ABS(amount_variance)) AS value_at_risk
FROM recon_break
WHERE status IN ('OPEN','ASSIGNED')
GROUP BY 1, 2 ORDER BY 1, 2;

-- 6. Timeliness: P95 lag per domain for yesterday vs tier SLA (ERR-RECON-006)
SELECT domain,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM accepted_at - sap_created_at) / 60) AS p95_minutes
FROM recon_record_status
WHERE accepted_at >= date_trunc('day', now() AT TIME ZONE 'Asia/Kolkata') - interval '1 day'
  AND accepted_at <  date_trunc('day', now() AT TIME ZONE 'Asia/Kolkata')
GROUP BY domain;

-- 7. AP subledger vs GL reconciliation accounts (DQ-043, ERR-RECON-007)
-- open_payables and gl_balance are views over the latest accepted payable / journalEntry records
SELECT p.company_code, p.reconciliation_account, p.open_total, g.balance_lc, p.open_total - g.balance_lc AS variance
FROM open_payables_by_account p
JOIN gl_balance_by_account g ON g.company_code = p.company_code AND g.gl_account = p.reconciliation_account
WHERE p.open_total <> g.balance_lc;
```

## 10. Data quality rules

Severity: **CRITICAL** = record (or whole GL document) blocked to DLQ; **HIGH** = business exception queue or quarantine, pipeline continues; **MEDIUM** = loaded with flag, ticket; **LOW** = logged and counted. Actions: BLOCK, BLOCK-DOC, QUARANTINE, PARK (2 cycles, then business exception), WARN, HALT-CC (stop one company code). Targets are the A4 thresholds for the rule's DAMA dimension.

| ID | Rule | Category | Domain(s) | Rule expression | Severity | Action | DAMA dimension | Target | Error code |
|---|---|---|---|---|---|---|---|---|---|
| DQ-001 | Business key present | Null / completeness | All | domain key (documentId+lineItemId, payableId, ...), companyCode, tenantId NOT NULL AND <> '' | CRITICAL | BLOCK | Completeness | > 99.5% | ERR-MAP-001 |
| DQ-002 | Mandatory dates present | Null / completeness | GL, AP, AR, BNK, SO | postingDate, documentDate (BNK valueDate, SO createdAt) NOT NULL | CRITICAL | BLOCK | Completeness | > 99.5% | ERR-MAP-001 |
| DQ-003 | Mandatory amounts present | Null / completeness | GL, AP, AR, BNK | amountLC, amountTC NOT NULL (0.00 allowed) | CRITICAL | BLOCK-DOC | Completeness | > 99.5% | ERR-MAP-001 |
| DQ-004 | Vendor master completeness | Null / completeness | AP | vendorName, vendorCountry, reconciliationAccount NOT NULL | HIGH | WARN (name default); QUARANTINE if reconciliationAccount null | Completeness | > 99.5% | ERR-MAP-001 |
| DQ-005 | Valid date | Format | All | SAP DATS is a real calendar date, 2000-01-01..2099-12-31, or 00000000 for optional fields | CRITICAL | Fix attempt, else BLOCK | Validity | > 99% | ERR-MAP-002 |
| DQ-006 | Currency code ISO 4217 | Format | GL, AP, AR, PO, SO, BNK | UPPER(code) IN iso4217 after typo table (RS -> INR) | CRITICAL | Fix, else BLOCK | Validity | > 99% | ERR-MAP-004 |
| DQ-007 | Vendor GSTIN format | Format | AP (AR: WARN) | gstin ~ `^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$` | HIGH | QUARANTINE vendor, continue | Validity | > 99% | ERR-MAP-016 |
| DQ-008 | GSTIN check digit | Format | AP, AR | SUBSTR(gstin,15,1) = mod36_checksum(SUBSTR(gstin,1,14)) | HIGH | QUARANTINE | Validity | > 99% | ERR-MAP-016 |
| DQ-009 | PAN format | Format | AP | pan ~ `^[A-Z]{5}[0-9]{4}[A-Z]$` AND SUBSTR(pan,4,1) IN ('A','B','C','F','G','H','J','L','P','T') | HIGH | QUARANTINE | Validity | > 99% | ERR-MAP-016 |
| DQ-010 | GSTIN contains PAN | Cross-field | AP | SUBSTR(gstin,3,10) = pan | HIGH | QUARANTINE | Consistency | 100% | ERR-MAP-016 |
| DQ-011 | GSTIN state = vendor region | Cross-field | AP | SUBSTR(gstin,1,2) = gst_state(LFA1.REGIO) | HIGH | QUARANTINE | Consistency | 100% | ERR-MAP-016 |
| DQ-012 | Amount range | Range | All amount fields | -999,999,999.99 <= x <= 999,999,999.99 | CRITICAL | BLOCK-DOC | Validity | > 99% | ERR-MAP-011 |
| DQ-013 | Fiscal period range | Range | GL, BUD (1-16); ML, FA (1-12) | INT(POPER) BETWEEN 1 AND 16 (12 for ML/FA) | CRITICAL | BLOCK | Validity | > 99% | ERR-MAP-012 |
| DQ-014 | Posting date within fiscal year | Range | GL | fy_start(GJAHR) - 1 month <= postingDate <= fy_end(GJAHR) + 1 month (Appendix C) | HIGH | Business exception | Validity | > 99% | ERR-MAP-012 |
| DQ-015 | No future posting date | Business rule | GL, AP, AR | postingDate <= current date (IST) | HIGH | Business exception | Validity | > 99% | ERR-MAP-020 (Appendix D: ERR-VAL-007) |
| DQ-016 | Document date plausible | Cross-field | GL, AP, AR | documentDate <= postingDate + 30 days (Appendix C) | HIGH | Business exception | Validity | > 99% | ERR-MAP-020 |
| DQ-017 | GL account mapped | Referential integrity | GL, AP, AR, BUD | glAccount / reconciliationAccount / costElement IN coa_map | HIGH | Business exception (GL owner) | Consistency | 100% | ERR-MAP-009 |
| DQ-018 | Cost centre valid on date | Referential integrity | GL, FA, BUD | costCentre IS NULL OR EXISTS cc WHERE id = costCentre AND validFrom <= postingDate <= validTo | HIGH | PARK | Consistency | 100% | ERR-MAP-003 |
| DQ-019 | Profit centre valid on date | Referential integrity | GL, CC, SO, FA | as DQ-018 for profitCentre | HIGH | PARK | Consistency | 100% | ERR-MAP-013 |
| DQ-020 | Partner and material exist | Referential integrity | AP, AR, PO, SO, ML, INV | vendorId / customerId / materialId EXISTS in master cache | HIGH | PARK | Consistency | 100% | ERR-MAP-021 |
| DQ-021 | Company code routable | Referential integrity | All | companyCode IN tenant_map | CRITICAL | HALT-CC | Consistency | 100% | ERR-MAP-008 |
| DQ-022 | Document balanced | Business rule | GL | SUM(amountLC) = 0.00 AND SUM(amountGC) = 0.00 GROUP BY documentId | CRITICAL | BLOCK-DOC | Accuracy | > 99.9% | ERR-MAP-010 |
| DQ-023 | Sign matches debit/credit | Cross-field | GL, AP, AR | (DEBIT AND amountLC >= 0) OR (CREDIT AND amountLC <= 0) OR isNegativePosting | CRITICAL | BLOCK-DOC | Accuracy | > 99.9% | ERR-MAP-010 |
| DQ-024 | Period vs calendar consistency | Cross-field | GL | p <= 12 => (YEAR, MONTH)(postingDate) = (calendarYear, calendarMonth); isSpecialPeriod <=> adjustmentPeriod IS NOT NULL | HIGH | Business exception | Consistency | 100% | ERR-MAP-012 |
| DQ-025 | GST component structure | Business rule | GL, AP, AR | all gst.* >= 0 AND NOT (igst > 0 AND cgst + sgst + utgst > 0) AND NOT (sgst > 0 AND utgst > 0) AND ABS(cgst - (sgst + utgst)) <= 0.01 | HIGH | Business exception (tax team) | Validity | > 99% | ERR-MAP-015 |
| DQ-026 | GST ties to tax lines | Business rule | GL | SUM(gst.* WHERE isItcEligible) per document = SUM(ABS(amountLC) WHERE taxComponent IS NOT NULL) | HIGH | Business exception | Accuracy | > 99.9% | ERR-MAP-015 |
| DQ-027 | Ageing bucket correct | Cross-field | AP, AR | ageingBucket = bucket(asOfDate - netDueDate) per Lookups L-02 | MEDIUM | Recompute, WARN | Accuracy | > 99.9% | ERR-MAP-006 |
| DQ-028 | Credit limit exceeded | Business rule | AR | creditUtilisationPct <= 100 OR creditLimit IS NULL | LOW | WARN, business alert to AR (not a data defect) | Validity | n/a (reported) | - |
| DQ-029 | Business key unique in batch | Uniqueness | All | COUNT(*) = 1 GROUP BY businessKey, changeSeq | HIGH | Keep highest changeSeq, log | Uniqueness | 100% | ERR-MAP-019 |
| DQ-030 | No conflicting duplicate in target | Uniqueness | All | 409 DUPLICATE_ENTRY with different payload hash = 0 | CRITICAL | Alert, no overwrite | Uniqueness | 100% | ERR-LOAD-004 |
| DQ-031 | Bank statement balances | Business rule | BNK | openingBalance + SUM(amount) = closingBalance per statement | CRITICAL | Hold statement | Accuracy | > 99.9% | ERR-MAP-022 |
| DQ-032 | Hierarchy integrity | Referential integrity | CC, PC | no cycle; every leaf reachable from root; depth <= 7 | HIGH | Cycle: reject version; orphan: UNASSIGNED + WARN | Consistency | 100% | ERR-MAP-017 |
| DQ-033 | Validity interval | Cross-field | CC, PC, FA | validFrom <= validTo AND no overlapping intervals per key | HIGH | BLOCK | Validity | > 99% | ERR-MAP-002 |
| DQ-034 | FX rate freshness | Timeliness | PO, SO, AR, AP | rateDate >= conversionDate - 4 days | MEDIUM | Load with fx.isStaleRate | Timeliness | < 1% of converted records stale | ERR-MAP-005 |
| DQ-035 | Delivered within SLA | Timeliness | All | finsightAcceptedAt - sapCreatedAt <= tier SLA (45 / 60 min; Tier 3 by 07:00) | MEDIUM | Alert (D6) | Timeliness | > 98% batches | ERR-RECON-006 |
| DQ-036 | Standard-price stock value | Business rule | ML | priceControl = STANDARD => ABS(SALK3 - LBKUM x STPRS / PEINH) <= 1.00 | MEDIUM | WARN | Accuracy | > 99.9% | ERR-MAP-022 |
| DQ-037 | GR within over-delivery tolerance | Range | PO | grQty <= orderedQty x (1 + EKPO.UEBTO / 100) unless EKPO.UEBTK = 'X' | MEDIUM | WARN | Validity | > 99% | ERR-MAP-022 |
| DQ-038 | Asset values consistent | Range | FA | accumulatedDepreciationLC <= acquisitionValueLC AND netBookValueLC >= 0 | HIGH | Business exception | Validity | > 99% | ERR-MAP-022 |
| DQ-039 | Text encoding | Format | All text fields | valid UTF-8, NFC, no control characters | LOW | Clean, WARN | Validity | > 99% | ERR-MAP-023 |
| DQ-040 | Unit of measure mapped | Referential integrity | PO, SO, ML, INV | T006.ISOCODE exists for unit | HIGH | BLOCK | Consistency | 100% | ERR-MAP-018 |
| DQ-041 | GSTIN unique across vendors | Uniqueness | AP | COUNT(DISTINCT vendorId) = 1 per active GSTIN | MEDIUM | WARN to AP (duplicate vendor / payment risk) | Uniqueness | 100% | ERR-MAP-016 |
| DQ-042 | No posting to blocked cost centre | Business rule | GL | costCentre.isActualPostingBlocked = false on postingDate | LOW | WARN | Consistency | 100% | - |
| DQ-043 | Subledger equals GL | Cross-field (cross-domain) | AP, AR | SUM(open amountLC) per companyCode, reconciliationAccount = GL balance of that account at asOfDate | HIGH | Break BRK-03, daily | Consistency | 100% | ERR-RECON-007 |

43 rules: null/completeness 4, format 6, range 5, referential integrity 7, cross-field 8, business rule 8, uniqueness 3, timeliness 2. Error codes: Appendix J ERR-MAP-001..006 and ERR-RECON-001..003; D4 registry extensions ERR-MAP-007..023 and ERR-RECON-004..009 (D4 section 3 holds the master list).

## 11. Data quality scorecard (DAMA dimensions)

| Dimension | Measurement (A4) | Computation | Target | Rules |
|---|---|---|---|---|
| Completeness | % records with no null mandatory fields | 1 - (records failing DQ-001..004) / records validated | > 99.5% | DQ-001..004 |
| Accuracy | % records whose source and target values match after transformation | 1 - (amount/attribute breaks BRK-03/04 records + DQ-022/023/026/027/031/036 failures) / records | > 99.9% | DQ-022, 023, 026, 027, 031, 036; section 3 |
| Consistency | % cross-references that resolve | resolved references / total references (GL->CC, GL->PC, GL->account, PO->vendor, SO->customer) | 100% | DQ-010, 011, 017..021, 024, 032, 040, 042, 043 |
| Timeliness | % extraction batches completing within SLA window | batches within tier SLA / batches | > 98% | DQ-034, 035 |
| Validity | % records passing all validation rules | records with no CRITICAL/HIGH validity failure / records | > 99% | DQ-005..009, 012..016, 025, 028, 033, 037..039 |
| Uniqueness | % records with unique business keys in target | 1 - (duplicate keys in target) / records | 100% | DQ-029, 030, 041 |

Scores are computed daily per domain and company code in `recon_db` and shown on the daily dashboard and the D6 data quality panel. A dimension below target for 2 consecutive days opens a P3 problem ticket for the FDE.

## 12. Data lineage and audit trail

| Element | Design |
|---|---|
| Lineage block on every record | `lineage.sapDocumentNumber`, `companyCode`, `fiscalYear`, `lineItem`, `extractionBatchId`, `kafkaOffset` (`topic:partition:offset`), `transformVersion`, `finsightRecordId` (returned by FinSight, written back to the audit store) |
| Correlation | One UUID v4 `X-Correlation-ID` per extraction request, propagated through Kafka headers, logs (12 mandatory fields, D6) and W3C traceparent |
| Wire tap | Each stage publishes an audit event to `integration.audit.v1`: stage, record key, payload SHA-256, status, error code, timestamp. No payload bodies in the event; bodies stay in S3 |
| Audit store | PostgreSQL (13 months hot, partitioned by month) + S3 `mer-int-audit-aps1` (raw package, transformed batch, FinSight response, recon reports) with Object Lock compliance mode, 8-year retention (Companies Act 2013 s.128), SSE-KMS, ap-south-1 only |
| Tamper evidence | Daily manifest per bucket prefix listing object keys and SHA-256, itself hashed with the previous day's manifest hash (hash chain) |
| Trace query | From a FinSight figure: `finsightRecordId` -> `recon_record_status` -> lineage -> raw message in S3 (by kafkaOffset/batch) -> SAP document (FB03 with BUKRS/BELNR/GJAHR). Target time: under 5 minutes per record for an auditor using the ops UI |
| Access | Internal Audit gets a read-only role on audit tables and reports; DLQ payload access and replays are logged as audit events |

## 13. Error code mapping

| Code | Meaning (Appendix J) | Raised when | Default action |
|---|---|---|---|
| ERR-RECON-001 | Record count mismatch between source and target | Completeness equation variance <> 0; BRK-01, BRK-02 | Break report, investigation workflow (section 7) |
| ERR-RECON-002 | Checksum variance exceeds tolerance threshold | Amount totals, key or key-amount hash differ; BRK-03, BRK-04, BRK-07 (tolerance INR 0.00) | Break report, escalate to data steward |
| ERR-RECON-003 | Referential integrity violation in target | Orphan reference, 422 REFERENTIAL_INTEGRITY after load; BRK-06 | Identify missing master data, trigger master data resync (AR-03) |
| ERR-RECON-004 (D4) | Daily recon job not completed by 08:00 IST | `recon_daily` DAG late or failed | Airflow re-run, alert so breaks can still be cleared by T+1 09:00 |
| ERR-RECON-005 (D4) | Orphan record in target (in FinSight, not in SAP) | BRK-02, BRK-08 | Break report; trace lineage via `finsightRecordId` |
| ERR-RECON-006 (D4) | Timeliness SLA breach | DQ-035 below target or P95 above tier SLA | Report in timeliness dimension, alert (D6) |
| ERR-RECON-007 (D4) | Cross-domain consistency variance | Subledger vs GL (DQ-043), intercompany pairs | Break report to GL/AP/AR owner |
| ERR-RECON-008 (D4) | Trial balance variance | Monthly TB comparison non-zero (BRK-09) | Drill down, audit report entry |
| ERR-RECON-009 (D4) | Tenant contamination | Record found in wrong tenant (BRK-10) | P1, stop Loader for tenant |

## 14. Open items

| ID | Item | Owner |
|---|---|---|
| OI-R1 | FinSight trial balance export (API or scheduled CSV) for the monthly independent read-back; daily read-back sample if FinSight offers a query API | Marcus Wei |
| OI-R2 | Custom CDS Z_C_GLTRIALBALANCE for SAP-side TB (or use of standard I_GLAccountBalance-type views) | Priya Deshmukh |
| OI-R3 | Data steward names per domain and company code for break assignment | Ananya Krishnan's finance team |

## 15. References

- DAMA International, *DAMA-DMBOK: Data Management Body of Knowledge*, 2nd ed. (data quality dimensions).
- Hohpe, G. and Woolf, B., *Enterprise Integration Patterns* (Wire Tap, Dead Letter Channel, Idempotent Receiver).
- Google, *Site Reliability Engineering* (alerting on symptoms, escalation).
- SAP Help Portal: Universal Journal (ACDOCA), G/L account balances (FAGLB03), ODP extraction, GST for India.
- Companies Act 2013, s.128 (books of account, 8-year retention); GSTN GSTIN format.
