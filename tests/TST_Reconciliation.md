| Field | Value |
|---|---|
| Document ID | D7-TST-REC |
| Title | Reconciliation Test Scenarios TST-REC-001 to TST-REC-002 |
| Version | v1.0 |
| Date | Project Day 11 |
| Author | `Vinet Kakadea` |
| Status | Draft for review |

Parent document: [D7 Integration Testing Plan](../docs/D7_Integration_Testing_Plan_v1.md). Requirement IDs from D0; error and alert IDs from D4. Common preconditions CP-1..CP-5 from [TST_Functional.md](TST_Functional.md) apply. TST-REC-003 (end-to-end audit lineage) is in [TST_Additional.md](TST_Additional.md). Reconciliation rules and DQ rules are defined in D5 (`docs/D5_*`, rule IDs DQ-NNN); the report layout follows Appendix D.

Default environment: **QAS**. Fault injection for reconciliation uses the QAS-only feature flag `test.fault.enabled` in the Transformation Engine; the flag is absent from the PRD Helm values file and blocked by an Argo CD policy check.

---

## TST-REC-001 Deliberate INR 1.50 discrepancy

| Field | Value |
|---|---|
| Appendix G ID | TST-REC-001 |
| Objective | A INR 1.50 difference on one line is detected as a break, alerted and logged with enough detail to fix it. A missing record is detected as a count break. |
| Requirements | FR-19, FR-27, NFR-21, NFR-24 |
| Error codes | ERR-RECON-002 (checksum variance), ERR-RECON-001 (count mismatch), ERR-RECON-005 (orphan in target), ERR-RECON-004 (recon job late); ALR-004, ALR-027 |
| Priority | P1 |
| Preconditions | Recon tolerance for amounts = INR 0.00 (D5). Alert routing for recon BREAK = P2 (MON-006). |
| Test data | Batch of 1,000 GL lines MC01; flag `test.fault.amount_offset={"lineKey":"MC01-2025-100004711-002","delta":"1.50"}` adds INR 1.50 to `amountLC` of one credit line after transformation. Second run: flag `test.fault.drop_record` drops one line before load. Third run: a record written directly to the SBX tenant via platform admin API with no SAP source (simulates a reversal not propagated). |
| Automation | pytest; unit oracle `test_inr_1_50_discrepancy_detected` in `tests/automation/test_transformations.py`. |

**Steps**
1. Run batch with `amount_offset` fault; let `recon_batch` run (triggered on `batch.completed` webhook).
2. Read `recon_db.recon_result` and `recon_break` rows; check Grafana MON-006, Teams channel, PagerDuty.
3. Run second batch with `drop_record` fault; third run with the orphan target record.
3a. Pause the `recon_eod_full` DAG until 08:05 IST.
4. Correct: replay the affected line from S3 raw (DLQ/replay tool) and re-run recon.

**Expected result / pass criteria**
- Run 1: status `BREAK`; ERR-RECON-002 with source credit checksum vs target credit checksum differing by exactly INR 1.50; debit-credit balance variance in target INR 1.50; break row identifies `lineKey`, SAP document `0100004711`, batch ID, source HSL, target amountLC.
- Detection within the batch recon run (<= 5 minutes after `batch.completed`); ALR-004 (P2) fires within 5 minutes; MON-006 shows BREAK with variance amount.
- Run 2: ERR-RECON-001, count source 1,000 vs target 999, missing key listed.
- Run 3: ERR-RECON-005 lists the orphan `finsightRecordId` with no lineage to SAP.
- Delayed EOD recon: ERR-RECON-004 and ALR-027 (P2) at 08:00 IST; Airflow re-run completes before 09:00.
- After correction both batches show `RECONCILED`; break history kept (not overwritten) for audit.

---

## TST-REC-002 GL entry references non-existent cost centre

| Field | Value |
|---|---|
| Appendix G ID | TST-REC-002 |
| Objective | An orphan cost-centre reference is caught by the referential-integrity check, held (not loaded), routed to the right owner, and released after master-data resync. |
| Requirements | FR-12, FR-13, FR-19 |
| Error codes / classes | ERR-MAP-003, ERR-MAP-013 (profit centre variant), ERR-LOAD-012 (`RESOURCE_NOT_FOUND` 404), ERR-LOAD-014 (`REFERENTIAL_INTEGRITY` 422), ERR-RECON-003; CLS-DQ-02; RP-PARK; ALR-024 |
| Priority | P1 |
| Preconditions | Cost centre `MC01PL0177` created in S4Q at 10:00 (after the 05:00 master sync) so it exists in SAP but not yet in FinSight or in the transformer's master cache. Second case: cache refreshed but FinSight call for the cost centre deliberately suppressed, so FinSight returns 422. |
| Test data | 12 GL lines posted to `MC01PL0177` (case A), 3 lines in case B. |
| Automation | pytest integration; Airflow on-demand `md_costcentre_daily`; BEQ checked via ops UI API. |

**Steps**
1. Post the 12 lines; run GL delta.
2. Check transformer result (ERR-MAP-003) and BEQ entry; check notification to GL/controlling owner (Teams + email).
3. Verify the orphan watcher triggers on-demand master resync of SRC-004 and auto-replays held records.
4. Case B: load with cost centre missing only in FinSight; observe 422 REFERENTIAL_INTEGRITY handling and RI recon check.

**Expected result / pass criteria**
- Case A: 12/12 lines parked with ERR-MAP-003 (RP-PARK); 0 loaded before master data exists; on-demand master resync of SRC-004 triggered automatically; parked lines re-evaluated within 30 minutes after the master-data sync event and loaded. Per D0 FR-13, if master data is still missing after 2 cycles the lines move to the Controlling BEQ and the owner is notified (Teams `#fin-co-exceptions`); unacknowledged after 1 business day -> ALR-024.
- Variant: 2 lines with an unknown profit centre -> ERR-MAP-013, same flow.
- Case B: FinSight 422 `REFERENTIAL_INTEGRITY` -> ERR-LOAD-014 (CLS-DQ-02), records parked (no blind retry), master sync to DST-004 triggered; one call returning 404 `RESOURCE_NOT_FOUND` -> ERR-LOAD-012, same handling; RI recon check reports ERR-RECON-003 listing `MC01PL0177`; after resync, replay loads 3/3.
- No orphan reference exists in target after the test (RI query count = 0).
