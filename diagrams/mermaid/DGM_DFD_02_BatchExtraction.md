# DGM_DFD_02_BatchExtraction - Data flow 2: nightly bulk / Tier 3 batch extraction

MWAA starts the Tier 3 DAG at 05:00 IST (after the 01:00-04:30 SAP batch window and the 04:45 backlog catch-up). Master data loads first so that transactional records do not fail referential checks.
Applies to SRC-004 Cost Centre, SRC-005 Profit Centre, SRC-009 Fixed Assets, SRC-011 Budget vs Actual. Target: visible in FinSight by 07:00 IST.

```mermaid
flowchart TB
  M["MWAA DAG tier3_daily<br/>05:00 IST, checks blackout and maintenance calendar"] -->|"1. create jobs"| J[("integration_control<br/>job queue")]
  J -->|"2. GET /agent/jobs"| A["SAP Extraction Agent"]
  A -->|"3a. CDS full/delta OData"| S["SAP Gateway<br/>I_CostCenter, I_ProfitCenter,<br/>I_FixedAsset, Z_C_COBUDGETACTUAL"]
  A -->|"3b. RFC/BAPI hierarchy read<br/>SETNODE/SETLEAF groups"| R["SAP RFC via JCo"]
  A -->|"4. chunks of 10,000 rows, gzip"| G["Ingestion Gateway"]
  G -->|"5. chunk files"| C[("S3 mer-int-claimcheck-aps1")]
  G -->|"6. claim-check pointer messages"| K["sap.raw.costcentre.v1 ... budget.v1"]
  K --> T["Transformation Engine<br/>hierarchy flattening, effective dating"]
  T --> KR["finsight.ready.domain.v1"]
  KR --> L["FinSight Loader"]
  L -->|"7a. PUT cost-centres/id and POST :batch<br/>master data first"| F["FinSight"]
  L -->|"7b. POST fixed-assets, budget-actuals :batch"| F
  M -->|"8. 06:45 sensor: all batches completed?"| J
  M -->|"9. trigger daily recon"| REC["Reconciliation Service"]
  M -->|"10. late: ALR to ops, CFO banner"| N["PagerDuty / Teams"]
```
