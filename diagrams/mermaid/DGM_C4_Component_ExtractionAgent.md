# DGM_C4_Component_ExtractionAgent - C4 Level 3: SAP Extraction Agent

Internal components of the on-prem SAP Extraction Agent (Pune DC). The Concurrency Governor and Bandwidth Shaper enforce the B8.3 limits (40 of 50 RFC/HTTP sessions, 100 Mbps in business hours).
All traffic is outbound from the DC; the agent pulls its job list from the Ingestion Gateway, so no inbound firewall rule into the DC is needed.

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
