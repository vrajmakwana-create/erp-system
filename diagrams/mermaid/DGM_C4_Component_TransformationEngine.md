# DGM_C4_Component_TransformationEngine - C4 Level 3: Transformation Engine

One Deployment and Kafka consumer group per domain (bulkhead), all sharing this component layout. The Content-Based Router chooses the mapping set (MAP-*) by domain, document type and company code, and resolves the FinSight tenant.
Every outcome leaves on exactly one channel: `finsight.ready.{domain}.v1`, `dlq.{domain}.v1` or the business exception queue, plus a wire-tap copy to `integration.audit.v1`.

```mermaid
flowchart TB
  raw["Kafka sap.raw.domain.v1"]
  subgraph TE["Transformation Engine - container, Python 3.12 on EKS"]
    cons["Raw Consumer<br/>manual offset commit after produce"]
    deser["Avro Deserialiser<br/>Glue Schema Registry client"]
    cc["Claim Check Resolver<br/>fetch S3 payload if pointer"]
    router["Content-Based Router<br/>domain, BLART, BUKRS to tenant"]
    map["Mapping Executor<br/>MAP-domain-NNN, versioned"]
    fisc["Fiscal Period + Currency Rules<br/>V3 periods, HSL/WSL/KSL as-is,<br/>TCURR type M"]
    ref["Reference Data Cache<br/>GL accounts, cost/profit centres,<br/>tenant map, refresh 15 min"]
    dq["DQ Validator<br/>DQ-NNN rules, GST fields intact"]
    lin["Lineage Enricher<br/>lineage block + transformVersion"]
    cls["Error Classifier<br/>CLS-* classes"]
    prod["Producer<br/>idempotent, acks=all"]
    tap["Wire Tap Publisher"]
    tel["Telemetry<br/>OTel spans, metrics, JSON logs"]
  end
  ready["Kafka finsight.ready.domain.v1"]
  dlq["Kafka dlq.domain.v1 + DLQ index"]
  bex["Business exception queue<br/>GL/AP/AR owners"]
  aud["Kafka integration.audit.v1"]

  raw --> cons --> deser --> cc --> router --> map
  map --> fisc
  fisc --> dq
  ref -.-> map
  ref -.-> dq
  dq -->|"pass"| lin --> prod
  dq -->|"fail"| cls
  deser -->|"schema error"| cls
  cls -->|"CLS-DQ-*"| bex
  cls -->|"CLS-PRM-* / exhausted"| dlq
  prod --> ready
  prod --> tap --> aud
  tel -.-> cons
```
