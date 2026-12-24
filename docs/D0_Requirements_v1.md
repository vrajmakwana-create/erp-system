# D0 - Requirements Document

| Field | Value |
|---|---|
| Document ID | D0 |
| Title | Requirements: SAP S/4HANA to Zetheta FinSight Integration (Meridian Manufacturing Ltd.) |
| Project | 493560B - Custom API Integration between Client's ERP and Financial Analytics Platform |
| Version | v1.0 |
| Date | Project Day 1 |
| Author | `Vinet Kakadea`, Forward Deployed Engineer (FDE), Zetheta |
| Status | Draft for stakeholder review |
| Related | D1 `D1_Integration_Architecture_v1.md`, D1a `D1a_Risk_Register_v1.md`, D1b `D1b_Technology_Stack_Justification_v1.md` |

## 1. Purpose

This document records what the integration between Meridian's SAP S/4HANA (PRD, client 500) and Zetheta FinSight 4.2 must do, under which constraints, and how success is measured. Every later deliverable (D1 to D9) traces back to the requirement IDs here (`FR-nn`, `NFR-nn`).

## 2. Business context and problem statement

Meridian Manufacturing Ltd. (INR 2,400 crore revenue, 7 plants, 3 company codes) runs finance and operations on SAP S/4HANA 2023 FPS02 in its Pune data centre. Management reporting today depends on overnight batch jobs, so the CFO sees figures with a delay of about 24 hours. Zetheta FinSight 4.2 (AWS ap-south-1) will provide financial analytics, but it needs a governed, near-real-time feed from SAP that does not degrade SAP performance and that internal audit can trace record by record.

| Company code | Plants | Monthly transactions (B8.2) | FinSight tenant |
|---|---|---|---|
| MC01 | PL01 Pune 480,000; PL02 Nashik 320,000; PL03 Aurangabad 280,000 | 1,080,000 | `TNT-MER-MC01` |
| MC02 | PL04 Ahmedabad 190,000; PL05 Rajkot 220,000 | 410,000 | `TNT-MER-MC02` |
| MC03 | PL06 Chennai 340,000; PL07 Coimbatore 270,000 | 610,000 | `TNT-MER-MC03` |
| **Total** | 7 plants | **2,100,000** (~70,000/day) | 3 tenants |

Controlling area MCCA, fiscal year variant V3 (April-March), local and group currency INR, exchange rate type M.

## 3. Business objectives

| ID | Objective | Measure | Owner |
|---|---|---|---|
| BO-01 | Cut reporting latency for cash, payables, receivables and GL from ~24 h to under 1 h | Tier 1 freshness P95 <= 45 min | Ananya Krishnan (CFO) |
| BO-02 | Give plant and operations leaders same-day cost and inventory variance | Tier 2 freshness P95 <= 60 min; Tier 3 by 07:00 IST | Fatima Al-Hassan |
| BO-03 | Prove every rupee in FinSight matches SAP | Zero unexplained reconciliation breaks by T+1 09:00 IST | Dr. Sanjay Kulkarni |
| BO-04 | Protect SAP production performance | No breach of RFC (50), ODP (30 min) or batch-window limits; zero dialog-user incidents caused by integration | Priya Deshmukh |
| BO-05 | Run the integration as a supported production service | 99.5% business-hours availability per month; P1 ack 5 min | Rajesh Venkataraman |
| BO-06 | Keep the FinSight contract stable and efficient | 0 breaking contract changes without a version bump; stay within 480 req/min normal load + 60 req/min retry budget (540 of the 600 req/min tenant limit, 60 headroom) | Marcus Wei |
| BO-07 | Handle growth without redesign | Sized for 10x volume (700,000 transactions/day); 5x festival spike absorbed within SLA | Rajesh Venkataraman |

## 4. Scope

### 4.1 In scope

- One-way data flow SAP S/4HANA PRD (client 500) -> FinSight for the 12 source domains in section 6, for company codes MC01, MC02, MC03.
- Near-real-time ODP delta extraction (Tier 1 and 2) and daily bulk/delta extraction (Tier 3); one-time historical load (section 6.3).
- Transformation (structural, semantic, fiscal period, currency carry-through, hierarchy flattening, GST preservation), data quality validation, lineage.
- Loading into FinSight API v2 (DST-001 to DST-012) with OAuth 2.0, idempotency and rate-limit handling.
- Error handling (10 error classes), DLQ and replay, business exception routing.
- Reconciliation (batch and daily) and audit trail retained 8 years.
- Monitoring, alerting, runbooks, test plan, stakeholder communications (D6 to D9).
- Environments DEV (S4D client 100), QAS (S4Q client 300), PRD (S4P client 500) with FinSight `-SBX` tenants in non-prod.

### 4.2 Out of scope

| Item | Reason / where handled |
|---|---|
| Write-back from FinSight to SAP | Analytics is read-only; no business case yet |
| Salesforce CRM and Siemens Opcenter MES data flows | Existing interfaces into SAP; FinSight gets their effect via SAP documents |
| Snowflake DW feed | Later phase; curated S3 data is structured so Snowflake can load it (Snowpipe) without pipeline changes |
| FinSight dashboard design | Owned by Zetheta FinSight product team; we deliver data and freshness metadata |
| Changes to SAP standard code or the RGGBS000 batch job | Not allowed; only custom CDS views (`Z_*`) and OData service registration via transports |
| GST return filing (GSTR-1/2B/3B) | Remains in SAP India localisation |
| Non-Indian processing or DR | Prohibited by RBI localisation constraint |

## 5. Technology landscape (B8.1)

| System | Product / version | Role | Volume | Relation to integration |
|---|---|---|---|---|
| ERP | SAP S/4HANA 2023 FPS02 (on-prem, Pune DC) | Source of financial and operational data | ~2.1M transactions/month | Source |
| Analytics | Zetheta FinSight 4.2 (AWS ap-south-1) | Financial analytics and reporting | n/a | Target |
| CRM | Salesforce Enterprise Winter '24 | Orders, pipeline | ~45K records/month | Context only |
| MES | Siemens Opcenter 2023.1 | Shop-floor production | ~8.5M events/month | Context only |
| Data warehouse | Snowflake Enterprise | Historical storage | ~15 TB | Later phase |
| Identity | Azure Active Directory | AuthN/AuthZ, ~3,200 users | n/a | SSO for Grafana and Ops UI |
| Monitoring | Nagios + Grafana | Client IT standard | n/a | Receives health checks and dashboards |
| Network | MPLS + SD-WAN, avg 450 Mbps | Inter-site and DC-to-AWS | n/a | Carries integration traffic (25% cap) |

## 6. Source data domains

### 6.1 The 12 source domains

Tier assignment follows the freshness tiers in `_reference/DESIGN_BASELINE.md`. Volume shares are planning estimates of the 2.1M monthly transactions, to be validated in week 1 with ST03N and ODQMON statistics from Priya Deshmukh. Standard CDS views that are not extraction-enabled are wrapped in custom `Z_*` views with `@Analytics.dataExtraction.enabled: true` (see D1 section 7.1).

| ID | Domain | SAP CDS view(s) | Underlying tables (Appendix A) | Key fields | Method | Frequency | Tier | Est. share / month | Target |
|---|---|---|---|---|---|---|---|---|---|
| SRC-001 | General Ledger | I_JournalEntryItem (+ I_JournalEntry header) via `ZFI_GL_JOURNALENTRY_ODP_SRV` | ACDOCA, BKPF, BSEG | RBUKRS, GJAHR, BELNR, BUZEI, RACCT, HSL, RHCUR, PRCTR, KOSTL, BLART, BUDAT | ODP delta | 30 min | 1 | 35% (735,000) | DST-001 |
| SRC-002 | Accounts Payable | I_OperationalAcctgDocItem (KOART='K') + I_Supplier | BSIK/BSAK, LFA1, LFC1 | BUKRS, LIFNR, BELNR, GJAHR, AUGDT, AUGBL, ZTERM, STCD1/STCD2 (GSTIN/PAN) | ODP delta | 30 min | 1 | 12% (252,000) | DST-002 |
| SRC-003 | Accounts Receivable | I_OperationalAcctgDocItem (KOART='D') + I_Customer | BSID/BSAD, KNA1, KNC1 | BUKRS, KUNNR, BELNR, GJAHR, AUGDT, AUGBL, ZTERM, STCD1 | ODP delta | 30 min | 1 | 10% (210,000) | DST-003 |
| SRC-004 | Cost Centre | I_CostCenter, I_CostCenterText, hierarchy | CSKS, CSKT, SETNODE, SETLEAF | KOKRS, KOSTL, DATAB, DATBI, KOSAR, VERAK, KHINR, BUKRS | Full/delta | Daily 05:00 IST | 3 | <1% (~2,500 objects) | DST-004 |
| SRC-005 | Profit Centre | I_ProfitCenter, I_ProfitCenterText | CEPC, CEPCT | PRCTR, KOKRS, DATAB, DATBI, SEGMENT, KHINR | Full/delta | Daily 05:00 IST | 3 | <1% (~600 objects) | DST-005 |
| SRC-006 | Material Ledger | I_MaterialLedger* family (custom wrapper if needed) | CKMLCR, MBEW | MATNR, BWKEY, BWTAR, POPER, BDATJ, STPRS, VERPR, SALK3 | ODP delta | 30 min | 2 | 8% (168,000) | DST-006 |
| SRC-007 | Purchase Orders | I_PurchaseOrderAPI01, I_PurchaseOrderItemAPI01 | EKKO, EKPO, EKET | EBELN, EBELP, ETENR, BUKRS, LIFNR, MATNR, MENGE, NETPR, WERKS, EINDT | ODP delta | 30 min | 2 | 8% (168,000) | DST-007 |
| SRC-008 | Sales Orders | I_SalesOrder, I_SalesOrderItem | VBAK, VBAP, VBEP | VBELN, POSNR, ETENR, AUART, VKORG, KUNNR, NETWR, WAERK, WERKS | ODP delta | 30 min | 2 | 9% (189,000) | DST-008 |
| SRC-009 | Fixed Assets | I_FixedAsset, I_FixedAssetAssgmt | ANLA, ANLZ, ANLP | BUKRS, ANLN1, ANLN2, ANLKL, AKTIV, KOSTL, PRCTR, GJAHR, PERAF | Delta | Daily 05:00 IST | 3 | ~1% (~21,000 incl. depreciation lines) | DST-009 |
| SRC-010 | Bank Statements | Custom CDS `Z_C_BANKSTATEMENTITEM` | FEBKO, FEBEP | KUKEY, ESNUM, BUKRS, HBKID, HKTID, KWBTR, VALUT, VBLNR | ODP delta | 30 min | 1 | 3% (63,000) | DST-010 |
| SRC-011 | Budget vs Actual | Custom CDS `Z_C_COBUDGETACTUAL` | COSP, COSS (plan VERSN 000; actual WRTTP 01/04) | LEDNR, OBJNR, GJAHR, WRTTP, VERSN, KSTAR, WKG001-WKG016 | Full | Daily 05:00 IST | 3 | ~1% (~21,000 totals rows) | DST-011 |
| SRC-012 | Inventory | I_MaterialStock | MARD, MBEW | MATNR, WERKS, LGORT, LABST, INSME, SPEME, LBKUM, SALK3 | ODP delta | 30 min | 2 | 12% (252,000) | DST-012 |

Cross-domain reference: TCURR (KURST='M', FCURR, TCURR, GDATU, UKURS, FFACT, TFACT) read daily for derived INR values only.

### 6.2 Extraction schedule summary

| Tier | Providers | Offset within each 30-min cycle | Window |
|---|---|---|---|
| 1 | GL :00, AP :03, AR :06, Bank :09 | staggered 3 min | 04:45-01:00 IST next day, outside SAP maintenance |
| 2 | Material Ledger :12, PO :15, SO :18, Inventory :21 | staggered 3 min | same |
| 3 | Cost Centre, Profit Centre, Fixed Assets, Budget/Actual | 05:00 IST sequential (master data first) + on-demand | completes by 07:00 IST |

### 6.3 Historical load

Opening load of FY2024-25 (GJAHR 2024) and FY2025-26 year-to-date for Tier 1 and 2 domains, all open items regardless of age for AP/AR, and current master data. It runs as ODP initial loads (init with data transfer) in weekend nights outside the batch and maintenance windows at the 300 Mbps off-hours limit, before Wave 1 go-live.

## 7. Stakeholder matrix

| Persona | Role | Influence / interest | Key concerns | Communication style | What they evaluate | Engagement |
|---|---|---|---|---|---|---|
| Ananya Krishnan | CFO, executive sponsor | High / High | Freshness of cash, AP/AR and P&L; cost; go-live date; risk to month-end close | No jargon; KPIs, ROI, timelines, one-page summaries | Business value, freshness promises, risk communication | Fortnightly steering 30 min; D9 executive brief |
| Rajesh Venkataraman | VP IT Infrastructure | High / High | Stability of SAP and network, security compliance, SLA, change control (CAB) | Technical detail, risk assessment, SLA language | System stability impact, security, change management | Weekly technical review; D1, D8 runbook, CAB pack |
| Priya Deshmukh | SAP Basis Administrator | High (gatekeeper for SAP access) / Medium | RFC pool, work process usage, ODQ growth, transports, authorisations | SAP terms: transactions (SM59, ODQMON, ST03N, PFCG, STMS), OSS notes | Performance impact on SAP, RFC limits, transport management | SAP impact assessment (D1 section 13); role design review |
| Marcus Wei | Zetheta Platform Engineer | Medium / High | API contract stability, throughput, schema compatibility, rate limits | OpenAPI, JSON Schema, developer language | API contract stability, throughput expectations, schema compatibility | D2 OpenAPI review; shared Slack/Teams channel |
| Dr. Sanjay Kulkarni | Head of Internal Audit | High (can block go-live) / High | Completeness and accuracy proof, audit trail, segregation of duties, retention | Control frameworks, compliance language (ICFR, Companies Act sec 128) | Data integrity, audit trail, reconciliation accuracy | D5 recon spec walkthrough; daily recon report after go-live |
| Fatima Al-Hassan | Manufacturing Operations Director | Medium / High | Correct cost allocation by plant, production and inventory variances | Operational dashboards, variance reports | Cost allocation accuracy, production variance analysis | Monthly ops review; Tier 2/3 data samples per plant |

## 8. Functional requirements

| ID | Requirement | Priority | Source | Verified by |
|---|---|---|---|---|
| FR-01 | Extract Tier 1 domains (SRC-001, 002, 003, 010) via ODP delta every 30 min per provider, staggered as in 6.2. | Must | BO-01, B8.3 | TST-FUN |
| FR-02 | Extract Tier 2 domains (SRC-006, 007, 008, 012) via ODP delta every 30 min, staggered. | Must | BO-02 | TST-FUN |
| FR-03 | Extract Tier 3 domains (SRC-004, 005, 009, 011) daily at 05:00 IST and on demand from the Ops UI. | Must | BO-02 | TST-FUN |
| FR-04 | Perform the historical load in 6.3 using ODP initial load, resumable per package. | Must | BO-01 | TST-FUN |
| FR-05 | Advance an ODP delta token only after all packages of that delta are durably written to Kafka (acks=all); otherwise repeat the delta with the previous token. | Must | Data integrity | TST-FIN |
| FR-06 | Process ODP change modes (insert, update, delete) and SAP reversals (reversal document, STBLG) as separate records; never delete posted history in FinSight. | Must | Audit | TST-FUN |
| FR-07 | Route each record to the FinSight tenant of its company code (MC01->TNT-MER-MC01, MC02->TNT-MER-MC02, MC03->TNT-MER-MC03); reject unknown company codes as CLS-PRM-03. | Must | Multi-entity | TST-FUN |
| FR-08 | Map fiscal year variant V3 periods to FinSight `fiscalYear` (e.g. FY2025-26), `fiscalPeriod`, `calendarYear`, `calendarMonth`; flag special periods 013-016 with `isSpecialPeriod=true`. | Must | A6 | TST-FUN |
| FR-09 | Carry SAP amounts as extracted: amountLC (HSL, INR), amountTC (WSL, RWCUR), amountGC (KSL); convert only where SAP has no converted value, using TCURR type M at posting date. | Must | Accuracy | TST-FUN |
| FR-10 | Preserve CGST, SGST, IGST, UTGST and Cess as separate fields on every AP/AR/GL record carrying tax; never net them. | Must | B8.3 GST | TST-FUN |
| FR-11 | Flatten cost centre and profit centre hierarchies (SETNODE/SETLEAF, KHINR) into level columns with effective dates. | Must | A6 | TST-FUN |
| FR-12 | Validate every record against data quality rules `DQ-nnn` (D3/D5); quarantine failing records to the business exception queue and continue with clean records (e.g. invalid GSTIN on vendor master). | Must | Case study 3 | TST-FUN |
| FR-13 | Load master data (cost centres, profit centres) before dependent transactional batches of the same cycle; hold dependent records whose master data is missing for up to 2 cycles, then route to the business exception queue. | Must | Ref. integrity | TST-FUN |
| FR-14 | Send every FinSight write with an `Idempotency-Key` (SHA-256 of `S4H|{domain}|{businessKey}|{changeSeq}`), `X-Correlation-ID`, `X-Batch-ID`, `X-Source-System: S4H-MER-PRD`. | Must | Exactly-once effect | TST-FUN |
| FR-15 | Batch FinSight calls at max 1,000 records or 5 MB per call, one tenant and one domain per batch. | Must | FinSight API | TST-FUN |
| FR-16 | Classify every failure into one of the 10 error classes and apply the retry, circuit-breaker and DLQ policy in D4. | Must | Resilience | TST-FIN |
| FR-17 | Provide an Ops UI to search, inspect, correct and replay DLQ and business-exception records, with replay audit (who, when, why). | Must | Operability | TST-FUN |
| FR-18 | Attach a `lineage` block to every record (sapDocumentNumber, companyCode, fiscalYear, lineItem, extractionBatchId, kafkaOffset, transformVersion, finsightRecordId) and store it in recon_db and the immutable audit bucket. | Must | B8.3 audit | TST-REC |
| FR-19 | Reconcile every batch (count, debit/credit totals, amount control totals) and every company code/period daily against SAP and FinSight; publish the report by T+1 09:00 IST. | Must | BO-03 | TST-REC |
| FR-20 | Detect source schema changes (OData `$metadata` fingerprint and Schema Registry compatibility) before transformation, alert, and degrade only the affected domain. | Must | Case study 4 | TST-FIN |
| FR-21 | Enforce the SAP batch-window blackout (01:00-04:30 IST), SAP maintenance (2nd/4th Sat 22:00-06:00) and FinSight maintenance (1st Sun 02:00-06:00) from a calendar held in integration_control. | Must | B8.3 | TST-FUN |
| FR-22 | Throttle agent-to-AWS traffic to 100 Mbps 09:00-19:00 IST Mon-Sat and 300 Mbps otherwise. | Must | B8.3 | TST-NFR |
| FR-23 | Consume FinSight `batch.completed` / `batch.failed` webhooks and poll `GET /batches/{batchId}` for batches without a webhook after 10 min. | Must | Completeness | TST-FUN |
| FR-24 | Publish a per-tenant, per-domain "data as of" timestamp to FinSight metadata and Grafana so users see freshness. | Should | BO-01 | TST-FUN |
| FR-25 | Enable or disable each domain by feature flag `domain.<slug>.enabled` without redeployment. | Must | Wave go-live | TST-FUN |
| FR-26 | Support on-demand re-extraction for a domain, company code and date range (backfill) without duplicates. | Should | Operability | TST-FUN |
| FR-27 | Raise alerts (`ALR-nnn`) and notifications per D6 to PagerDuty, MS Teams and email with P1-P4 severity. | Must | BO-05 | TST-NFR |

## 9. Non-functional requirements

| ID | Category | Requirement | Target / measure |
|---|---|---|---|
| NFR-01 | Performance | Tier 1 freshness (SAP posting to visible in FinSight) | P95 <= 45 min, measured outside constraint windows |
| NFR-02 | Performance | Tier 2 freshness | P95 <= 60 min |
| NFR-03 | Performance | Tier 3 availability in FinSight | By 07:00 IST daily, >= 98% of days |
| NFR-04 | Performance | Pipeline processing time (ingest to FinSight 202) for a 30-min delta at 10x volume (70,000 records) | <= 10 min P95 |
| NFR-05 | Performance / SAP impact | SAP load per extraction: max 4 parallel requests per provider, 60 s per package, total sessions <= 40 | 0 breaches per month (SM66/ST03N) |
| NFR-06 | Scalability | Absorb a 5x festival spike (350,000 transactions/day) without data loss and within NFR-01/02 | Load test TST-NFR at 5x for 8 h |
| NFR-07 | Scalability | Architecture capacity headroom | 10x (700,000 transactions/day, ~1.75M records/day) by scaling replicas/nodes only |
| NFR-08 | Scalability | Add a company code or tenant | Config change + mapping only; <= 5 working days |
| NFR-09 | Availability | Business hours (09:00-19:00 IST Mon-Sat) | >= 99.5% per month (<= 1.3 h unplanned downtime) |
| NFR-10 | Availability / DR | Recovery objectives | Single-AZ loss: no manual action, RPO 0; region loss: RTO 4 h, RPO 15 min, DR in ap-south-2 |
| NFR-11 | Availability | Link outage tolerance at agent | Store-and-forward 24 h on encrypted spool; Kafka retains 7 days for FinSight outages |
| NFR-12 | Security | Encryption in transit | TLS 1.3 (1.2 minimum where SAP ICM requires); mTLS agent to Ingestion Gateway |
| NFR-13 | Security | Encryption at rest | AWS KMS CMKs for S3, MSK, RDS, EBS, OpenSearch; LUKS on agent spool |
| NFR-14 | Security | SAP least privilege | System-type user `INT_FINSIGHT`, display-only, no `S_TABU_DIS`/`S_TABU_NAM`, no `RFC_READ_TABLE`, `S_RFC` restricted to named function groups |
| NFR-15 | Security | Secrets management | No secrets in code, images or logs; FinSight secret and SAP cert in Secrets Manager; rotation <= 90 days |
| NFR-16 | Security | Access to ops tools | Azure AD SSO + MFA; RBAC roles viewer / operator / admin; all replays and config changes audited |
| NFR-17 | Compliance | Data residency | All processing and storage in ap-south-1, ap-south-2 or Pune DC only |
| NFR-18 | Compliance | Audit retention | Lineage and recon evidence immutable for 8 years (S3 Object Lock compliance mode; Companies Act 2013 sec 128) |
| NFR-19 | Compliance | Personal data (DPDP Act 2023) | Only vendor/customer fields needed for analytics are transferred; PAN/GSTIN masked in logs |
| NFR-20 | Data quality | DAMA targets | Completeness > 99.5%, accuracy > 99.9%, consistency 100%, timeliness > 98%, validity > 99%, uniqueness 100% |
| NFR-21 | Data quality | Reconciliation | Zero unexplained breaks by T+1 09:00 IST |
| NFR-22 | Observability | Structured logs | JSON with the 12 mandatory fields; retained 30 days hot (OpenSearch), 1 year in S3 |
| NFR-23 | Observability | Tracing | W3C traceparent end-to-end; 100% sampling for errors, 10% for success |
| NFR-24 | Observability | Dashboards and alerts | 12 Appendix F panels; P1 ack 5 min / resolve 1 h; P2 ack 15 min / resolve 4 h |
| NFR-25 | Maintainability | Release and rollback | Blue-green for Loader/Transformation; rollback <= 15 min; smoke tests <= 5 min |
| NFR-26 | Network | Bandwidth | <= 100 Mbps (22% of 450 Mbps) during business hours; <= 300 Mbps otherwise |

## 10. Constraints

| ID | Constraint | Source | Impact on design |
|---|---|---|---|
| CON-01 | SAP batch job RGGBS000 window 01:00-04:30 IST; no heavy extraction | B8.3 | Blackout in scheduler; catch-up from 04:45 |
| CON-02 | Max 50 concurrent RFC connections for integration | B8.3 | Session hard limit 40 (28 OData + 12 RFC, D1 section 13.4), per-domain quotas |
| CON-03 | ODP delta at most once per 30 min per provider | B8.3 | 30-min poll, staggered offsets; sets the floor for freshness |
| CON-04 | MPLS 450 Mbps shared; integration <= 25% in business hours | B8.3 | Rate limit 100 Mbps, gzip |
| CON-05 | SAP maintenance 2nd/4th Sat 22:00-06:00; FinSight maintenance 1st Sun 02:00-06:00 | B8.3 | Auto-pause; Kafka buffering |
| CON-06 | RBI data localisation: no processing outside India | B8.3 | ap-south-1 primary, ap-south-2 DR |
| CON-07 | Full lineage SAP document -> FinSight record | B8.3 | Lineage block, audit store |
| CON-08 | GST breakdown preserved | B8.3 | Separate tax fields, DQ rule |
| CON-09 | FinSight limits: 600 req/min per tenant (burst 50), 1,000 records or 5 MB per batch, token TTL 3,600 s, idempotency keys kept 72 h | FinSight API v2 | Rate limiter, batch assembler, local 7-day key store |
| CON-10 | No modification of SAP standard objects; changes via transports DEV -> QAS -> PRD and CAB | Client IT policy | Custom `Z_*` CDS and OData registration only |

## 11. Assumptions

| ID | Assumption | Validation owner | If wrong |
|---|---|---|---|
| ASM-01 | AWS Direct Connect (Mumbai) can be provisioned and terminated on the existing MPLS edge within 6 weeks | Rajesh Venkataraman | Interim site-to-site IPsec VPN at <= 100 Mbps (RSK-04) |
| ASM-02 | ABAP team can create and transport the custom CDS views and ODP OData services (SEGW) | Priya Deshmukh | Delay to Tier 1 (RSK-02) |
| ASM-03 | Average 2.5 extracted records (line items) per SAP transaction and ~2 KB per record as JSON | FDE, validated with QAS sample | Recalculate capacity in D1 section 11 |
| ASM-04 | FinSight 4.2 API behaves as documented in D2 (batch endpoints, webhooks, error codes Appendix B) | Marcus Wei | Contract tests catch deviations |
| ASM-05 | Meridian provides 2 RHEL 9 VMs (4 vCPU, 16 GB, 200 GB) in the Pune DC integration VLAN | Rajesh Venkataraman | Agent runs on 1 VM, no failover (RSK-10) |
| ASM-06 | Business hours for bandwidth and availability are 09:00-19:00 IST Mon-Sat | Rajesh Venkataraman | Adjust shaper calendar |
| ASM-07 | Night-shift postings (3 shifts in plants) are ~15% of daily volume and arrive during the batch window | Fatima Al-Hassan | Larger 04:45 catch-up; still within capacity |
| ASM-08 | FinSight exposes a totals query per tenant/period for reconciliation | Marcus Wei | Recon sums FinSight batch acknowledgements instead (weaker control) |

## 12. Success criteria and KPIs

| KPI | Target | Measured by | Reported to |
|---|---|---|---|
| Tier 1 freshness P95 | <= 45 min | `posting_to_visible_seconds` histogram | CFO monthly |
| Tier 2 freshness P95 | <= 60 min | same | Ops Director monthly |
| Tier 3 on time | by 07:00 IST on >= 98% of days | MWAA SLA sensor | Ops Director |
| Business-hours availability | >= 99.5% / month | synthetic probe + freshness SLO | VP IT monthly |
| Unexplained recon breaks | 0 by T+1 09:00 IST | recon_db | Head of Internal Audit daily |
| SAP constraint breaches (RFC > 40, ODP < 30 min, blackout extraction) | 0 / month | agent metrics + ST03N/ODQMON | SAP Basis weekly |
| DLQ records older than 24 h | 0 | DLQ index | FDE on-call daily |
| FinSight rate-limit usage | <= 480 req/min per tenant normal load + <= 60 req/min retry budget (<= 540 of 600, 60 headroom) | X-RateLimit-Remaining | Platform Engineer |
| Business-hours bandwidth | <= 100 Mbps P99 | agent shaper metric + MPLS NetFlow | VP IT |
| Wave go-live on plan | Wave 1 MC01 GL/AP/AR; Wave 2 Tier 1 MC02/MC03; Wave 3 Tier 2/3 | project plan | Steering committee |

## 13. References

- Project brief 493560B, Parts A, B (B6, B8), C and Appendix A (`_reference/project_brief_extracted.txt`).
- `_reference/DESIGN_BASELINE.md` (shared IDs and decisions).
- DAMA International, *DAMA-DMBOK*, 2nd ed. (data quality dimensions).
- SAP Help Portal: "CDS Views Enabled for Data Extraction", "Operational Data Provisioning (ODP)".
- Companies Act 2013, section 128 (books of account, 8-year retention); RBI data localisation circular (2018); Digital Personal Data Protection Act 2023.
