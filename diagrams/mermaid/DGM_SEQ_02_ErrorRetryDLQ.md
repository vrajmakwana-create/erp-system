# DGM_SEQ_02_ErrorRetryDLQ - Sequence 2: retry, circuit breaker and dead letter

A FinSight 503 during load triggers linear 60 s retries, then the per-tenant circuit opens while Kafka holds the data. A separate record with an unknown cost centre (422 REFERENTIAL_INTEGRITY) goes straight to the business exception queue and is replayed after the master data sync.
Classes: CLS-TRN-03 for 503, CLS-DQ-02 for 422.

```mermaid
sequenceDiagram
  autonumber
  participant K as Amazon MSK
  participant LD as FinSight Loader
  participant CB as Circuit Breaker TNT-MER-MC02
  participant FS as FinSight API
  participant DLQ as dlq.ap.v1 + DLQ index
  participant BX as Business Exception Queue
  participant OPS as FDE on-call

  K->>LD: consume finsight.ready.ap.v1 batch of 1,000
  LD->>CB: allow call?
  CB-->>LD: closed
  LD->>FS: POST /tenants/TNT-MER-MC02/payables:batch
  FS-->>LD: 503 SERVICE_UNAVAILABLE
  loop up to 5 attempts, 60 s apart
    LD->>FS: retry with same Idempotency-Key
    FS-->>LD: 503
  end
  LD->>CB: record failures
  CB-->>LD: OPEN for 60 s, ALR raised P2
  Note over LD,K: offsets not committed, Kafka retains data 7 days
  CB-->>LD: HALF-OPEN after 60 s, 3 probe calls
  LD->>FS: probe POST payables:batch
  FS-->>LD: 202 Accepted, batchId FS-90412
  CB-->>LD: 3 successes, CLOSED
  FS-->>LD: webhook batch.completed, 999 accepted, 1 rejected 422 REFERENTIAL_INTEGRITY
  LD->>BX: rejected record, CLS-DQ-02, cost centre MC02-4410 unknown
  LD->>K: commit offsets
  BX->>OPS: Teams notification to AP owner
  OPS->>OPS: confirm SRC-004 cost centre sync loaded MC02-4410
  OPS->>LD: replay record from Ops UI
  LD->>FS: POST payables:batch, same Idempotency-Key
  FS-->>LD: 202 Accepted
  Note over LD,DLQ: a record that still fails after max attempts goes to dlq.ap.v1 with error code and payload pointer
```
