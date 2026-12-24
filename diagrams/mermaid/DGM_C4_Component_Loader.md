# DGM_C4_Component_Loader - C4 Level 3: FinSight Loader

The Loader turns ready records into FinSight batch calls (max 1,000 records or 5 MB) and is the idempotent receiver boundary. Kafka offsets are committed only after FinSight returns 2xx/202 or the record is parked in the DLQ.
Rate limiting uses a static per-domain share of the 600 req/min tenant limit (480 req/min normal load + 60 req/min retry budget = 540, 60 req/min headroom) and reacts to X-RateLimit-* and Retry-After headers.

```mermaid
flowchart TB
  ready["Kafka finsight.ready.domain.v1"]
  subgraph LD["FinSight Loader - container, Python 3.12 on EKS"]
    cons["Ready Consumer<br/>per-domain consumer group"]
    asm["Batch Assembler<br/>max 1,000 records / 5 MB,<br/>flush 10 s, one tenant per batch"]
    idem["Idempotency Manager<br/>SHA-256 key, 7-day store"]
    tok["Token Manager<br/>client credentials, refresh at 80% TTL"]
    rl["Rate Limiter<br/>token bucket per tenant and domain"]
    cb["Circuit Breaker<br/>per tenant"]
    http["HTTP Client<br/>5 s connect, 30 s read, TLS 1.3"]
    resp["Response Handler + Error Classifier<br/>Appendix B codes to CLS-*"]
    retry["Retry Scheduler<br/>jittered backoff, base 2 s, cap 300 s"]
    st["Batch Status Tracker<br/>webhooks + GET batches/batchId"]
    lw["Lineage Writer<br/>finsightRecordId"]
    dlqp["DLQ Publisher"]
  end
  ctl[("integration_control")]
  sm["Secrets Manager"]
  auth["auth.finsight.zetheta.com/oauth2/token"]
  fin["FinSight API v2"]
  dlq["Kafka dlq.domain.v1"]
  aud["Kafka integration.audit.v1"]

  ready --> cons --> asm --> idem
  idem -->|"new or changed"| rl
  idem -->|"seen, same hash: skip"| lw
  idem <--> ctl
  rl --> cb --> http
  tok --> http
  sm -.-> tok
  tok --> auth
  http --> fin
  http --> resp
  resp -->|"202 accepted"| st
  resp -->|"transient"| retry --> rl
  resp -->|"permanent / exhausted"| dlqp --> dlq
  st --> lw --> aud
  st <--> ctl
```
