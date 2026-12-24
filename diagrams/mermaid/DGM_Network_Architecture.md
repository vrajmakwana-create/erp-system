# DGM_Network_Architecture - Network architecture: Pune DC to AWS ap-south-1

Connections are opened only from the Pune DC towards AWS (agent push and job polling), except the FinSight webhook, which enters through API Gateway with WAF. FinSight is reached through NAT Gateway and AWS Network Firewall with an FQDN allowlist.
All hops are TLS 1.3 (TLS 1.2 minimum where SAP ICM requires it); agent to Ingestion Gateway is mTLS. Rule numbers match the firewall table in D1 section 10.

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
