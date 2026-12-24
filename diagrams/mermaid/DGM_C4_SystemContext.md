# DGM_C4_SystemContext - C4 Level 1: System Context

The Meridian-FinSight Integration Platform (in scope, blue) sits between SAP S/4HANA in the Pune DC and Zetheta FinSight 4.2 in AWS ap-south-1.
Grey systems are context only (no data flow in this phase); dashed lines are later-phase or existing flows. Draw.io version: `diagrams/drawio/DGM_C4_SystemContext.drawio`.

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
