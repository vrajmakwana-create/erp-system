# DGM_DFD_04_ReconciliationAudit - Data flow 4: reconciliation and audit lineage

Three-way reconciliation per batch (counts, debit/credit and amount control totals, record hashes) and daily per company code and period. Every record's lineage block is written to `recon_db` and to the Object Lock audit bucket (8 years).
Reports reach Dr. Kulkarni by T+1 09:00 IST; detail rules in D5 (Reconciliation and Data Quality).

```mermaid
flowchart LR
  A["SAP Extraction Agent<br/>control totals per batch:<br/>count, sum HSL Dr/Cr"] -->|"integration.recon.v1"| R["Reconciliation Service"]
  T["Transformation Engine<br/>wire tap per record"] -->|"integration.audit.v1"| R
  L["FinSight Loader<br/>accepted / rejected, finsightRecordId"] -->|"integration.audit.v1"| R
  F["FinSight<br/>batch status + totals query"] -->|"pull"| R
  S["SAP independent totals<br/>custom CDS Z_C_GLTRIALBALANCE"] -->|"daily 05:30 via agent job"| R
  R -->|"lineage rows, recon results"| DB[("recon_db")]
  R -->|"immutable lineage files + reports"| AU[("S3 mer-int-audit-aps1<br/>Object Lock compliance, 8 years")]
  R -->|"break: missing record"| RP["Auto replay from raw store"]
  R -->|"break: amount mismatch"| EX["Exception case to GL owner"]
  R -->|"daily report by 09:00"| AUD["Dr. Kulkarni / Finance Controller"]
  R -->|"metrics"| G["Grafana recon panels"]
```
