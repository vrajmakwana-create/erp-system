# D1 - Integration Architecture Document

| Field | Value |
|---|---|
| Document ID | D1 |
| Title | Integration Architecture: SAP S/4HANA (Meridian Manufacturing) to Zetheta FinSight 4.2 |
| Project | 493560B |
| Version | v1.0 |
| Date | Project Day 3 |
| Author | `Vinet Kakadea`, Forward Deployed Engineer (FDE), Zetheta |
| Status | First complete draft, for review by Rajesh Venkataraman, Priya Deshmukh, Marcus Wei |
| Related | D0 `D0_Requirements_v1.md`, D1a `D1a_Risk_Register_v1.md`, D1b `D1b_Technology_Stack_Justification_v1.md`, D2 (API specification), D3 (transformation), D4 (error handling), D5 (reconciliation), D6 (monitoring), D7 (test plan), D8 (runbook), D9 (stakeholder communication) |

## Contents

1. Executive overview
2. Architecture principles
3. System context (C4 Level 1)
4. Containers (C4 Level 2)
5. Components (C4 Level 3)
6. Integration patterns (Hohpe EIP)
7. Data flows
8. Sequence diagrams
9. Technology stack
10. Network architecture
11. Capacity calculation and deployment architecture
12. Scalability for the 5x festival spike
13. Security architecture and SAP impact
14. How each B8.3 constraint is honoured
15. Schema change detection
16. Extensibility to other ERPs
17. Risk summary
18. Requirements traceability
19. References

Diagram sources are in `diagrams/mermaid/` (Mermaid, rendered to `diagrams/png/`) and `diagrams/drawio/` (C4 L1, L2 and L3, network and deployment; PNG exports `diagrams/png/<name>_drawio.png`). The Mermaid blocks below are copies of those files.

---

## 1. Executive overview

Meridian's CFO sees SAP figures about 24 hours late. This design moves GL, payables, receivables and bank data into Zetheta FinSight within 45 minutes (P95) of posting, operational data (material ledger, purchase and sales orders, inventory) within 60 minutes, and master and planning data by 07:00 IST every day.

The design is a hybrid. A small agent inside the Pune data centre reads SAP's own change queue (ODP delta) every 30 minutes per data area through standard SAP Gateway services, and once a day pulls the slower-moving master and budget data. Data crosses a private link (MPLS to AWS Direct Connect) into an integration environment in AWS Mumbai, where it is buffered in Kafka, converted to FinSight's format, checked and loaded through FinSight's API. Every record carries its SAP document number through to its FinSight record ID, and an independent reconciliation compares SAP, the pipeline and FinSight every batch and every day.

Key properties:

- **SAP is protected.** At most 40 of the 50 allowed RFC/HTTP sessions, ODP polling no more often than every 30 minutes per provider, nothing during the 01:00-04:30 IST batch window, no direct table reads, a display-only technical user.
- **Nothing is lost.** The ODP delta token only moves forward after Kafka has stored the data on 2 of 3 replicas; failures are retried, parked in a dead letter queue and replayed with the same idempotency key, so FinSight never gets duplicates.
- **Auditable.** Lineage and reconciliation evidence is kept immutable for 8 years in S3 Object Lock. Target: zero unexplained breaks by T+1 09:00 IST.
- **Sized for 10x.** Today's 2.1M transactions per month need a fraction of the provisioned capacity; the design handles 10x (700,000 transactions/day) by adding pods and nodes, and a 5x festival spike without any change.
- **In India only.** Pune DC, AWS ap-south-1 (Mumbai), DR in ap-south-2 (Hyderabad).

## 2. Architecture principles

| ID | Principle | Consequence in this design |
|---|---|---|
| AP-01 | SAP stability first | Supported interfaces only (CDS + ODP via SAP Gateway, released BAPIs); concurrency and bandwidth governors in the agent; Basis owns the calendar |
| AP-02 | Decouple source and target speeds | Kafka (MSK) buffers 7 days, so SAP extraction never waits for FinSight and vice versa |
| AP-03 | At-least-once transport, exactly-once effect | Idempotent producer, idempotency keys on every FinSight write, offsets committed after success |
| AP-04 | Isolate by domain (bulkhead) | One topic set, consumer group, Deployment and rate-limit quota per domain; a GL failure does not stop AP |
| AP-05 | Outbound-only from the data centre | Agent pulls jobs and pushes data; no inbound firewall rules into the Pune DC |
| AP-06 | Evidence by default | Lineage block on every record, wire tap to an immutable audit store, reconciliation as a service |
| AP-07 | Contracts are versioned | Avro schemas with BACKWARD compatibility, `$metadata` fingerprints, versioned mappings (`transformVersion`), API path `/api/v2` |
| AP-08 | Managed services in-region | MSK, RDS, MWAA, S3, AMP, OpenSearch in ap-south-1 reduce operational load; nothing leaves India |
| AP-09 | Least privilege everywhere | Display-only SAP role, per-service IAM roles, scoped OAuth clients, per-bucket KMS keys |
| AP-10 | Design for 10x, pay for 1x | Horizontal scaling by consumer lag (KEDA) and node autoscaling; partitions sized for 10x up front |

## 3. System context (C4 Level 1)

Source: `diagrams/mermaid/DGM_C4_SystemContext.md`, `diagrams/drawio/DGM_C4_SystemContext.drawio`, PNG `diagrams/png/DGM_C4_SystemContext.png`.

```mermaid
flowchart LR
  cfo["Ananya Krishnan<br/>CFO<br/>[Person]"]
  fatima["Fatima Al-Hassan<br/>Mfg Operations Director<br/>[Person]"]
  audit["Dr. Sanjay Kulkarni<br/>Head of Internal Audit<br/>[Person]"]
  ops["FDE on-call / Integration Ops<br/>[Person]"]
  basis["Priya Deshmukh<br/>SAP Basis Admin<br/>[Person]"]

  sap["SAP S/4HANA 2023 FPS02<br/>PRD client 500, Pune DC<br/>FI/CO, MM, SD, FI-AA, Bank<br/>[Software System]"]
  int["Meridian-FinSight Integration Platform<br/>Hybrid ODP delta + nightly bulk<br/>Pune DC agent + AWS ap-south-1<br/>[Software System - in scope]"]
  fin["Zetheta FinSight 4.2<br/>Tenants TNT-MER-MC01/02/03<br/>AWS ap-south-1<br/>[Software System]"]
  aad["Azure AD<br/>SSO for Grafana / Ops UI<br/>[Software System]"]
  mon["Nagios + Grafana<br/>Client monitoring<br/>[Software System]"]
  page["PagerDuty + MS Teams + Email<br/>[Software System]"]
  snow["Snowflake DW<br/>[Software System - later phase]"]
  sfdc["Salesforce CRM<br/>[Context only]"]
  mes["Siemens Opcenter MES<br/>[Context only]"]

  sap -->|"ODP delta OData + RFC/BAPI<br/>HTTPS 44300, SNC 3300"| int
  int -->|"REST JSON batches DST-001..012<br/>OAuth 2.0, HTTPS 443"| fin
  fin -->|"Webhooks batch.completed / batch.failed"| int
  aad -->|"OIDC SSO"| int
  int -->|"Metrics, health checks"| mon
  int -->|"P1/P2 pages, notifications"| page
  int -.->|"Curated data copy via S3, later phase"| snow
  sfdc -.->|"Existing order interface"| sap
  mes -.->|"Existing production confirmations"| sap

  cfo -->|"Views KPIs, cash, P&L dashboards"| fin
  fatima -->|"Views cost and production variance"| fin
  audit -->|"Reviews recon reports and lineage"| int
  ops -->|"Operates, replays DLQ, runs recon"| int
  basis -->|"Approves roles, monitors ODQMON, SM59"| sap

  classDef person fill:#08427b,color:#ffffff,stroke:#052e56
  classDef inscope fill:#1168bd,color:#ffffff,stroke:#0b4884
  classDef ext fill:#999999,color:#ffffff,stroke:#6b6b6b
  classDef ctx fill:#dddddd,color:#333333,stroke:#999999
  class cfo,fatima,audit,ops,basis person
  class int inscope
  class sap,fin,aad,mon,page ext
  class snow,sfdc,mes ctx
```

| Element | Type | Interaction with the Integration Platform |
|---|---|---|
| SAP S/4HANA 2023 FPS02 (PRD client 500) | Source system | ODP-based OData (12 sources SRC-001 to SRC-012) and a few RFC/BAPI master-data reads |
| Zetheta FinSight 4.2 | Target system | REST API v2, 12 destinations DST-001 to DST-012, webhooks back |
| Azure AD | Identity provider | SSO (OIDC/SAML) for Grafana and the Ops UI |
| Nagios + Grafana (client) | Monitoring | Health checks of the agent; Grafana dashboards on AMP/OpenSearch data sources |
| PagerDuty, MS Teams, email | Notification | P1/P2 paging, P3/P4 notifications |
| Snowflake DW | Later phase | Will load curated data from S3; no flow in this phase |
| Salesforce, Siemens Opcenter | Context only | Feed SAP through existing interfaces; their effect reaches FinSight as SAP documents |

## 4. Containers (C4 Level 2)

Source: `diagrams/mermaid/DGM_C4_Container.md`, `diagrams/drawio/DGM_C4_Container.drawio`, PNG `diagrams/png/DGM_C4_Container.png`.

```mermaid
flowchart LR
  subgraph PDC["Pune DC (client-owned network)"]
    sap["SAP S/4HANA PRD<br/>client 500<br/>[ERP]"]
    wd["SAP Web Dispatcher + Gateway<br/>OData /sap/opu/odata/sap<br/>[client-owned]"]
    agent["SAP Extraction Agent<br/>Java 21 + SAP JCo, Docker<br/>2 RHEL VMs active/passive"]
    vault["Vault agent / encrypted keystore"]
  end

  subgraph NET["Secure connectivity"]
    mpls["MPLS 450 Mbps shared"]
    dx["AWS Direct Connect Mumbai<br/>+ Transit Gateway"]
  end

  subgraph VPC["AWS ap-south-1 - Integration VPC, private subnets, 3 AZs"]
    ing["Ingestion Gateway<br/>ECS Fargate behind internal ALB, mTLS"]
    apigw["API Gateway regional + WAF<br/>/webhooks/finsight"]
    msk["Amazon MSK, 3 brokers<br/>+ Glue Schema Registry, Avro"]
    te["Transformation Engine<br/>Python 3.12 on EKS<br/>1 consumer group per domain"]
    ld["FinSight Loader<br/>Python 3.12 on EKS<br/>OAuth, idempotency, rate limit"]
    rec["Reconciliation Service<br/>EKS"]
    mwaa["Scheduler / Orchestrator<br/>Amazon MWAA, Airflow"]
    ctl[("RDS PostgreSQL 16<br/>integration_control")]
    rdb[("RDS PostgreSQL 16<br/>recon_db")]
    s3[("S3: mer-int-raw-aps1<br/>mer-int-claimcheck-aps1<br/>mer-int-audit-aps1 Object Lock")]
    sm["AWS Secrets Manager + KMS"]
    obs["Monitoring Stack<br/>AMP, Grafana, OpenSearch,<br/>OTel + Jaeger"]
  end

  fin["Zetheta FinSight 4.2 API<br/>api.finsight.zetheta.com/api/v2"]
  pd["PagerDuty / MS Teams / Email"]

  sap --- wd
  agent -->|"OData ODP delta HTTPS 44300"| wd
  agent -->|"JCo RFC/BAPI, SNC, max 16 conn"| sap
  vault -.-> agent
  agent -->|"gzip JSON push, mTLS 443, max 100 Mbps"| mpls
  mpls --> dx
  dx --> ing
  ing -->|"produce sap.raw.domain.v1"| msk
  ing -->|"raw payloads, claim check over 1 MB"| s3
  ing -->|"delta tokens, batch registry"| ctl
  msk -->|"consume raw"| te
  te -->|"produce finsight.ready.domain.v1 / dlq.domain.v1"| msk
  te -->|"wire tap integration.audit.v1"| msk
  msk -->|"consume ready"| ld
  ld -->|"POST resource:batch, OAuth 2.0, 443"| fin
  fin -->|"webhooks"| apigw
  apigw --> ing
  ld -->|"idempotency keys, DLQ index"| ctl
  msk -->|"audit + recon events"| rec
  rec --> rdb
  rec -->|"immutable lineage + reports"| s3
  rec -->|"totals query"| fin
  mwaa -->|"Tier 3 jobs, recon DAGs, blackout calendar"| ctl
  mwaa -->|"trigger recon"| rec
  sm -.->|"secrets"| ld
  sm -.->|"cert sync"| vault
  te -.-> obs
  ld -.-> obs
  agent -.->|"OTLP 4317"| obs
  obs -->|"alerts"| pd
```

### 4.1 Container catalogue

| # | Container | Responsibility | Technology | Scaling / HA | Interfaces (in / out) |
|---|---|---|---|---|---|
| 1 | SAP Extraction Agent | Schedule and run ODP delta and full extractions, RFC/BAPI master-data reads, enforce SAP and bandwidth limits, package and push data | Java 21 + SAP JCo 3.1, Docker on 2 RHEL 9 VMs (Pune DC) | Active/passive; leader lease (60 s) in integration_control; failover < 2 min; 24 h encrypted spool | In: SAP OData HTTPS 44300, RFC SNC 3300; job list from Ingestion Gateway. Out: mTLS push 443, OTLP 4317 |
| 2 | SAP Web Dispatcher + SAP Gateway | Expose ODP-based OData services `/sap/opu/odata/sap/<SERVICE>` (client-owned) | SAP Web Dispatcher, SAP Gateway (embedded) | Client-owned; existing HA | In: HTTPS 44300 from agent VMs only |
| 3 | Secure connectivity | Private path Pune DC -> AWS | MPLS, AWS Direct Connect (Mumbai), Direct Connect Gateway, Transit Gateway | 2 x 1 Gbps DX connections on separate devices; IPsec VPN backup at <= 100 Mbps | BGP; TGW route table limits DC to Integration VPC |
| 4 | Ingestion Gateway | Authenticate agent (mTLS), validate batch header and control totals, write raw payload to S3, split into per-document Avro messages to `sap.raw.{domain}.v1`, claim check > 1 MB, persist delta tokens, serve agent jobs/config, receive FinSight webhooks | Python 3.12 (FastAPI) on ECS Fargate behind internal ALB (mTLS verify mode); API Gateway regional + WAF for `/webhooks/finsight` | 2-6 tasks across 3 AZs, autoscale on CPU 60% | In: `POST /ingest/{domain}`, `GET /agent/jobs`, `PUT /agent/delta-tokens/{sourceId}`, `POST /webhooks/finsight`. Out: MSK, S3, integration_control |
| 5 | Kafka + Schema Registry | Durable buffer, replay, ordering per document, decoupling | Amazon MSK (Kafka 3.6), 3 brokers in 3 AZs; AWS Glue Schema Registry (Avro, BACKWARD) | RF 3, min.insync.replicas 2, acks=all; partitions sized for 10x | Topics in section 4.2 |
| 6 | Transformation Engine | Route, map (MAP-*), fiscal period and currency rules, hierarchy flattening, DQ rules (DQ-*), lineage, wire tap | Python 3.12 on Amazon EKS, one Deployment and consumer group per domain | Min 2 pods per Tier 1/2 domain, 1 per Tier 3 domain; KEDA on consumer lag up to the partition count | In: `sap.raw.*`. Out: `finsight.ready.*`, `dlq.*`, `integration.audit.v1`, business exception queue |
| 7 | FinSight Loader | Batch, authenticate, rate-limit, call DST endpoints with idempotency keys, track batch status, write `finsightRecordId` | Python 3.12 (httpx) on EKS, one Deployment per domain | Same as #6; blue-green releases | In: `finsight.ready.*`, webhook events. Out: FinSight API v2, `dlq.*`, `integration.audit.v1` |
| 8 | Scheduler / Orchestrator | Tier 3 DAGs, historical-load DAGs, reconciliation DAGs, maintenance and blackout calendar, SLA sensors | Amazon MWAA (Airflow 2.x), small environment | Managed; 1-3 workers | Out: job rows in integration_control, triggers to Reconciliation Service |
| 9 | Reconciliation Service | Batch and daily 3-way reconciliation, break classification, auto-replay of explained breaks, reports | Python 3.12 on EKS + RDS PostgreSQL 16 `recon_db` | 2 pods (active/active, work partitioned by company code) | In: `integration.recon.v1`, `integration.audit.v1`, FinSight totals, SAP totals job. Out: recon_db, audit bucket, Grafana |
| 10 | Control and State Store | Delta tokens, idempotency keys (TTL 7 days), batch registry, job queue, DLQ index, calendars, feature flags, agent lease | RDS PostgreSQL 16 `integration_control`, Multi-AZ | Synchronous standby; PITR 35 days | SQL over TLS 5432, accessed only via service roles |
| 11 | Raw and Audit Store | Raw payloads (13 months), claim-check payloads (35 days), immutable lineage and evidence (8 years) | Amazon S3 SSE-KMS: `mer-int-raw-aps1`, `mer-int-claimcheck-aps1`, `mer-int-audit-aps1` (Object Lock compliance) | 11 nines durability; CRR to ap-south-2 for raw and audit | S3 gateway endpoint |
| 12 | Monitoring Stack | Metrics, logs, traces, dashboards, alerts | Amazon Managed Prometheus, Grafana (client instance + Azure AD SSO), Amazon OpenSearch, OpenTelemetry + Jaeger, PagerDuty, MS Teams/email | Managed services; OTel collectors per node | OTLP 4317, remote write, alert webhooks |
| 13 | Secrets | FinSight client secrets, SAP technical-user certificate, agent client certificate | AWS Secrets Manager + KMS; HashiCorp Vault agent (or encrypted local keystore) on agent VMs synced from Secrets Manager | Multi-AZ managed; 90-day rotation | VPC interface endpoint over DX |

### 4.2 Kafka topics

| Topic | Partitions | Retention | Key | Producer -> consumer |
|---|---|---|---|---|
| `sap.raw.{domain}.v1` | gl 24, ap 12, ar 12, others 6 | 7 days | `{companyCode}|{documentKey}` | Ingestion Gateway -> Transformation Engine |
| `finsight.ready.{domain}.v1` | same as raw | 7 days | same | Transformation Engine -> Loader |
| `dlq.{domain}.v1` | 3 | 30 days | same | Transformation Engine, Loader -> Ops UI / replay |
| `integration.audit.v1` | 12 | 7 days (then S3, 8 years) | `{companyCode}|{documentKey}` | All stages (wire tap) -> Reconciliation Service |
| `integration.recon.v1` | 6 | 7 days | `{batchId}` | Ingestion Gateway, Loader -> Reconciliation Service |

Domain slugs: gl, ap, ar, costcentre, profitcentre, matledger, po, so, fixedasset, bank, budget, inventory. All topics RF 3, `min.insync.replicas=2`, producers `acks=all` and `enable.idempotence=true`.

## 5. Components (C4 Level 3)

### 5.1 SAP Extraction Agent

Source: `diagrams/mermaid/DGM_C4_Component_ExtractionAgent.md`, `diagrams/drawio/DGM_C4_Component_ExtractionAgent.drawio`.

```mermaid
flowchart TB
  subgraph AG["SAP Extraction Agent - container, Docker on RHEL VM active/passive"]
    lease["Leader Lease Client<br/>60 s lease in integration_control"]
    sched["Local Scheduler + Calendar<br/>30-min stagger, blackout 01:00-04:30,<br/>SAP maintenance 2nd/4th Sat"]
    jobs["Job Poller<br/>GET /agent/jobs every 60 s"]
    gov["Concurrency Governor<br/>global 40 sessions, per-domain quotas,<br/>max 4 parallel per provider"]
    odp["ODP OData Client<br/>!deltatoken, $skiptoken,<br/>50,000-row packages, 60 s timeout"]
    rfc["RFC/BAPI Client<br/>SAP JCo pool max 12, SNC"]
    fp["Schema Fingerprinter<br/>$metadata SHA-256 per entity"]
    pkg["Packager<br/>NDJSON + gzip, control totals,<br/>Batch ID, Correlation ID"]
    bw["Bandwidth Shaper<br/>token bucket 100 / 300 Mbps"]
    spool["Encrypted Local Spool<br/>store-and-forward, 24 h"]
    push["Push Client<br/>mTLS 443 to Ingestion Gateway"]
    cb["Circuit Breakers<br/>SAP OData, SAP RFC"]
    sec["Secrets Client<br/>Vault agent, X.509 cert"]
    tel["Telemetry<br/>OTel SDK, Prometheus /metrics, /healthz"]
  end

  sapgw["SAP Web Dispatcher + Gateway"]
  sapr["SAP S/4HANA RFC gateway"]
  ing["Ingestion Gateway"]

  lease --> sched
  jobs --> sched
  sched --> gov
  gov --> odp
  gov --> rfc
  odp --> cb
  rfc --> cb
  cb -->|"HTTPS 44300"| sapgw
  cb -->|"SNC 3300"| sapr
  odp --> fp
  odp --> pkg
  rfc --> pkg
  fp -->|"fingerprint in batch header"| pkg
  pkg --> bw
  bw --> push
  push -->|"on failure"| spool
  spool -->|"replay when link restored"| push
  push -->|"mTLS 443"| ing
  jobs -->|"mTLS 443"| ing
  sec -.-> odp
  sec -.-> rfc
  sec -.-> push
  tel -.-> sched
```

| Component | Interface contract |
|---|---|
| Local Scheduler + Calendar | Cron per source from `GET /agent/config` (ETag cached); refuses to start jobs in blackout/maintenance windows; offsets GL :00, AP :03, AR :06, Bank :09, ML :12, PO :15, SO :18, Inventory :21 |
| Concurrency Governor | Semaphore of 40 sessions in total; per-domain quotas (section 13.4); max 4 parallel requests per provider |
| ODP OData Client | `GET /sap/opu/odata/sap/<SERVICE>/<EntitySet>?!deltatoken='<T>'`, `$skiptoken` paging, `Prefer: odata.maxpagesize=50000`, 60 s timeout per package, gzip accepted |
| RFC/BAPI Client | SAP JCo destination with SNC, logon group via message server 3600, pool max 12 (RFC share of the 40-session budget, section 13.4), read-only BAPIs (hierarchy reads) |
| Schema Fingerprinter | `GET .../$metadata` once per cycle (If-None-Match), SHA-256 over sorted property name/type/length list per entity type |
| Packager | NDJSON + gzip; header: `X-Batch-ID`, `X-Correlation-ID`, `traceparent`, sourceId, schema fingerprint, row count, sum of HSL debit/credit per company code |
| Bandwidth Shaper | Token bucket, 100 Mbps 09:00-19:00 IST Mon-Sat, 300 Mbps otherwise |
| Push Client / Spool | `POST /ingest/{domain}` over mTLS; on failure writes to LUKS-encrypted spool (200 GB, 24 h) and replays in order |

### 5.2 Transformation Engine

Source: `diagrams/mermaid/DGM_C4_Component_TransformationEngine.md`, `diagrams/drawio/DGM_C4_Component_TransformationEngine.drawio`.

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

| Component | Interface contract |
|---|---|
| Raw Consumer | Consumer group `te-{domain}`; `enable.auto.commit=false`; commits after the produce to ready/DLQ is acknowledged |
| Content-Based Router | Input: domain, BUKRS, BLART, record type. Output: mapping set `MAP-{DOMAIN}-nnn` version and tenant (`TNT-MER-MC0x`, `-SBX` in non-prod) |
| Mapping Executor | Pure functions per mapping version, loaded from the mapping registry (D3); `transformVersion` = mapping set semantic version |
| Fiscal Period + Currency Rules | V3 period table, special periods 013-016; carries HSL/WSL/KSL as-is; TCURR type M with inverted GDATU for derived values only |
| DQ Validator | `DQ-nnn` rules (D5); outcome pass / warn / fail; GST component completeness check |
| Error Classifier | Maps exceptions to `CLS-*` and `ERR-*` codes (D4) |

### 5.3 FinSight Loader

Source: `diagrams/mermaid/DGM_C4_Component_Loader.md`, `diagrams/drawio/DGM_C4_Component_Loader.drawio`.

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

| Component | Interface contract |
|---|---|
| Batch Assembler | Max 1,000 records or 5 MB, flush after 10 s; one tenant and one domain per batch; master data (`PUT /cost-centres/{costCentreId}`) before dependent batches |
| Idempotency Manager | Key = SHA-256 of `S4H|{domain}|{businessKey}|{changeSeq}`; stored 7 days in integration_control with payload hash; same key + same hash = skip; same key + different hash = alert (409 DUPLICATE_ENTRY handling) |
| Token Manager | `POST https://auth.finsight.zetheta.com/oauth2/token`, client credentials, refresh at 2,880 s (80% of 3,600 s), single-flight refresh on 401 |
| Rate Limiter | Token bucket per tenant and domain; quotas in section 11.6; reads `X-RateLimit-Remaining/Reset`, honours `Retry-After` |
| Circuit Breaker | Per tenant: opens at >= 50% failures over 20 calls (min 10) or 5 consecutive failures; open 60 s doubling to 15 min; 3 half-open probes; closes after 3 successes |
| HTTP Client | 5 s connect, 30 s read, TLS 1.3, headers `Idempotency-Key`, `X-Correlation-ID`, `X-Batch-ID`, `X-Source-System: S4H-MER-PRD` |
| Batch Status Tracker | Consumes `batch.completed` / `batch.failed` webhooks; polls `GET /tenants/{tenantId}/batches/{batchId}` if no webhook within 10 min |

## 6. Integration patterns (Hohpe EIP)

| EIP pattern | Where applied | Implementation detail | Why |
|---|---|---|---|
| Polling Consumer | Extraction Agent -> SAP ODP | Every 30 min per provider, staggered, `!deltatoken` | SAP does not push; Basis allows one delta per 30 min per provider |
| Message Broker / Message Channel | Amazon MSK | Topic per stage and domain | Decouples SAP speed from FinSight speed; 7-day replay |
| Content-Based Router | Transformation Engine | Routes by domain, document type and company code to mapping set and tenant | Different domains and entities need different rules |
| Message Translator / Canonical Data Model | Transformation Engine | SAP structures -> FinSight v2 resources via MAP-* | Isolates FinSight from SAP field names; enables other ERPs (section 16) |
| Claim Check | Ingestion Gateway, Tier 3 bulk | Payload > 1 MB to `mer-int-claimcheck-aps1`, Kafka carries S3 URI + SHA-256 | Keeps Kafka messages small (max.message.bytes 1 MB) |
| Idempotent Receiver | Loader (and FinSight) | Idempotency-Key, 7-day local key store, FinSight 72 h | At-least-once delivery from Kafka and replays must not duplicate |
| Dead Letter Channel | `dlq.{domain}.v1` + DLQ index + S3 payload | After retries exhausted or permanent errors | Failed records never block the stream and are never lost |
| Invalid Message Channel | Business exception queue | DQ failures (CLS-DQ-*) routed to GL/AP/AR owners | Data problems are fixed by business owners, not engineers |
| Wire Tap | All stages -> `integration.audit.v1` | Lineage events without altering the main flow | Audit trail and reconciliation input |
| Circuit Breaker (Nygard) | SAP OData, SAP RFC, FinSight per tenant | Thresholds in section 5.3 | Avoid hammering a failing system and blocking SAP users |
| Bulkhead (Nygard) | Per-domain consumer groups, RFC quotas, rate quotas | Section 13.4 and 11.6 | Failure in one domain stays there |
| Correlation Identifier | Correlation ID + W3C traceparent | Created at extraction, passed in every header and log | End-to-end tracing and lineage |
| Message Sequence / ordering | Kafka key `{companyCode}|{documentKey}` | All changes of a document in one partition | Reversals and changes applied in order |

## 7. Data flows

### 7.1 Flow 1: near-real-time ODP delta (Tier 1 and 2)

Source: `diagrams/mermaid/DGM_DFD_01_RealTimeODPDelta.md`.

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

1. At its slot the agent calls the ODP-based OData service with the last confirmed delta token. ODP-based OData services are generated in SEGW ("Redefine: ODP extraction") on CDS views annotated `@Analytics.dataExtraction.enabled: true` with change data capture delta (available from S/4HANA 1909). Where a standard I_ view used in the baseline is not extraction-enabled, the ABAP team creates a thin custom wrapper (`Z_*`) over it; this is confirmed per source in D2 with Priya Deshmukh.
2. The agent pages through 50,000-row packages, checks the `$metadata` fingerprint, computes control totals and pushes gzip packages to the Ingestion Gateway.
3. The gateway stores the raw package in `mer-int-raw-aps1`, groups lines by document and produces one Avro message per document to `sap.raw.{domain}.v1` (key `{companyCode}|{documentKey}`). A message over 1 MB is replaced by a claim-check pointer.
4. Only after every message of the delta is acknowledged by Kafka (acks=all) does the gateway return 201, and the agent stores the new token. If anything fails before that, the next attempt repeats the delta with the old token; ODQ keeps the unconfirmed delta, so nothing is lost. Duplicates from a repeat are absorbed by the idempotency key.
5. The Transformation Engine maps, validates and enriches the record with lineage, then writes to `finsight.ready.{domain}.v1` and a wire-tap copy to `integration.audit.v1`.
6. The Loader posts batches to FinSight, records the FinSight batch ID, and on `batch.completed` writes the `finsightRecordId` into lineage.

Freshness budget (Tier 1, P95 <= 45 min): wait for next poll up to 30 min + SAP extraction 3 min + transfer and Kafka < 1 min + transform 2 min + load and FinSight processing 6 min = 42 min.

### 7.2 Flow 2: batch extraction (Tier 3 and historical load)

Source: `diagrams/mermaid/DGM_DFD_02_BatchExtraction.md`.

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

MWAA DAG `tier3_daily` starts at 05:00 IST, writes jobs that the agent picks up through `GET /agent/jobs` (outbound-only), and loads in dependency order: profit centres, cost centres and hierarchies, fixed assets, budget vs actual. Chunks of 10,000 rows go via claim check. A sensor at 06:45 checks completion; a late run raises an alert and sets the "data as of" banner in FinSight. The historical load (D0 section 6.3) uses the same DAG family with ODP initial loads, restricted to off-hours at 300 Mbps.

### 7.3 Flow 3: error handling and retry

Source: `diagrams/mermaid/DGM_DFD_03_ErrorHandlingRetry.md`.

```mermaid
flowchart TB
  E["Failure at any stage<br/>agent, transform or loader"] --> C{"Error Classifier"}
  C -->|"TRANSIENT<br/>CLS-TRN-01..04"| RB["Retry budget left?"]
  C -->|"PERMANENT<br/>CLS-PRM-01..03"| P["Stop domain or tenant<br/>P1/P2 alert"]
  C -->|"DATA_QUALITY<br/>CLS-DQ-01..02"| BQ["Business exception queue<br/>owner: GL/AP/AR team"]
  C -->|"SYSTEM<br/>CLS-SYS-01"| SYS["Pod restart / failover<br/>offset not committed"]
  RB -->|"yes"| W["wait = min(300, rand(2, 2 x 2^attempt))<br/>429: Retry-After, 503: 60 s linear,<br/>504: once after 30 s"]
  W --> CB{"Circuit breaker state"}
  CB -->|"closed / half-open probe"| RT["Retry call"]
  CB -->|"open: 60 s, doubling to 15 min"| H["Hold, Kafka retains data"]
  H --> CB
  RT -->|"success"| OK["Commit offset, write lineage"]
  RT -->|"failure"| C
  RB -->|"no, attempts exhausted"| D["dlq.domain.v1<br/>+ DLQ index + S3 payload"]
  P --> D
  BQ -->|"master data fixed in SAP"| RP["Replay from Ops UI"]
  D --> UI["Ops UI: inspect, fix, replay"]
  UI --> RP
  RP -->|"same Idempotency-Key"| RT
  SYS --> RT
```

Policy summary (full detail in D4): backoff `wait = min(cap, random(base, base * 2^attempt))`, base 2 s, cap 300 s, max 5 attempts for transient errors; FinSight 500 max 3 attempts then DLQ; 503 linear 60 s x 5 then open circuit; 504 once after 30 s then DLQ with timeout flag; 429 honours Retry-After. SAP timeouts 60 s per package; FinSight 5 s connect / 30 s read.

### 7.4 Flow 4: reconciliation and audit

Source: `diagrams/mermaid/DGM_DFD_04_ReconciliationAudit.md`.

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

Three levels: (1) counts per batch, (2) control totals (sum of debits = sum of credits per document; amount totals per company code, fiscal period and GL account), (3) record-level SHA-256 hash of canonical fields. The daily SAP-side totals come from an independent query (custom CDS `Z_C_GLTRIALBALANCE`, run as an agent job at 05:30 after Tier 3 extraction starts) so the control does not depend on the pipeline's own data. Breaks with a lineage explanation (record in DLQ, in flight, or held for master data) are auto-resolved by replay; others become exception cases for the GL owner. Report to Dr. Kulkarni by T+1 09:00 IST (template in D5).

## 8. Sequence diagrams

### 8.1 Happy path end-to-end sync

Source: `diagrams/mermaid/DGM_SEQ_01_HappyPath.md`.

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

### 8.2 Error with retry, circuit breaker and dead letter

Source: `diagrams/mermaid/DGM_SEQ_02_ErrorRetryDLQ.md`.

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

### 8.3 Reconciliation mismatch resolution

Source: `diagrams/mermaid/DGM_SEQ_03_ReconMismatch.md`.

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

### 8.4 OAuth 2.0 token refresh

Source: `diagrams/mermaid/DGM_SEQ_04_OAuthTokenRefresh.md`.

```mermaid
sequenceDiagram
  autonumber
  participant LD as Loader worker
  participant TM as Token Manager
  participant SM as AWS Secrets Manager
  participant AS as FinSight auth /oauth2/token
  participant FS as FinSight API

  TM->>SM: GetSecretValue finsight/mer/client
  SM-->>TM: client_id, client_secret
  TM->>AS: POST grant_type=client_credentials, scopes gl.write ... batches.read
  AS-->>TM: access_token TTL 3600, refresh_token TTL 24 h
  LD->>TM: get token
  TM-->>LD: cached access_token
  LD->>FS: POST journal-entries:batch Bearer token
  FS-->>LD: 202
  Note over TM: t = 2,880 s, 80% of TTL
  TM->>AS: POST grant_type=refresh_token
  alt refresh ok
    AS-->>TM: new access_token
  else refresh rejected or refresh_token older than 24 h
    TM->>AS: POST grant_type=client_credentials
    AS-->>TM: new access_token + refresh_token
  end
  LD->>FS: POST payables:batch
  FS-->>LD: 401 TOKEN_EXPIRED, clock skew
  LD->>TM: invalidate and refresh, single-flight
  TM->>AS: POST grant_type=refresh_token
  AS-->>TM: new access_token
  LD->>FS: retry once
  FS-->>LD: 202
  alt 401 INVALID_TOKEN or 403 INSUFFICIENT_SCOPE
    LD->>LD: CLS-PRM-01, open tenant circuit, no auto-retry, P1 alert to security
  end
```

## 9. Technology stack

Detailed scoring and cost are in D1b (`D1b_Technology_Stack_Justification_v1.md`).

| Concern | Chosen | Alternatives considered | Why rejected |
|---|---|---|---|
| Integration approach | Custom hybrid: ODP delta + nightly bulk, Kafka, Python services | SAP Integration Suite / CPI | Additional licence cost; reconciliation and lineage still custom; adds a non-India control plane question |
| | | SAP SLT replication | Trigger-based capture on SAP tables adds load on PRD; Basis objection; not needed for 30-min freshness |
| | | Direct DB/table reads (HANA SQL, RFC_READ_TABLE) | Unsupported for this use; bypasses authorisation; breaks on upgrades; needs `S_TABU_DIS` |
| | | MuleSoft / Boomi iPaaS | Subscription cost; control plane and logs outside India unless special deployment; still custom recon |
| | | Pure nightly batch | Fails CFO freshness target (24 h vs 45 min) |
| SAP access | ODP-based OData via SAP Gateway + SAP JCo for BAPIs | IDoc (ALE) | Push model needs SAP-side partner profiles and output config; weak for ODP-style deltas of FI line items |
| Message broker | Amazon MSK (Kafka) | RabbitMQ / Amazon MQ | No long retention or replay by offset |
| | | Amazon Kinesis Data Streams | Viable, but Kafka consumer groups, the KEDA Kafka lag scaler and standard Kafka clients fit per-domain bulkheads better, and the Zetheta platform team already operates Kafka |
| | | Self-managed Kafka on EC2 | More operations work for 3 brokers; no benefit |
| Schema registry | AWS Glue Schema Registry (Avro, BACKWARD) | Confluent Schema Registry | Extra licence/operations; Glue is managed and in-region |
| Compute | Amazon EKS (Transformation, Loader, Recon) + ECS Fargate (Ingestion Gateway) | AWS Lambda | 15-min limit, cold starts, harder Kafka consumer-group control |
| | | All on ECS | Viable; EKS chosen for KEDA lag-based scaling, Argo CD GitOps and Zetheta platform standard |
| Language | Python 3.12 (services), Java 21 (agent, needed for SAP JCo) | Node.js, Go | Python has the data and finance libraries used for mappings and tests; JCo is Java-only |
| Orchestration | Amazon MWAA (Airflow) | AWS Step Functions; cron on EKS | Airflow DAGs, sensors and calendars suit batch and recon; Step Functions has no native calendar/backfill |
| State store | RDS PostgreSQL 16 | DynamoDB | Recon needs relational joins and SQL for auditors; one engine for both stores |
| Raw/audit store | Amazon S3 with Object Lock | EFS / database blobs | Cost and WORM compliance mode |
| Observability | AMP + Grafana, OpenSearch, OTel + Jaeger, PagerDuty | Datadog / New Relic SaaS | Telemetry would leave India; cost per host |
| Secrets | AWS Secrets Manager (+ Vault agent on-prem) | HashiCorp Vault cluster only | Extra cluster to run; Secrets Manager rotation is native |
| Connectivity | Direct Connect over existing MPLS | Site-to-site IPsec VPN only | Internet path with variable latency and no SLA for finance data; kept as backup path |

## 10. Network architecture

Source: `diagrams/mermaid/DGM_Network_Architecture.md`, `diagrams/drawio/DGM_Network_Architecture.drawio`.

```mermaid
flowchart LR
  subgraph DC["Pune DC - SAP zone"]
    SAPAPP["SAP S/4HANA PRD<br/>app servers, RFC gateway 3300,<br/>message server 3600"]
    WD["SAP Web Dispatcher<br/>HTTPS 44300"]
  end
  subgraph DMZI["Pune DC - integration zone VLAN"]
    AGA["Agent VM A active<br/>RHEL 9"]
    AGB["Agent VM B passive<br/>RHEL 9"]
  end
  FW1["DC firewall<br/>FW-01..FW-04"]
  CE["MPLS CE router<br/>450 Mbps shared,<br/>QoS class for integration"]
  DX["AWS Direct Connect<br/>Mumbai location, 2 x 1 Gbps<br/>private VIF, BGP"]
  subgraph AWS["AWS ap-south-1"]
    DXGW["Direct Connect Gateway"]
    TGW["Transit Gateway<br/>route table: DC CIDR to Integration VPC only"]
    subgraph IVPC["Integration VPC 10.60.0.0/16, 3 AZs"]
      ALB["Internal ALB<br/>mTLS verify, 443"]
      ECS["Ingestion Gateway tasks"]
      EKS["EKS worker nodes<br/>private subnets"]
      DATA["MSK 9098, RDS 5432<br/>data subnets"]
      VPCE["VPC endpoints<br/>S3, Secrets Manager, KMS,<br/>STS, Glue, AMP, Logs"]
      NFW["AWS Network Firewall<br/>FQDN allowlist"]
      NAT["NAT Gateway x 3"]
      APIGW["API Gateway regional<br/>+ WAF, /webhooks/finsight"]
    end
  end
  FIN["FinSight api / auth<br/>.finsight.zetheta.com 443"]

  SAPAPP --- WD
  AGA -->|"FW-01 HTTPS 44300"| WD
  AGA -->|"FW-02 SNC 3300 / 3600"| SAPAPP
  AGA -.->|"keepalived heartbeat"| AGB
  AGA --> FW1
  FW1 -->|"FW-03 443 mTLS, FW-04 4317 OTLP/TLS"| CE
  CE --> DX --> DXGW --> TGW --> ALB
  ALB --> ECS
  TGW --> VPCE
  ECS --> DATA
  EKS --> DATA
  EKS --> VPCE
  EKS -->|"FW-07 443"| NFW --> NAT --> FIN
  FIN -->|"FW-08 443 webhook, HMAC signed"| APIGW --> ALB
```

### 10.1 Path

Pune DC integration VLAN (10.20.50.0/24, agent VMs 10.20.50.11 and .12) -> DC firewall -> MPLS CE router (QoS class "integration", policed at 100 Mbps business hours) -> AWS Direct Connect (Mumbai location, 2 x 1 Gbps dedicated connections, private VIF, BGP) -> Direct Connect Gateway -> Transit Gateway (route table that only exposes the Integration VPC 10.60.0.0/16 to the DC prefixes) -> internal ALB in private subnets. Site-to-site IPsec VPN over internet is the backup path (shaper drops to 50 Mbps when on VPN). Private DNS: Route 53 Resolver inbound endpoint so the agent resolves VPC endpoint names; DC DNS conditional forwarder for `*.mer-int.internal`.

### 10.2 Firewall and security group rules

| Rule | Source | Destination | Port / protocol | Purpose |
|---|---|---|---|---|
| FW-01 | Agent VMs 10.20.50.11-12 | SAP Web Dispatcher (SAP zone) | 44300/TCP HTTPS | ODP OData |
| FW-02 | Agent VMs | SAP message server, gateway | 3600/TCP, 3300/TCP (SNC) | JCo RFC/BAPI via logon group |
| FW-03 | Agent VMs | Internal ALB (Integration VPC) | 443/TCP mTLS | Data push, job polling, delta tokens |
| FW-04 | Agent VMs | OTel collector NLB | 4317/TCP OTLP over TLS | Traces, metrics, logs |
| FW-05 | Agent VMs | VPC interface endpoints (Secrets Manager, STS) | 443/TCP | Certificate and secret sync |
| FW-06 | Agent VMs | Route 53 Resolver inbound endpoint | 53/UDP+TCP | Private DNS |
| FW-07 | EKS/ECS private subnets | `api.finsight.zetheta.com`, `auth.finsight.zetheta.com` via AWS Network Firewall + NAT | 443/TCP | FinSight API (FQDN allowlist, all other egress denied) |
| FW-08 | FinSight egress IP ranges | API Gateway regional `/webhooks/finsight` | 443/TCP | Webhooks; WAF IP allowlist + HMAC signature check |
| FW-09 | SG `sg-ingest`, `sg-eks-workers` | SG `sg-msk` | 9098/TCP (IAM auth over TLS) | Kafka |
| FW-10 | SG `sg-eks-workers`, `sg-ingest`, MWAA | SG `sg-rds` | 5432/TCP TLS | PostgreSQL |
| FW-11 | Client Nagios (DC) | Agent VMs | 8443/TCP HTTPS | `/healthz` checks |
| FW-12 | Meridian and Zetheta ops users (corporate network / AWS Client VPN) | Internal ALB for Grafana and Ops UI | 443/TCP | Azure AD SSO + MFA |
| FW-13 | Any | Pune DC from AWS | all | **Deny**: no AWS-initiated connection into the DC |

### 10.3 TLS and mTLS

| Hop | Protection |
|---|---|
| Agent -> SAP Web Dispatcher | TLS 1.2/1.3 (per SAP ICM configuration); X.509 client certificate of `INT_FINSIGHT` (Basic over TLS only as documented fallback) |
| Agent -> SAP RFC | SNC with X.509 (quality of protection: privacy) |
| Agent -> Ingestion Gateway | TLS 1.3 mTLS; agent cert issued by Meridian's internal enterprise PKI (AWS Private CA is the alternative, at extra monthly cost), 90-day validity, renewed by the agent 14 days before expiry; ALB trust store; CN pinned to agent identity |
| Internal AWS hops | TLS to MSK (IAM auth), RDS (`rds.force_ssl=1`), S3/endpoints (HTTPS only bucket policy) |
| Loader -> FinSight | TLS 1.3, OAuth 2.0 bearer token |
| FinSight -> webhook | TLS 1.2+ at API Gateway; HMAC-SHA256 signature and timestamp (5-min replay window) |

Note: API Gateway private REST APIs do not support mutual TLS, so the agent path terminates on an internal ALB with mTLS verify mode; API Gateway (regional, WAF) is used only for the FinSight webhook.

## 11. Capacity calculation and deployment architecture

### 11.1 Volume arithmetic

Assumptions: 2.5 extracted records per transaction and 2 KB per record as JSON (D0 ASM-03), gzip ratio 6:1 for NDJSON, 70% of daily volume posted in business hours (09:00-19:00 = 20 windows of 30 min), 15% during the batch window (night shifts, D0 ASM-07).

| Quantity | 1x (today) | 5x (festival peak) | 10x (design) |
|---|---|---|---|
| Transactions / day (2,100,000 / 30) | 70,000 | 350,000 | 700,000 |
| Records / day (x 2.5) | 175,000 | 875,000 | 1,750,000 |
| Records per 30-min business window (records/day x 0.70 / 20) | 6,125 | 30,625 | 61,250 |
| Design point per window (+14% intra-day peak margin) | 7,000 | 35,000 | 70,000 |
| Uncompressed data per window (x 2 KB) | 14 MB | 70 MB | 140 MB |
| Compressed per window (/ 6) | 2.3 MB | 11.7 MB | 23.3 MB |
| Batch-window backlog at 04:45 (15% of day) | 26,250 records | 131,250 | 262,500 |

### 11.2 Bandwidth versus the 100 Mbps cap

- Average over a window at 10x: 23.3 MB x 8 / 1,800 s = **0.10 Mbps**.
- Largest single burst at 10x: the GL slot carries about 36% of a window (GL share 35% of 97% delta volume) = 50 MB uncompressed, 8.4 MB compressed. Pushed in 60 s: 8.4 x 8 / 60 = **1.1 Mbps** (6.7 Mbps even without compression).
- Business-hours cap: 100 Mbps = 22% of 450 Mbps. Peak use at 10x is about 1% of the link, so the cap only matters for the historical load and catch-up, which run off-hours at up to 300 Mbps.
- Historical load: 24 months x 2.1M x 2.5 = 126M records = 252 GB uncompressed, 42 GB compressed. Transfer at 300 Mbps = 42 x 8,000 / 300 = 1,120 s (19 min); the real limit is SAP extraction (4 parallel x 50,000 rows per ~60 s = ~3,300 rows/s, so ~10.5 h), spread over 2-3 weekend nights.

### 11.3 FinSight rate-limit check

At 10x the design window of 70,000 records needs 70 full batch calls in total across 3 tenants (MC01 ~51%: 36 calls). Worst case for partial batches: 12 domains x 3 tenants flushing every 10 s = 216 calls/min across tenants = 72 calls/min per tenant, against a quota of 480 (80% of 600). The 04:45 backlog at 10x (262,500 records) needs ~263 calls, of which MC01 GL ~48, i.e. under one minute of the GL quota.

### 11.4 Compute (EKS) sizing

Throughput assumption: one Transformation pod (0.5 vCPU, 1 GiB) processes 200 records/s; one Loader pod (0.25 vCPU, 512 MiB) keeps 4 batch calls in flight. To be confirmed by load test TST-NFR (D7).

- Required at 10x: 70,000 records processed within NFR-04's 10 minutes = 117 records/s in total; GL (36%) = 42 records/s, i.e. **0.2 of one pod**. Backlog at 04:45 at 10x: GL 94,500 records / (2 pods x 200) = 236 s.
- Minimum replicas are therefore set by HA and bulkheads, not throughput: 2 per Tier 1/2 domain (8 domains), 1 per Tier 3 domain (4 domains) = 20 Transformation pods and 20 Loader pods. KEDA scales on consumer lag (target lag 5,000 per pod) up to gl 8, ap/ar/bank/matledger/po/so/inventory 4 each, Tier 3 2 each = 44 pods per service, always <= partition count.

| Node group | Instance | Count | Allocatable | Workloads |
|---|---|---|---|---|
| ng-system | m6i.large (2 vCPU, 8 GiB) | 2 (2 AZs) | ~3.8 vCPU | Argo CD, KEDA, AWS Load Balancer Controller, External Secrets, OTel collector gateway, Jaeger query |
| ng-integration | m6i.2xlarge (8 vCPU, 32 GiB) | 3 min (1 per AZ), 6 max | ~23.6 vCPU at min | Transformation, Loader, Reconciliation, DaemonSets |

CPU requests at minimum: Transformation 20 x 0.5 = 10, Loader 20 x 0.25 = 5, Reconciliation 2 x 1 = 2, DaemonSets 3 x 0.3 = 0.9; total **17.9 vCPU = 76%** of 3 nodes. At maximum replicas: 22 + 11 + 2 + 0.9 = 35.9 vCPU = 5 nodes, inside the max of 6 (48 vCPU). Memory is not the constraint (34 GiB of 96 GiB at minimum).

Ingestion Gateway: ECS Fargate 2 tasks (1 vCPU, 2 GB) minimum, 6 maximum. One task handles a 50 MB GL package in about 10 s (decompress, split, produce), so 2 tasks cover the 3-minute slot spacing at 10x.

### 11.5 MSK, RDS and S3 sizing

**MSK** (3 x kafka.m7g.large, 1 per AZ):
- Write rate at the 10x GL burst: 50 MB per 60 s = 0.84 MB/s per stage; raw + ready + audit = ~2.5 MB/s, x 3 replicas = 7.5 MB/s across the cluster, a small fraction of the broker class's capacity.
- Storage at 10x: raw 3.5 GB/day + ready 3.5 GB/day + audit 0.9 GB/day = 7.9 GB/day x 7 days = 55 GB, + DLQ ~1 GB, x RF 3 = 171 GB = 57 GB per broker. Provisioned 300 GiB gp3 per broker (19% used), storage auto-scaling to 1 TiB, so the cluster can also hold an extra 7-day FinSight outage backlog.
- Partitions: raw 102 + ready 102 + DLQ 36 + audit 12 + recon 6 = 258 leaders, 774 replicas, 258 per broker.

**RDS PostgreSQL 16** (Multi-AZ, gp3, KMS, PITR 35 days):
- `integration_control` on db.m6g.large (2 vCPU, 8 GiB), 100 GiB. Idempotency keys at 10x: 1.75M/day x 7 days = 12.25M rows x ~250 B incl. index = ~3 GB. Peak insert rate ~120 rows/s (batched).
- `recon_db` on db.r6g.large (2 vCPU, 16 GiB), 300 GiB with storage auto-scaling to 1 TiB. Lineage rows ~400 B: 1x = 70 MB/day, 13 months online = 28 GB; 10x = 276 GB. Monthly partitions; partitions older than 13 months are exported to the audit bucket as Parquet.

**S3** (SSE-KMS, bucket keys, HTTPS-only, Block Public Access):

| Bucket | Content | Daily at 1x / 10x | Lifecycle |
|---|---|---|---|
| `mer-int-raw-aps1` | gzip raw packages | 58 MB / 580 MB | Standard 90 days -> Glacier Instant Retrieval -> delete at 13 months |
| `mer-int-claimcheck-aps1` | claim-check payloads | < 50 MB / < 500 MB | Expire after 35 days (covers 30-day DLQ) |
| `mer-int-audit-aps1` | lineage Parquet, recon reports, gzip payload copies | ~64 MB / ~640 MB (8 years: ~186 GB / ~1.9 TB) | Object Lock compliance mode 8 years; Glacier Deep Archive after 1 year |

### 11.6 FinSight rate quotas per domain (per tenant, req/min)

| gl | ap | ar | bank | matledger | po | so | inventory | costcentre | profitcentre | fixedasset | budget | Total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 120 | 60 | 60 | 40 | 25 | 25 | 25 | 25 | 25 | 25 | 25 | 25 | 480 (80% of 600) |

The 480 req/min is for normal load (first attempts, including batch status polls). Retries have a separate budget of 60 req/min per tenant (D4 section 4.4), so the Loader sends at most 540 of the 600 req/min and keeps 60 req/min headroom for token calls and other Zetheta clients. Each pod's bucket is the domain quota divided by its current replica count; after a 429 the bucket lowers its rate by 20% for 5 min (D4 ERR-LOAD-001).

### 11.7 Deployment view

Source: `diagrams/mermaid/DGM_Deployment_Architecture.md`, `diagrams/drawio/DGM_Deployment_Architecture.drawio`.

```mermaid
flowchart TB
  subgraph ONP["Pune DC"]
    VM1["RHEL 9 VM A: 4 vCPU, 16 GB, 200 GB encrypted spool<br/>Docker: extraction-agent, vault-agent, otel-agent"]
    VM2["RHEL 9 VM B: same, passive"]
  end
  subgraph PRD["AWS ap-south-1, account mer-int-prod"]
    subgraph EKSC["Amazon EKS 1.30 cluster mer-int-prd"]
      NGS["ng-system: 2 x m6i.large<br/>Argo CD, KEDA, ALB controller,<br/>External Secrets, OTel collector, Jaeger"]
      NGI["ng-integration: 3-6 x m6i.2xlarge, 1 per AZ min<br/>transformation-* 12 Deployments, 20-44 pods<br/>loader-* 12 Deployments, 20-44 pods<br/>reconciliation 2 pods"]
    end
    ECSF["ECS Fargate: ingestion-gateway<br/>2-6 tasks x 1 vCPU / 2 GB"]
    MSKC["Amazon MSK 3.6: 3 x kafka.m7g.large<br/>1 broker per AZ, 300 GiB gp3 each, autoscale to 1 TiB"]
    RDS1["RDS PostgreSQL 16 integration_control<br/>db.m6g.large Multi-AZ, 100 GiB gp3"]
    RDS2["RDS PostgreSQL 16 recon_db<br/>db.r6g.large Multi-AZ, 300 GiB gp3"]
    MW["Amazon MWAA small, 1-3 workers"]
    S3B["S3: mer-int-raw-aps1, mer-int-claimcheck-aps1,<br/>mer-int-audit-aps1 Object Lock 8 years"]
    OBS["AMP workspace, OpenSearch 3 x r6g.large.search,<br/>CloudWatch, Grafana data sources"]
    SEC["Secrets Manager, KMS CMKs per data class"]
  end
  subgraph DR["AWS ap-south-2 Hyderabad, pilot light"]
    DRS3["S3 replicas of raw and audit buckets"]
    DRRDS["RDS cross-region snapshot copies, 4 h"]
    DRIAC["EKS/MSK via Terraform on demand, RTO 4 h"]
  end
  VM1 -->|"DX 443 mTLS"| ECSF
  ECSF --> MSKC
  NGI --> MSKC
  NGI --> RDS1
  NGI --> RDS2
  ECSF --> S3B
  NGI --> S3B
  MW --> NGI
  NGI -.-> OBS
  SEC -.-> NGI
  S3B -->|"CRR, India only"| DRS3
  RDS1 -->|"snapshot copy"| DRRDS
  RDS2 -->|"snapshot copy"| DRRDS
```

Environments: DEV (S4D client 100, account mer-int-dev), QAS (S4Q client 300, mer-int-qa), PRD (S4P client 500, mer-int-prod), all ap-south-1; non-prod uses `-SBX` FinSight tenants and smaller sizes (1 broker-class step down, single-AZ RDS). Releases: Helm charts via Argo CD; blue-green for Loader and Transformation (consumer groups `-blue`/`-green`, cut-over at a committed offset); feature flag `domain.<slug>.enabled` per domain; go-live waves as in D8.

DR: ap-south-2 (Hyderabad) pilot light. S3 CRR for raw and audit buckets, RDS snapshot copies every 4 h plus PITR in region, Terraform to build EKS/MSK on demand. RTO 4 h, RPO 15 min for state (data in the raw store can be replayed; SAP delta tokens are re-read from the last snapshot and repeated).

## 12. Scalability for the 5x festival spike

Scenario (case study 1): volume jumps to 350,000 transactions/day (875,000 records) for several days.

| Layer | Behaviour at 5x | Headroom |
|---|---|---|
| SAP extraction | Per-provider delta grows to ~15,000 rows per GL slot: 1 package, < 60 s. No change to frequency or concurrency | Slot is 3 min; 10x still fits |
| Network | Peak ~0.6 Mbps compressed | > 100x below cap |
| Kafka | 4 GB/day per stage; partitions unchanged | 2x to 10x design |
| Transformation / Loader | KEDA adds pods when lag > 5,000 per pod; typically gl 2 -> 3 | Max 44 pods per service |
| FinSight | ~35 calls per window total | Quota 480/min per tenant + 60/min retry budget (540 of 600) |
| Reconciliation | More rows, same SQL; partitioned by company code | db.r6g.large with < 30% CPU expected |

Alerts that tell us the spike is hurting: consumer lag > 50,000 for 10 min (P2), freshness P95 > 40 min (P2 early warning, before the 45 min SLA), DLQ growth > 100/h (P2) (D6). No data is lost in any case: Kafka keeps 7 days and the agent only advances tokens after durable writes.

## 13. Security architecture and SAP impact

### 13.1 Identity

| Actor | Identity | Mechanism |
|---|---|---|
| Agent -> SAP | Technical user `INT_FINSIGHT`, user type System (no dialog logon) | X.509 client certificate (mapped in SAP via CERTRULE), SNC for RFC |
| Agent -> AWS | Agent client certificate | mTLS (Meridian enterprise PKI, CA bundle in the ALB trust store), plus IAM Roles Anywhere with the same CA as trust anchor for Secrets Manager access |
| AWS services | One IAM role per service (EKS Pod Identity / ECS task role) | Scoped to its topics (MSK IAM), tables, buckets and KMS keys |
| Loader -> FinSight | One OAuth client per tenant | Client credentials; scopes per domain (`finsight.gl.write` ... `finsight.batches.read`) |
| Humans | Azure AD accounts | SSO + MFA to Grafana / Ops UI; roles viewer, operator (replay), admin (config); AWS access via IAM Identity Center, break-glass only for PRD |

### 13.2 Secrets and encryption

- AWS Secrets Manager: FinSight client secrets (rotation every 90 days with two valid secrets during overlap), SAP technical-user certificate and key, webhook HMAC key. External Secrets Operator syncs into Kubernetes; the on-prem agent uses Vault agent (or an encrypted local keystore) refreshed from Secrets Manager every 12 h.
- KMS customer-managed keys per data class: `raw`, `audit`, `state`, `logs`. Audit key policy allows decrypt only to the Reconciliation role and the auditor role.
- At rest: S3 SSE-KMS, MSK and RDS encryption, EBS encryption, OpenSearch encryption; agent spool LUKS2.
- Logs mask PAN and GSTIN (last 4 characters shown); no amounts in alert payloads sent to PagerDuty.
- AWS Organizations SCP denies all regions except ap-south-1 and ap-south-2.

### 13.3 SAP authorisations (least privilege)

Role `Z_INT_FINSIGHT_READ` (built by Priya Deshmukh in PFCG, transported DEV -> QAS -> PRD, verified with STAUTHTRACE in QAS):

| Authorisation object | Values | Purpose |
|---|---|---|
| S_SERVICE | SRV_TYPE `HT`, SRV_NAME = hashes of the 12 OData services only | Call the registered ODP OData services |
| S_RFC | RFC_TYPE `FUNC`, RFC_NAME = named read BAPIs (e.g. `BAPI_COSTCENTERGROUP_GETDETAIL`, `BAPI_PROFITCENTERGRP_GETDETAIL`) and `RFC_PING`; ACTVT 16 | RFC/BAPI hierarchy reads only |
| ODP/ODQ runtime authorisations | as identified by STAUTHTRACE for the ODP OData runtime | Subscribe to and read ODP deltas |
| F_BKPF_BUK, F_LFA1_BUK, F_KNA1_BUK, F_FEBB_BUK | ACTVT 03; BUKRS MC01, MC02, MC03 | Display accounting, vendor, customer, bank statement data |
| K_CSKS, K_PCA | ACTVT 03; KOKRS MCCA | Display cost and profit centres |
| A_S_ANLKL | ACTVT 03; company codes MC01-MC03 | Display assets |
| M_BEST_BSA, V_VBAK_AAT, M_MATE_WRK | ACTVT 03; plants PL01-PL07 | Display POs, sales orders, material/plant data |

Deliberately **not** granted: `S_TABU_DIS` and `S_TABU_NAM` (generic table display), `RFC_READ_TABLE`, `S_DEVELOP`, `S_ADMI_FCD`, `S_RFC` with `*`, `SAP_ALL`/`SAP_NEW`, any ACTVT other than 03/16. Custom CDS views carry DCL access controls on BUKRS so the service returns only MC01-MC03.

### 13.4 SAP session budget (bulkheads, total 40 of 50)

| Domain group | OData sessions | RFC sessions |
|---|---|---|
| GL | 4 | 0 |
| AP, AR, Bank (4 each) | 12 | 0 |
| ML, PO, SO, Inventory (2 each, staggered so max 4 concurrent) | 4 | 0 |
| Tier 3 (05:00, sequential) | 4 | 4 |
| Recon totals job, on-demand backfill | 4 | 0 |
| Hierarchy reads / reserve | 0 | 8 |
| **Total** | **28** | **12** |

The agent's global semaphore counts both kinds, so the sum never exceeds 40 even if quotas are misconfigured. Priya can additionally cap the HTTP side with an SAP logon group/ICM limit and monitor in SM04, SM66 and ST03N; delta queue size is visible in ODQMON.

## 14. How each B8.3 constraint is honoured

| Constraint | Design response | Verification |
|---|---|---|
| SAP batch window 01:00-04:30 IST (RGGBS000) | Scheduler blackout 01:00-04:30; ODP pollers paused; catch-up from 04:45 (262,500 records at 10x, drained in < 5 min) | TST-FUN blackout test; agent metric `jobs_started_in_blackout_total` = 0 |
| Max 50 RFC connections | Session hard limit 40 = 28 OData + 12 RFC (10 headroom), per-domain quotas (13.4), global semaphore | TST-NFR concurrency test; SM04/ST03N |
| ODP delta once per 30 min per provider | 30-min interval per provider, offsets :00-:21 in 3-min steps; scheduler rejects a manual run inside 30 min of the last one | ODQMON request timestamps |
| <= 25% of 450 Mbps in business hours | Shaper 100 Mbps 09:00-19:00 Mon-Sat, 300 Mbps otherwise; gzip; MPLS QoS class | MPLS NetFlow, agent shaper metric |
| SAP maintenance 2nd/4th Sat 22:00-06:00 | Calendar auto-pauses SAP extraction; circuit breakers stay closed (no false alarms); first run after 06:00 repeats the last token | Calendar test in QAS |
| FinSight maintenance 1st Sun 02:00-06:00 | Loader pauses per tenant; Kafka holds data (7-day retention); drain at 06:00 within quota | TST-FIN maintenance test |
| RBI data localisation | Pune DC, ap-south-1 and ap-south-2 only; SCP region deny; no SaaS telemetry outside India; CRR only to ap-south-2 | AWS Config rule, SCP |
| Audit lineage | `lineage` block (sapDocumentNumber, companyCode, fiscalYear, lineItem, extractionBatchId, kafkaOffset, transformVersion, finsightRecordId) in recon_db + S3 Object Lock 8 years | TST-REC lineage trace test |
| GST preservation | CGST/SGST/IGST/UTGST/Cess as separate fields end-to-end; DQ rule rejects records where tax lines are netted or missing | TST-FUN GST test cases |

## 15. Schema change detection (I_JournalEntry support-pack scenario)

Scenario (case study 4): a support pack changes the structure of CDS view I_JournalEntry, which supplies header fields to SRC-001 via the custom service `ZFI_GL_JOURNALENTRY_ODP_SRV`.

**Prevention.** Support packs reach QAS (S4Q client 300) before PRD. Priya shares the SPAM/SAINT calendar; after import into QAS, the agent's contract test job compares `$metadata` fingerprints of all 12 services with the registered ones and runs the D7 contract tests. Most changes are found here, weeks before PRD.

**Detection in PRD.**
1. Every cycle the agent fetches `$metadata` (ETag) and computes the SHA-256 fingerprint of each entity type's properties (name, EDM type, length, nullability).
2. A changed fingerprint is classified by diffing against the stored property list: *additive* (new optional property), *widening* (longer length), or *breaking* (removed, renamed, type change, key change).
3. The Ingestion Gateway registers the derived Avro schema in Glue Schema Registry; BACKWARD compatibility rejects breaking changes (CLS-PRM-02).

**Response (graceful degradation).**

| Change type | Pipeline behaviour | Alert |
|---|---|---|
| Additive / widening | Continue; new field stored in raw, ignored by current mapping; new schema version registered | P3 ticket to update mapping (D3) |
| Breaking, field not used by any MAP-GL rule | Continue with a compatibility shim; fields not mapped | P3 |
| Breaking, field used by mapping | GL extraction continues: the gateway stores packages in `mer-int-raw-aps1` and writes claim-check pointer messages with a quarantine envelope schema to `sap.raw.gl.v1`, so the durable-write rule for token advance (FR-05) still holds and no data is lost; GL transformation for affected records is paused (the domain's transform flag under `domain.gl.enabled` is switched off while extraction stays on); other 11 domains unaffected; FinSight shows "GL as of hh:mm" banner | P2 to FDE on-call and Marcus Wei; CFO note if > 4 h |
| Recovery | New mapping version deployed blue-green; raw records replayed from `mer-int-raw-aps1` with the new `transformVersion`; reconciliation confirms completeness | Close incident |

## 16. Extensibility to other ERPs

The ready topics, Loader and Reconciliation Service work on the canonical FinSight model, so a new source only needs a source adapter and mappings.

| Element | Contract for a new source |
|---|---|
| Source adapter (agent plugin) | `discover()`, `extractDelta(token)`, `extractFull(scope)`, `schemaFingerprint()`, `controlTotals()` |
| Topics | `{source}.raw.{domain}.v1` (e.g. `tally.raw.gl.v1`); ready topics unchanged |
| Keys and headers | Idempotency-key prefix and `X-Source-System` per source (e.g. `ORA-...`, `TALLY-...`, `ZB-...`) |
| Mappings | New `MAP-*` sets per source; same DQ rule engine |

| Future source | Extraction approach | Notes |
|---|---|---|
| Oracle Fusion Cloud ERP | BI Cloud Connector (BICC) incremental extracts by last-update date to Oracle storage, then pulled; REST APIs for small master-data sets | Choose an Oracle India region (Mumbai/Hyderabad) for residency |
| Tally Prime | XML/JSON requests to the Tally HTTP server (default port 9000) at the site; incremental by AlterID | Agent per site or a central Tally server; no delta queue, so the adapter keeps the last AlterID per company |
| Zoho Books | REST API v3 with OAuth 2.0 on the India data centre (`zoho.in`); incremental by last modified time | Respect per-organisation API call limits; webhooks for near-real-time where available |

## 17. Risk summary

The full register (17 risks with probability, impact, owner, triggers) is D1a `D1a_Risk_Register_v1.md`. Top risks by score:

| ID | Risk | Score | Main mitigation |
|---|---|---|---|
| RSK-02 | Custom CDS / ODP OData services delayed or not delta-capable | 12 | Early transport plan with Priya; fall back to standard extraction-enabled views |
| RSK-03 | Support pack changes CDS structure | 12 | QAS fingerprint tests, graceful degradation (section 15) |
| RSK-07 | Poor master data quality (e.g. invalid GSTIN) | 12 | Quarantine + business exception queue |
| RSK-17 | Special periods / month-end volume mapped wrongly | 12 | Dedicated test cases for periods 013-016, year-end dry run |
| RSK-01 | Extraction degrades SAP performance | 10 | Session budget, stagger, blackout, Basis sign-off |
| RSK-08 | Unexplained recon breaks block audit sign-off | 10 | 3-level recon, independent SAP totals |

## 18. Requirements traceability

| Requirement | Section |
|---|---|
| FR-01, FR-02, FR-05 | 7.1, 5.1 |
| FR-03, FR-04, FR-13 | 7.2 |
| FR-07 to FR-12 | 5.2 (detail D3) |
| FR-14, FR-15, FR-23 | 5.3, 8.1, 8.4 |
| FR-16, FR-17 | 7.3, 8.2 (detail D4) |
| FR-18, FR-19 | 7.4, 8.3 (detail D5) |
| FR-20 | 15 |
| FR-21, FR-22 | 14 |
| NFR-01 to NFR-07 | 11, 12 |
| NFR-09 to NFR-11 | 4.1, 11.7 |
| NFR-12 to NFR-19 | 10.3, 13 |
| NFR-22 to NFR-24 | 4.1 #12 (detail D6) |

## 19. References

1. G. Hohpe, B. Woolf, *Enterprise Integration Patterns*, Addison-Wesley, 2003 (Polling Consumer, Message Broker, Content-Based Router, Claim Check, Idempotent Receiver, Dead Letter Channel, Wire Tap).
2. M. Nygard, *Release It!*, 2nd ed., Pragmatic Bookshelf, 2018 (Circuit Breaker, Bulkhead).
3. M. Kleppmann, *Designing Data-Intensive Applications*, O'Reilly, 2017.
4. S. Brown, The C4 model for visualising software architecture, https://c4model.com.
5. SAP Help Portal: "CDS Views Enabled for Data Extraction", "Operational Data Provisioning (ODP)", "ODP-Based Data Extraction via OData", "SAP Java Connector".
6. AWS documentation: Amazon MSK best practices; AWS Direct Connect; Application Load Balancer mutual TLS; Amazon API Gateway mutual TLS; S3 Object Lock.
7. Google, *Site Reliability Engineering*, https://sre.google/sre-book/table-of-contents/ (SLOs, alerting).
8. Apache Kafka documentation, https://kafka.apache.org/documentation/.
9. Project brief 493560B (`_reference/project_brief_extracted.txt`), sections A4, A5, B6, B8, case studies 1-4, Appendix A, Appendix B.
10. Companies Act 2013 section 128; RBI data localisation circular (2018).
