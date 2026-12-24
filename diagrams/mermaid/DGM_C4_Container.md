# DGM_C4_Container - C4 Level 2: Containers

All containers of the Integration Platform, grouped by location: Pune DC (client-owned plus SAP Extraction Agent) and the Integration VPC in AWS ap-south-1.
Arrows show the main data path left to right; monitoring and secrets links are simplified. Draw.io version: `diagrams/drawio/DGM_C4_Container.drawio`.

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
