# DGM_Deployment_Architecture - Deployment architecture (PRD, account mer-int-prod)

Compute, storage and networking resources for production in ap-south-1 across 3 AZs, with the pilot-light DR copy in ap-south-2 (Hyderabad). Sizing arithmetic for 10x volume is in D1 section 11.
Deployed by Helm charts through Argo CD; Loader and Transformation Engine use blue-green releases with per-domain feature flags.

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
