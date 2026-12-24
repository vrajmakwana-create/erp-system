# DGM_DFD_01_RealTimeODPDelta - Data flow 1: near-real-time ODP delta (Tier 1 and Tier 2)

Every 30 minutes per provider (staggered offsets :00 GL to :21 Inventory) the agent pulls the ODP delta, pushes it to the Ingestion Gateway and only advances the delta token after a durable Kafka write.
Applies to SRC-001, 002, 003, 006, 007, 008, 010, 012. Target P95 freshness: Tier 1 45 min, Tier 2 60 min.

```mermaid
flowchart LR
  A["SAP ODQ delta queue<br/>CDS provider, e.g. GL"] -->|"1. GET ...?!deltatoken=T(n)<br/>50,000-row packages, $skiptoken"| B["SAP Extraction Agent"]
  B -->|"2. gzip NDJSON + control totals<br/>Batch ID, Correlation ID, schema fingerprint"| C["Ingestion Gateway"]
  C -->|"3a. raw package"| S3R[("S3 mer-int-raw-aps1")]
  C -->|"3b. one message per document<br/>key companyCode-documentKey"| K1["sap.raw.gl.v1"]
  C -->|"3c. message over 1 MB: pointer only"| S3C[("S3 mer-int-claimcheck-aps1")]
  C -->|"4. ack after acks=all"| B
  B -->|"5. persist T(n+1)"| CTL[("integration_control<br/>delta_token")]
  K1 -->|"6. consume"| D["Transformation Engine<br/>gl consumer group"]
  D -->|"7. mapped, validated, lineage"| K2["finsight.ready.gl.v1"]
  D -->|"7w. wire tap"| AUD["integration.audit.v1"]
  K2 -->|"8. consume, batch 1,000"| E["FinSight Loader"]
  E -->|"9. POST journal-entries:batch<br/>Idempotency-Key"| F["FinSight TNT-MER-MC0x"]
  F -->|"10. 202 + batchId, later webhook"| E
  E -->|"11. finsightRecordId"| AUD
  AUD --> R["Reconciliation Service"]
```
