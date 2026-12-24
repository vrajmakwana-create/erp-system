| Field | Value |
|---|---|
| Document ID | D9b |
| Title | Technical Handoff for Client IT - SAP S/4HANA to Zetheta FinSight Integration |
| Version | v1.0 |
| Date | Project Day 13 |
| Author | `Vinet Kakadea` (Forward Deployed Engineer, Zetheta) |
| Audience | Rajesh Venkataraman (VP IT Infrastructure), Priya Deshmukh (SAP Basis), Meridian network, security and IT operations teams |
| Status | For review and sign-off |

This document lists everything the integration changes or needs in Meridian's landscape and how it is supported. Architecture detail is in D1 (`docs/D1_Integration_Architecture_v1.md`); deployment and rollback steps in D8 (`runbooks/D8_Deployment_Runbook_v1.md`); alerts in D6. Sections follow the Appendix H template.

## Section 1: Changes to SAP environment

### 1.1 Summary

| Change type | What | Count |
|---|---|---|
| Custom CDS views (`Z_*`, extraction-enabled with `@Analytics.dataExtraction`) | Wrappers or new views where standard views are not delta-capable | 11 |
| OData services (SEGW, "ODP extraction" redefinition) | Registered in SAP Gateway, system alias LOCAL | 12 |
| ODP subscriptions | Subscriber `INT_FINSIGHT`, one per delta provider (created by the first delta-init) | 8 delta + 4 full |
| Technical user and role | `INT_FINSIGHT` (type System), role `Z_INT_FINSIGHT_READ` | 1 + 1 |
| Certificates | X.509 client certificate for `INT_FINSIGHT` (HTTPS), SNC for RFC | 2 |
| RFC destinations (SM59) | **None created in SAP.** The agent is an external JCo client that logs on through logon group `INTEGRATION`; SAP makes no outbound calls | 0 |
| IDoc partner profiles (WE20) | **None.** Existing bank statement inbound (FINSTA01 / MT940 from banks) is unchanged; we read its results from FEBKO/FEBEP | 0 |
| SAP standard code changes, table triggers (SLT), RFC_READ_TABLE use | **None** | 0 |

### 1.2 Custom CDS views and OData services

| Source | OData service (`/sap/opu/odata/sap/...`) | CDS view(s) | Custom objects |
|---|---|---|---|
| SRC-001 GL | `ZFI_GL_JOURNALENTRY_ODP_SRV` | I_JournalEntryItem (+ I_JournalEntry), `Z_C_JOURNALENTRYTAX` (BSET GST lines) | `Z_C_JOURNALENTRYTAX` |
| SRC-002 AP | `ZFI_AP_OPENITEM_ODP_SRV` | I_OperationalAcctgDocItem (KOART='K'), I_Supplier | wrapper if needed |
| SRC-003 AR | `ZFI_AR_OPENITEM_ODP_SRV` | I_OperationalAcctgDocItem (KOART='D'), I_Customer, `Z_C_CUSTOMERCREDIT` | `Z_C_CUSTOMERCREDIT` |
| SRC-004 Cost centre | `ZCO_COSTCENTER_ODP_SRV` | I_CostCenter, I_CostCenterText, `Z_C_COSTCENTERHIERFLAT` | `Z_C_COSTCENTERHIERFLAT` |
| SRC-005 Profit centre | `ZCO_PROFITCENTER_ODP_SRV` | I_ProfitCenter, I_ProfitCenterText, `Z_C_PROFITCENTERHIERFLAT` | `Z_C_PROFITCENTERHIERFLAT` |
| SRC-006 Material ledger | `ZCO_MATLEDGER_ODP_SRV` | `Z_C_MATLEDGERPERIOD` (CKMLCR, MBEW) | `Z_C_MATLEDGERPERIOD` |
| SRC-007 Purchase orders | `ZMM_PURCHASEORDER_ODP_SRV` | I_PurchaseOrderAPI01, I_PurchaseOrderItemAPI01, `Z_C_PURCHASEORDERHISTORY` | `Z_C_PURCHASEORDERHISTORY` |
| SRC-008 Sales orders | `ZSD_SALESORDER_ODP_SRV` | I_SalesOrder, I_SalesOrderItem | wrapper if needed |
| SRC-009 Fixed assets | `ZFI_FIXEDASSET_ODP_SRV` | I_FixedAsset, I_FixedAssetAssgmt, `Z_C_ASSETVALUATION` | `Z_C_ASSETVALUATION` |
| SRC-010 Bank statements | `ZFI_BANKSTATEMENT_ODP_SRV` | `Z_C_BANKSTATEMENTITEM` (FEBKO, FEBEP) | `Z_C_BANKSTATEMENTITEM` |
| SRC-011 Budget vs actual | `ZCO_BUDGETACTUAL_SRV` | `Z_C_COBUDGETACTUAL` (COSP, COSS) | `Z_C_COBUDGETACTUAL` |
| SRC-012 Inventory | `ZMM_INVENTORY_ODP_SRV` | I_MaterialStock (MARD, MBEW) | wrapper if needed |
| Reconciliation | (read by `ZFI_GL_JOURNALENTRY_ODP_SRV` totals entity) | `Z_C_GLTRIALBALANCE` (ACDOCA ledger 0L by RBUKRS, RACCT, GJAHR, POPER) | `Z_C_GLTRIALBALANCE` |

All custom views carry DCL access controls restricting BUKRS to MC01, MC02, MC03 (and plants PL01-PL07 where relevant). The list of custom views is open item OI-01 in D3; final names are fixed by the ABAP team.

### 1.3 Transport requests

| Transport | Content | Path | Owner |
|---|---|---|---|
| `S4DK9A0101` | Custom CDS views and DCLs (section 1.2) | S4D -> S4Q -> S4P | ABAP team / Priya Deshmukh |
| `S4DK9A0102` | SEGW projects and OData service registration (12 services) | S4D -> S4Q -> S4P | ABAP team |
| `S4DK9A0103` | PFCG role `Z_INT_FINSIGHT_READ` | S4D -> S4Q -> S4P | Priya Deshmukh |
| `S4DK9A0104` | DCL access control refinements (company code/plant) | S4D -> S4Q -> S4P | ABAP team |
| `S4DK9A0105` | Documentation: ICM/Web Dispatcher settings, logon group `INTEGRATION` | S4D -> S4Q -> S4P | Priya Deshmukh |
| `S4DK9A0106` | Support-pack checklist entry (integration contract test after each SP in QAS) | S4D -> S4Q -> S4P | Priya Deshmukh |

Transport numbers are placeholders until the transports are released in S4D. Activation in each system after import: `/IWFND/MAINT_SERVICE` (add service, system alias LOCAL, ICF node active in SICF); test `$metadata` in `/IWFND/GW_CLIENT`. The user `INT_FINSIGHT` is created per system with SU01 (not transported).

### 1.4 ODP subscriptions
- Created by the agent's delta initialisation (D8 step 16), visible in ODQMON under subscriber `INT_FINSIGHT`, subscription type delta, one per provider (GL, AP, AR, Bank, Material ledger, PO, SO, Inventory). Tier 3 providers are read in full or by change date, so they hold no delta queue.
- ODQ retention for unconfirmed requests: **7 days** (at least the 72 h agreed in RSK-14). The agent confirms a delta only after the data is durably stored in Kafka (FR-05), so data is never removed from ODQ before it is safe.
- Polling: once per 30 minutes per provider, staggered GL :00, AP :03, AR :06, Bank :09, Material ledger :12, PO :15, SO :18, Inventory :21 (and +30). The scheduler refuses a second request inside 30 minutes.

## Section 2: Network and firewall requirements

| Rule | Source | Destination | Port / protocol | Purpose |
|---|---|---|---|---|
| FW-01 | Agent VMs 10.20.50.11, 10.20.50.12 (integration VLAN 10.20.50.0/24) | SAP Web Dispatcher | 44300/TCP HTTPS | ODP OData |
| FW-02 | Agent VMs | SAP message server / gateway | 3600/TCP, 3300/TCP (SNC) | JCo RFC via logon group |
| FW-03 | Agent VMs | Internal ALB, Integration VPC 10.60.0.0/16 | 443/TCP mTLS | Data push, job polling |
| FW-04 | Agent VMs | OTel collector NLB | 4317/TCP TLS | Traces, metrics, logs |
| FW-05 | Agent VMs | AWS VPC interface endpoints (Secrets Manager, STS) | 443/TCP | Certificate and secret sync |
| FW-06 | Agent VMs | Route 53 Resolver inbound endpoint | 53/UDP+TCP | Private DNS (`*.mer-int.internal`) |
| FW-07 | AWS private subnets | `api.finsight.zetheta.com`, `auth.finsight.zetheta.com` | 443/TCP | FinSight (AWS-side, FQDN allowlist) |
| FW-08 | FinSight egress IPs | API Gateway `/webhooks/finsight` | 443/TCP | Webhooks (AWS-side) |
| FW-11 | Meridian Nagios | Agent VMs | 8443/TCP | `/healthz` checks |
| FW-12 | Meridian and Zetheta ops users | Internal ALB (Grafana, Ops Console) | 443/TCP | Azure AD SSO + MFA |
| FW-13 | Any AWS source | Pune DC | all | **Deny** (no inbound from AWS) |

Connectivity: MPLS CE router -> AWS Direct Connect (Mumbai, 2 x 1 Gbps dedicated, private VIF, BGP) -> Direct Connect Gateway -> Transit Gateway (routes the DC prefixes only to the Integration VPC). Backup: site-to-site IPsec VPN (two tunnels, IKEv2, AES-256-GCM, SHA-384), shaper drops to 50 Mbps on VPN. MPLS QoS class "integration" policed at 100 Mbps 09:00-19:00 IST Mon-Sat, 300 Mbps otherwise. DNS: conditional forwarder for `mer-int.internal` to the Route 53 Resolver inbound endpoint.

Agent VMs (Meridian provides): 2 x RHEL 9, 4 vCPU, 16 GB RAM, 200 GB LUKS2-encrypted spool, on separate hypervisor hosts, keepalived heartbeat between them, NTP to the DC time source.

## Section 3: Performance impact assessment

| Resource | Limit / design | Expected at today's volume (1x) | At 10x design volume | How Basis can see it |
|---|---|---|---|---|
| SAP connections (RFC + HTTP sessions) | Max 40 of the 50 allocated = 28 OData + 12 RFC (global semaphore in agent; D1 section 13.4) | 2-6 concurrent, mostly during the 3-minute provider slots | <= 16 concurrent at peak, 40 hard cap (RFC <= 12) | SM04, SM66 (user `INT_FINSIGHT`) |
| Dialog work processes | Max 4 parallel requests per provider | Average ~0.1 work process (8 providers x ~20 s per 30 min); peak 4 for < 1 min | Average ~0.5-1, peak 4 | SM50/SM66, ST03N (user `INT_FINSIGHT`) |
| ODP delta frequency | Once per 30 min per provider | 8 delta requests per 30 min, 3 minutes apart | Same | ODQMON request timestamps |
| Rows per request | Package 50,000 rows, 60 s timeout | GL ~2,500 rows per window | GL ~25,000 rows per window (1 package) | ODQMON |
| HANA CPU | - | Estimated < 1% average (delta reads from ODQ and indexed CDS access) | Estimated < 3% average | HANA cockpit; validated in QAS during TST-NFR-002 and TST-NFR-005 (D7) |
| ODQ storage | 7-day retention | ~0.6 GB (175,000 records/day x ~0.5 KB x 7) | ~6 GB | ODQMON, DB02 |
| Network | 100 Mbps cap in business hours | ~0.01 Mbps average, bursts ~0.2 Mbps | ~0.1 Mbps average, bursts ~1.1 Mbps (D1 section 11.2) | MPLS NetFlow, agent shaper metric |
| Historical load (one time) | Weekend nights, 4 parallel, 300 Mbps cap | ~126M records over 2-3 weekend windows (~10.5 h of extraction) | n/a | ST03N, SM66 during the windows |

The CPU figures are estimates. They are confirmed in QAS before go-live, and the result is attached to the CAB pack. Go-live needs: dialog response time increase <= 10% during the concurrency test, no work-process starvation, and no ST22 dumps for `INT_FINSIGHT`.

**Batch job schedule considerations:**
- No extraction during the RGGBS000 batch window 01:00-04:30 IST. Catch-up starts at 04:45; the backlog is about 26,000 records today, cleared in under 5 minutes.
- Tier 3 daily loads (cost/profit centres, assets, budget) run sequentially at 05:00 after the batch window, before business hours, and finish by 07:00.
- No extraction during SAP maintenance (2nd/4th Saturday 22:00-06:00). The first run afterwards repeats the last delta.
- The integration schedules no SAP background jobs. The only SAP-side housekeeping is the existing ODQ reorganisation job, now with a 7-day retention for `INT_FINSIGHT`.
- Month-end close: polling stays at 30 minutes (no increase). If Basis asks, Tier 2 polling can be stretched to 60 minutes by configuration during WD-1 to WD+2.

## Section 4: Security requirements

### 4.1 Service account
- `INT_FINSIGHT`: user type **System** (no dialog logon, no password expiry prompts), user group `INTEGRATION`, logon only by X.509 certificate (CERTRULE mapping) for HTTPS and SNC for RFC. Basic authentication over TLS is a documented fallback only, disabled by default.
- One user per system (S4D, S4Q, S4P), each with its own certificate.

### 4.2 Authorisation objects (role `Z_INT_FINSIGHT_READ`)

| Object | Values | Purpose |
|---|---|---|
| S_SERVICE | SRV_TYPE `HT`; SRV_NAME = hash values of the 12 services only | Call the registered OData services |
| S_RFC | RFC_TYPE `FUNC`; RFC_NAME = `BAPI_COSTCENTERGROUP_GETDETAIL`, `BAPI_PROFITCENTERGRP_GETDETAIL`, `RFC_PING`; ACTVT 16 | Named RFC/BAPI hierarchy reads only |
| S_RO_OSOA | Only if an ODP context other than ABAP CDS (e.g. SAPI DataSources) is used; otherwise not assigned. Confirm with STAUTHTRACE in QAS | DataSource authorisation for ODP |
| ODP/ODQ runtime objects | As recorded by STAUTHTRACE for the ODP OData runtime in QAS | Subscribe to and read deltas |
| F_BKPF_BUK, F_LFA1_BUK, F_KNA1_BUK, F_FEBB_BUK | ACTVT 03; BUKRS MC01, MC02, MC03 | Display accounting, vendor, customer, bank statement data |
| K_CSKS, K_PCA | ACTVT 03; KOKRS MCCA | Display cost and profit centres |
| A_S_ANLKL | ACTVT 03; MC01-MC03 | Display assets |
| M_BEST_BSA, V_VBAK_AAT, M_MATE_WRK | ACTVT 03; plants PL01-PL07 | Display POs, sales orders, material data |

**Not granted:** `S_TABU_DIS`, `S_TABU_NAM` (generic table access), `RFC_READ_TABLE`, `S_DEVELOP`, `S_ADMI_FCD`, `S_RFC` with `*`, `SAP_ALL`/`SAP_NEW`, any activity other than 03/16. Security test TST-SEC-002 (D7) verifies these denials.

### 4.3 Certificates and secrets

| Certificate / secret | Issuer | Validity | Renewal |
|---|---|---|---|
| `INT_FINSIGHT` client certificate (HTTPS to Web Dispatcher) | Meridian enterprise PKI | 1 year | Basis + FDE, 30 days before expiry; STRUST and CERTRULE |
| SNC PSE for RFC | Meridian enterprise PKI | 1 year | Basis |
| Agent mTLS client certificate (agent -> AWS) | Meridian enterprise PKI | 90 days | Agent renews automatically 14 days before expiry |
| FinSight OAuth client secrets (one per tenant) | Zetheta FinSight | 90-day rotation | AWS Secrets Manager rotation, two valid secrets during overlap |
| Webhook HMAC key | Zetheta | 90-day rotation | Secrets Manager |

Secrets are never stored in code, images or logs. The agent reads them from a local Vault agent cache that refreshes from AWS Secrets Manager every 12 h over the private link.

## Section 5: Monitoring integration

| Meridian tool | What it receives | How |
|---|---|---|
| **Nagios** (existing) | Active checks: agent VMs `/healthz` (FW-11, every 60 s), disk, spool size. Passive checks: P1 alerts (ALR-001, ALR-017, ALR-028, ALR-030) and the pipeline health status per domain | Alertmanager -> NRDP passive check results; host group `mer-int` |
| **Grafana** (existing, Azure AD SSO) | Integration overview dashboard with the 12 Appendix F panels (MON-001..MON-012), SAP-impact dashboard, reconciliation dashboard | Data source Amazon Managed Prometheus (SigV4, read-only role); JSON in `monitoring/grafana_dashboard_integration_overview.json` |
| Email / MS Teams | P2/P3 notifications, daily reconciliation report | Teams channel `#int-ops`, finance exception channels; SES email |
| PagerDuty (Zetheta) | P1 24x7, P2 business hours | Services `MER-INT-P1`, `MER-INT-P2` |
| Zabbix / SCOM | Not used at Meridian; Nagios is the standard | - |

Access: Meridian IT operations get the Azure AD group `INT-OPS-VIEWER` (dashboards, Ops Console read-only). Priya Deshmukh gets the SAP-impact dashboard and alert emails for ALR-005, ALR-006, ALR-007, ALR-025. Rajesh Venkataraman's team gets ALR-008 (bandwidth) and ALR-030 (link).

## Section 6: Support handover

### 6.1 Support model

| Level | Who | Scope | Hours | Response |
|---|---|---|---|---|
| L1 | Meridian IT service desk / NOC | Watch Nagios and Grafana, acknowledge Nagios alerts, run the first steps of RB-01..RB-17 (D8 section 13), open ITSM ticket, page the FDE on-call if PagerDuty has not | 24x7 | Within 15 min |
| L2 | Zetheta FDE on-call (PagerDuty schedule `MER-INT-FDE`; D6 calls this the first paged level) | Diagnosis, feature flags, DLQ replay, rollback, coordination | P1 24x7, P2 business hours | P1 ack 5 min / resolve 1 h; P2 ack 15 min / resolve 4 h |
| L3 | Zetheta Integration Lead and engineering; Marcus Wei (FinSight platform, AWS); Priya Deshmukh (SAP Basis); Meridian network team | Code fixes, platform issues, SAP and network root causes | Business hours; P1 on call | 15 min business hours, 30 min out of hours for P1 |
| Business | GL/AP/AR/Controlling owners | Business exception queue (bad master data, GST numbers) | Business hours | Ack 1 business day |

### 6.2 Escalation
FDE on-call -> Zetheta Integration Lead (P1 not acknowledged in 10 min or not mitigated in 30 min) -> Marcus Wei (platform) or Rajesh Venkataraman / Priya Deshmukh (client). The CFO office and Internal Audit are informed when Tier 1 data is stale for more than 4 h or a reconciliation break is unexplained at 09:00 IST.

### 6.3 RACI after handover

| Activity | Meridian IT ops | Priya (SAP Basis) | Rajesh (VP IT) | Zetheta FDE | Zetheta Integration Lead | Marcus Wei |
|---|---|---|---|---|---|---|
| 24x7 monitoring and L1 triage | R | I | A | C | I | I |
| Incident resolution (integration services) | C | C | I | R | A | C |
| SAP-side issues (ODQ, sessions, auth, SP imports) | I | R/A | I | C | I | - |
| Network / Direct Connect / VMs | C | - | R/A | C | I | I |
| FinSight platform issues | I | - | I | C | A | R |
| Changes to integration (releases) | I | C | A (CAB) | R | R | C |
| SAP transports for integration objects | - | R/A | I | C | C | - |
| Secret and certificate rotation | I | R (SAP certs) | A | R (FinSight/agent) | I | C |
| Quarterly access review (`INT_FINSIGHT`, Azure AD groups) | C | R | A | C | I | - |

### 6.4 Knowledge transfer schedule (during hypercare)

| Session | Audience | Content | Duration |
|---|---|---|---|
| KT-1 | Meridian IT ops, NOC | Architecture overview, dashboards, Nagios checks, L1 runbook steps | 2 h |
| KT-2 | SAP Basis | ODQMON handling, session budget, support-pack checklist, role and certificates | 2 h |
| KT-3 | Network team | Direct Connect, VPN failover drill, shaper and QoS | 1.5 h |
| KT-4 | Finance owners | Business exception queue, GST quarantine, daily recon report | 1.5 h |
| KT-5 | All | Incident simulation (DLQ growth and token failure) using RB-03 and RB-08 | 2 h |

## Section 7: Maintenance schedule

| Activity | Schedule | Coordination |
|---|---|---|
| SAP maintenance | 2nd and 4th Saturday 22:00-06:00 IST | Integration pauses automatically from the calendar; Basis informs FDE of overruns |
| SAP batch window (RGGBS000) | Daily 01:00-04:30 IST | Extraction blackout |
| FinSight maintenance | 1st Sunday 02:00-06:00 IST | Loader pauses; Kafka buffers; drain from 06:00 |
| SAP support packs / upgrades | Per Basis calendar | Import into QAS at least 2 weeks before PRD; the integration contract test (`$metadata` fingerprints of all 12 services) runs in QAS and must pass before PRD import. Breaking changes follow D4 section 10 |
| Agent VM OS patching | Monthly, 3rd Saturday 22:00-24:00 IST | Patch passive VM, fail over, patch the other (no data loss; spool covers gaps) |
| EKS / MSK / RDS version upgrades | Quarterly, standard release window (Tue-Thu 19:30-22:30) | Blue-green or rolling; CAB standard change |
| Integration releases | Tue-Thu 19:30-22:30 IST; never in month-end freeze (WD-3 to WD+3) | CAB; D8 section 8 |
| Certificate and secret rotation | 90 days (agent, FinSight secrets), yearly (SAP certificates) | Alerts 30 days before expiry |
| DR drill (ap-south-2) | Every 6 months | D8 section 11.5; evidence to Internal Audit |
| Access review | Quarterly | Basis + Integration Lead |

**Change management:** every production change goes through Meridian's CAB with a risk assessment and rollback plan (D8). Integration releases are standard changes after the first three successful releases. SAP transports for integration objects follow the normal S4D -> S4Q -> S4P path with Basis approval. Emergency changes need ECAB approval by Rajesh Venkataraman and the Zetheta Integration Lead.
