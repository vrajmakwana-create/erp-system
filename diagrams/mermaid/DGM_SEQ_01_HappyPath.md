# DGM_SEQ_01_HappyPath - Sequence 1: happy path end-to-end GL delta sync

One GL delta cycle for MC01 from ODP poll to FinSight confirmation. The delta token moves forward only after Kafka has durably accepted the package (step 7), so a crash at any earlier point repeats the same delta.
Correlation ID and W3C traceparent are created in step 1 and travel through every hop.

```mermaid
sequenceDiagram
  autonumber
  participant SCH as Agent Scheduler
  participant AG as SAP Extraction Agent
  participant GW as SAP Gateway ODP
  participant IG as Ingestion Gateway
  participant K as Amazon MSK
  participant TE as Transformation Engine
  participant LD as FinSight Loader
  participant FS as FinSight API
  participant AU as Audit / Recon

  SCH->>AG: 10:30 GL slot, not in blackout, create BATCH-GL-202504151030-001
  AG->>GW: GET ZFI_GL_JOURNALENTRY_ODP_SRV ... ?!deltatoken=T41
  GW-->>AG: 200, 1,120 rows, delta link T42
  AG->>AG: fingerprint matches, compute control totals, gzip
  AG->>IG: POST /ingest/gl (mTLS, X-Batch-ID, X-Correlation-ID)
  IG->>K: produce sap.raw.gl.v1 per document, acks=all
  K-->>IG: offsets committed on 2 of 3 replicas
  IG-->>AG: 201 accepted, 448 documents
  AG->>IG: PUT delta token T42 for SRC-001
  IG->>K: produce control totals to integration.recon.v1
  K->>TE: consume sap.raw.gl.v1
  TE->>TE: route MC01 to TNT-MER-MC01, apply MAP-GL, DQ rules, lineage
  TE->>K: produce finsight.ready.gl.v1 + wire tap integration.audit.v1
  K->>LD: consume finsight.ready.gl.v1
  LD->>LD: assemble up to 1,000 lines, Idempotency-Key per record, rate token
  LD->>FS: POST /tenants/TNT-MER-MC01/journal-entries:batch
  FS-->>LD: 202 Accepted, batchId FS-88213
  LD->>K: commit offsets
  FS-->>IG: webhook batch.completed FS-88213
  IG->>LD: forward event
  LD->>AU: finsightRecordId per line to integration.audit.v1
  AU->>AU: batch recon: count and Dr/Cr totals match, status GREEN
```
