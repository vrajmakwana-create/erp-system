# D1b - Technology Stack Justification

| Field | Value |
|---|---|
| Document ID | D1b |
| Title | Technology Stack Justification and Cost Estimate |
| Project | 493560B |
| Version | v1.0 |
| Date | Project Day 2 |
| Author | `Vinet Kakadea`, Forward Deployed Engineer (FDE), Zetheta |
| Status | Draft for review by Rajesh Venkataraman and Marcus Wei |
| Related | D0 `D0_Requirements_v1.md`, D1 `D1_Integration_Architecture_v1.md` (sections 9 and 11) |

## 1. Method

Each component is scored 1 (poor) to 5 (excellent) against weighted criteria; weighted total = sum of score x weight. A **gate** criterion must be met regardless of total (for example: freshness <= 45 min, data stays in India, no unsupported SAP access). Weights reflect Meridian's priorities in D0: SAP stability, freshness, audit evidence, India residency, then cost and delivery speed.

## 2. Component decisions

### 2.1 Overall integration approach

Gates: Tier 1 freshness <= 45 min (NFR-01); India-only processing (NFR-17); supported SAP interfaces only (CON-10).

| Criterion (weight) | Custom hybrid (chosen) | SAP Integration Suite / CPI | SAP SLT | MuleSoft / Boomi | Pure nightly batch | Direct DB / table reads |
|---|---|---|---|---|---|---|
| Freshness fit (25%) | 5 | 4 | 5 | 4 | 1 | 4 |
| SAP impact (20%) | 4 | 4 | 2 | 4 | 5 | 1 |
| Cost (20%) | 4 | 2 | 3 | 1 | 5 | 4 |
| Data residency (15%) | 5 | 3 | 5 | 2 | 5 | 5 |
| Recon and lineage control (10%) | 5 | 3 | 3 | 3 | 4 | 2 |
| Skills / time to deliver (10%) | 4 | 3 | 2 | 3 | 5 | 3 |
| **Weighted total** | **4.50** | 3.25 | 3.50 | 2.90 | 3.90 (fails freshness gate) | 3.25 (fails supported-interface gate) |

Rationale: the hybrid meets all gates and keeps reconciliation and lineage under our control. CPI and iPaaS add subscription cost and still need custom reconciliation; SLT puts triggers on SAP tables, which Basis rejects for PRD; nightly batch is cheap but leaves the CFO's problem unsolved; direct table reads are unsupported, need `S_TABU_DIS` and break with upgrades.

### 2.2 SAP extraction interface

| Criterion (weight) | ODP-based OData on CDS (chosen) | Standard released OData APIs with change-date filter | IDoc / ALE | SLT trigger-based | RFC_READ_TABLE / table access |
|---|---|---|---|---|---|
| Delta support (30%) | 5 | 2 | 3 | 5 | 1 |
| Supportability / upgrade safety (25%) | 5 | 5 | 4 | 4 | 1 |
| SAP load (20%) | 4 | 3 | 4 | 2 | 2 |
| Authorisation control (15%) | 5 | 5 | 4 | 4 | 1 |
| Build effort (10%) | 3 | 4 | 2 | 2 | 5 |
| **Weighted total** | **4.60** | 3.60 | 3.50 | 3.70 | 1.60 |

Rationale: ODP gives SAP-managed delta queues (visible in ODQMON) with repeatable deltas, so a failed transfer never loses data. Standard released APIs are used where a source has no delta need (none in v1). SAP JCo RFC is kept only for released read BAPIs (hierarchies).

### 2.3 Message broker

| Criterion (weight) | Amazon MSK (chosen) | Amazon Kinesis Data Streams | Amazon MQ (RabbitMQ) | Self-managed Kafka on EC2 |
|---|---|---|---|---|
| Replay / retention (25%) | 5 | 4 | 1 | 5 |
| Per-key ordering, consumer groups (20%) | 5 | 4 | 3 | 5 |
| Managed in ap-south-1 (20%) | 5 | 5 | 5 | 2 |
| Throughput headroom for 10x (15%) | 5 | 5 | 3 | 5 |
| Cost (10%) | 3 | 4 | 4 | 4 |
| Team skills (10%) | 5 | 3 | 4 | 4 |
| **Weighted total** | **4.80** | 4.25 | 3.10 | 4.20 |

Rationale: 7-day retention with replay by offset is what lets the Loader pause for FinSight maintenance and lets us reprocess after a mapping fix. RabbitMQ deletes messages on consumption. Kinesis is a close second; Kafka consumer groups and the KEDA Kafka scaler fit the per-domain bulkhead model and the Zetheta team already runs Kafka.

### 2.4 Schema registry

| Criterion (weight) | AWS Glue Schema Registry (chosen) | Confluent Schema Registry (self-hosted) | JSON Schema files in Git only |
|---|---|---|---|
| Managed service (30%) | 5 | 2 | 5 |
| Compatibility enforcement at produce time (30%) | 5 | 5 | 2 |
| Cost (20%) | 5 | 4 | 5 |
| Python / Java client support (20%) | 4 | 5 | 3 |
| **Weighted total** | **4.80** | 3.90 | 3.70 |

### 2.5 Compute platform

| Criterion (weight) | EKS for workers + ECS Fargate for Ingestion Gateway (chosen) | ECS Fargate only | AWS Lambda (MSK trigger) | EC2 Auto Scaling groups |
|---|---|---|---|---|
| Kafka consumer control (25%) | 5 | 4 | 2 | 4 |
| Lag-based autoscaling (20%) | 5 | 3 | 4 | 2 |
| Blue-green / GitOps (20%) | 5 | 3 | 3 | 2 |
| Operations effort (20%) | 3 | 5 | 5 | 2 |
| Cost (15%) | 3 | 3 | 4 | 4 |
| **Weighted total** | **4.30** | 3.65 | 3.50 | 2.80 |

Rationale: KEDA scales consumers on lag, Argo CD gives auditable GitOps releases, and blue-green consumer groups are simple on Kubernetes. The Ingestion Gateway is a stateless HTTP service and the only entry point from the DC; running it on ECS Fargate keeps it outside the worker cluster (smaller blast radius) with no nodes to patch.

### 2.6 Programming languages

| Criterion (weight) | Python 3.12 (chosen for services) | Java 21 | Go |
|---|---|---|---|
| Data / mapping libraries (30%) | 5 | 4 | 2 |
| Team skills (25%) | 5 | 4 | 3 |
| Raw performance (20%) | 3 | 5 | 5 |
| Testability of finance rules (25%) | 5 | 4 | 3 |
| **Weighted total** | **4.60** | 4.20 | 3.10 |

The agent is Java 21 because SAP JCo is a Java library. Python's lower raw speed is acceptable: one pod at 200 records/s covers 5x the 10x requirement for GL (D1 section 11.4).

### 2.7 Orchestration

| Criterion (weight) | Amazon MWAA (chosen) | Step Functions + EventBridge Scheduler | Airflow self-hosted on EKS | Kubernetes CronJobs |
|---|---|---|---|---|
| Calendars, backfill, sensors (30%) | 5 | 3 | 5 | 2 |
| Managed (25%) | 5 | 5 | 2 | 4 |
| Run observability (20%) | 4 | 4 | 4 | 2 |
| Cost (15%) | 3 | 5 | 4 | 5 |
| Skills (10%) | 5 | 3 | 5 | 4 |
| **Weighted total** | **4.50** | 4.00 | 3.90 | 3.15 |

### 2.8 Control, state and reconciliation store

| Criterion (weight) | RDS PostgreSQL 16 (chosen) | Aurora PostgreSQL | DynamoDB |
|---|---|---|---|
| SQL and joins for recon and auditors (30%) | 5 | 5 | 2 |
| Transactions / consistency (20%) | 5 | 5 | 4 |
| Managed HA (20%) | 4 | 5 | 5 |
| Cost at this size (20%) | 4 | 3 | 4 |
| Skills (10%) | 5 | 5 | 3 |
| **Weighted total** | **4.60** | 4.60 | 3.50 |

RDS and Aurora tie. RDS is chosen for lower and more predictable cost at 2 vCPU instances (no I/O charges); Aurora is the upgrade path if recon queries outgrow db.r6g.large.

### 2.9 Raw and audit storage

| Criterion (weight) | S3 + Object Lock (chosen) | Amazon EFS | Database BLOBs |
|---|---|---|---|
| WORM compliance for 8 years (35%) | 5 | 1 | 2 |
| Cost per GB (25%) | 5 | 2 | 1 |
| Durability (20%) | 5 | 4 | 4 |
| Query / downstream use (Athena, Snowflake) (20%) | 5 | 2 | 3 |
| **Weighted total** | **5.00** | 2.05 | 2.35 |

### 2.10 Observability

Gate: telemetry stays in India (log lines can contain document numbers and vendor names).

| Criterion (weight) | AMP + Grafana + OpenSearch + OTel/Jaeger (chosen) | Datadog SaaS | CloudWatch only | Self-hosted Prometheus + ELK |
|---|---|---|---|---|
| India residency (25%) | 5 | 2 | 5 | 5 |
| Fit with client Grafana + Azure AD (20%) | 5 | 3 | 3 | 5 |
| Metrics, logs, traces coverage (20%) | 5 | 5 | 4 | 5 |
| Cost (20%) | 3 | 2 | 4 | 4 |
| Operations effort (15%) | 4 | 5 | 5 | 2 |
| **Weighted total** | **4.45** | 3.25 (fails residency gate: no India data site at time of writing) | 4.20 | 4.35 |

### 2.11 Secrets

| Criterion (weight) | Secrets Manager + Vault agent / keystore on-prem (chosen) | HashiCorp Vault cluster | SSM Parameter Store SecureString |
|---|---|---|---|
| Native rotation (30%) | 5 | 4 | 2 |
| On-prem agent support (25%) | 4 | 5 | 3 |
| Managed (25%) | 5 | 2 | 5 |
| Cost (20%) | 4 | 3 | 5 |
| **Weighted total** | **4.55** | 3.55 | 3.60 |

### 2.12 Connectivity Pune DC -> AWS

Gate (to be confirmed by Rajesh Venkataraman): financial data must not travel over the public internet in normal operation.

| Criterion (weight) | Direct Connect over MPLS (chosen) | Site-to-site IPsec VPN | Public HTTPS endpoint |
|---|---|---|---|
| Security / client policy (35%) | 5 | 3 | 1 |
| Predictable latency, SLA (25%) | 5 | 3 | 2 |
| Lead time (15%) | 2 | 5 | 5 |
| Cost (25%) | 3 | 5 | 5 |
| **Weighted total** | **4.05** | 3.80 | 2.85 |

IPsec VPN is kept as the backup path and as the interim path if Direct Connect is late (RSK-04); steady-state bandwidth need is about 1 Mbps, so VPN capacity is sufficient for that period.

### 2.13 Agent ingress endpoint

| Criterion (weight) | Internal ALB with mTLS (chosen) | API Gateway private REST API | NLB TLS passthrough + Envoy |
|---|---|---|---|
| mTLS support (35%) | 5 | 1 (not supported for private APIs) | 5 |
| Managed (25%) | 5 | 5 | 3 |
| Private-only exposure (25%) | 5 | 5 | 5 |
| Cost (15%) | 4 | 4 | 4 |
| **Weighted total** | **4.85** | 3.45 | 4.35 |

API Gateway (regional, with WAF) is still used for the FinSight webhook, where mTLS is not required and HMAC signatures authenticate the caller.

## 3. Cost estimate (PRD, monthly)

Assumptions: AWS on-demand list prices for ap-south-1 as approximated at time of writing (verify with the AWS Pricing Calculator before budget approval; expect +/-25%); 730 hours/month; USD 1 = INR 84; volumes at 1x with sizing from D1 section 11; Pune DC VMs, MPLS and the client's Grafana are existing Meridian costs and excluded; taxes (GST 18%) excluded.

| Item | Sizing | USD / month | INR / month |
|---|---|---|---|
| EKS control plane | 1 cluster | 73 | 6,130 |
| EKS nodes ng-integration | 3 x m6i.2xlarge | 885 | 74,340 |
| EKS nodes ng-system | 2 x m6i.large | 147 | 12,350 |
| Node EBS | 5 x 50 GB gp3 | 23 | 1,930 |
| ECS Fargate Ingestion Gateway | 2 tasks x 1 vCPU / 2 GB | 76 | 6,380 |
| Internal ALB (mTLS) | 1 ALB + LCUs | 27 | 2,270 |
| AWS Network Firewall | 2 endpoints | 577 | 48,470 |
| NAT Gateway | 2 | 82 | 6,890 |
| Amazon MSK | 3 x kafka.m7g.large + 900 GiB | 563 | 47,290 |
| RDS integration_control | db.m6g.large Multi-AZ, 100 GiB | 289 | 24,280 |
| RDS recon_db | db.r6g.large Multi-AZ, 300 GiB, backups | 469 | 39,400 |
| Amazon MWAA | small environment | 400 | 33,600 |
| S3, KMS, Secrets Manager | ~0.5 TB year 1, 5 CMKs, 10 secrets | 34 | 2,860 |
| AWS Direct Connect | 2 x 1 Gbps dedicated ports + transfer | 439 | 36,880 |
| Transit Gateway | 2 attachments | 73 | 6,130 |
| VPC interface endpoints | ~8 services x 3 AZs | 193 | 16,210 |
| API Gateway + WAF | webhook path | 17 | 1,430 |
| Amazon Managed Prometheus | ~20,000 series, 30 s scrape | 160 | 13,440 |
| Amazon OpenSearch | 3 x r6g.large.search + 300 GB | 435 | 36,540 |
| CloudWatch | managed-service logs, alarms | 50 | 4,200 |
| **Total AWS PRD (on-demand)** | | **~5,010** | **~4.2 lakh** |
| With 1-year Savings Plans / RIs (EC2, RDS, OpenSearch, ~30% off ~USD 2,330) | | ~4,310 | ~3.6 lakh |

Other costs:

| Item | Estimate / month | Note |
|---|---|---|
| DEV + QAS AWS accounts | ~INR 2.5 lakh combined | Smaller sizes, single-AZ RDS, scheduled off 20:00-08:00 and weekends |
| DR pilot light (ap-south-2) | ~INR 8,400 | S3 replica storage and snapshot copies only; compute built on demand |
| PagerDuty | ~INR 17,000 | ~5 responders, Business plan (non-AWS) |

Cost levers if the budget is tight: replace AWS Network Firewall with Route 53 Resolver DNS Firewall plus an egress proxy (saves ~INR 40,000), use one Direct Connect port plus VPN backup (~INR 18,000), drop OpenSearch to 2 nodes in non-prod only. None of these change the functional design. For comparison, CPI or an iPaaS would add a subscription on top of most of the AWS cost, because Kafka-style buffering, reconciliation and audit storage would still be needed.

## 4. Decision log

| ID | Decision | Date | Approved by |
|---|---|---|---|
| ADR-01 | Hybrid ODP delta + nightly bulk over CPI/SLT/iPaaS/batch | Project Day 2 | Rajesh Venkataraman (pending) |
| ADR-02 | Amazon MSK over Kinesis/RabbitMQ | Project Day 2 | Marcus Wei (pending) |
| ADR-03 | Internal ALB mTLS for agent ingress; API Gateway only for webhooks | Project Day 2 | Rajesh Venkataraman (pending) |
| ADR-04 | RDS PostgreSQL over Aurora at current size | Project Day 2 | Marcus Wei (pending) |

## 5. References

- AWS Pricing Calculator, https://calculator.aws (ap-south-1).
- AWS documentation: Amazon MSK, Application Load Balancer mutual TLS, API Gateway mutual TLS (regional custom domains), S3 Object Lock.
- SAP Help Portal: ODP-based data extraction via OData; SAP Java Connector.
- G. Hohpe, B. Woolf, *Enterprise Integration Patterns*, 2003.
