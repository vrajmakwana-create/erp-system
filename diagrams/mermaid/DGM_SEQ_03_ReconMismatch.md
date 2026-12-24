# DGM_SEQ_03_ReconMismatch - Sequence 3: reconciliation mismatch resolution

The daily recon for MC01 period 001 finds FinSight one document short. Lineage shows the record was parked in the DLQ, so it is replayed and the break closes automatically; amount breaks without a lineage explanation go to the GL owner.
Target: zero unexplained breaks by T+1 09:00 IST.

```mermaid
sequenceDiagram
  autonumber
  participant AF as MWAA recon DAG
  participant RS as Reconciliation Service
  participant AG as SAP Extraction Agent
  participant FS as FinSight API
  participant DB as recon_db
  participant LD as FinSight Loader
  participant GL as GL Owner
  participant IA as Dr. Kulkarni

  AF->>RS: 05:30 run daily recon MC01 FY2025-26 P001
  RS->>AG: job: totals from Z_C_GLTRIALBALANCE for MC01 GJAHR 2025 period 001
  AG-->>RS: 48,212 docs, Dr 1,284,551,902.40 = Cr 1,284,551,902.40
  RS->>FS: totals query TNT-MER-MC01 fiscalYear FY2025-26 period 1
  FS-->>RS: 48,211 docs, Dr 1,284,512,402.40
  RS->>DB: compare by business key and hash
  DB-->>RS: missing MC01-2025-1900045123, Dr 39,500.00
  RS->>DB: lineage lookup for missing key
  DB-->>RS: status DLQ, CLS-DQ-02, GL account 4400100 missing at load time
  RS->>LD: replay request for 1 record, same Idempotency-Key
  LD->>FS: POST journal-entries:batch
  FS-->>LD: 202 Accepted
  RS->>FS: re-query totals
  FS-->>RS: 48,212 docs, Dr/Cr match
  RS->>DB: break auto-resolved, reason recorded
  alt break not explained by lineage
    RS->>GL: exception case with SAP doc, amounts, hashes
    GL-->>RS: root cause and sign-off
  end
  RS->>IA: T+1 09:00 report, 0 open breaks, 1 auto-resolved
```
