| Field | Value |
|---|---|
| Document ID | PRES-01 |
| Title | Oral Defence Presentation Outline - SAP S/4HANA to Zetheta FinSight Integration |
| Version | v1.0 |
| Date | Project Day 15 |
| Author | `Vinet Kakadea` (Forward Deployed Engineer, Zetheta) |
| Status | Final draft |

14 slides, about 20 minutes plus Q&A. Each slide lists title, on-slide bullets (keep to these words) and speaker notes. Visuals come from `diagrams/png/`. Q&A preparation: `presentation/Defence_QA_Prep.md`.

---

## Slide 1 - Integration Bridge: SAP S/4HANA to Zetheta FinSight
- Meridian Manufacturing Ltd.: INR 2,400 crore, 7 plants, 3 company codes
- Project 493560B, Forward Deployed Engineer, Zetheta
- From 24-hour-old figures to 45 minutes

**Speaker notes:** Introduce yourself and the role: an FDE embedded with the client, owning the design end to end. One sentence on the outcome: the CFO sees cash, payables, receivables and GL within 45 minutes of posting, SAP is protected, and every rupee can be proven. Say that the deliverables D0-D9 are in the repository and that you will reference them by ID.

## Slide 2 - The problem and what success means
- Overnight batch: CFO dashboards ~24 h behind
- 2.1M SAP transactions/month (~70,000/day), 12 data domains
- Success: Tier 1 P95 <= 45 min, zero unexplained recon breaks by 09:00, 99.5% availability, no SAP slowdown

**Speaker notes:** Frame the business objectives from D0 (BO-01 to BO-07) and who owns each: CFO for freshness, Internal Audit for proof, Basis for SAP safety, VP IT for operations. These KPIs drive every later decision and every test in D7.

## Slide 3 - Constraints that shaped the design
- Batch window 01:00-04:30; SAP maintenance 2nd/4th Saturday; FinSight 1st Sunday
- 50 RFC connections (we use 40); ODP once per 30 min per provider
- <= 25% of 450 Mbps in business hours; RBI data stays in India
- Full audit lineage; GST components never netted

**Speaker notes:** Walk through B8.3 and state the design response for each in one line: scheduler blackout and calendar, global session semaphore at 40, staggered 30-minute polling, shaper at 100 Mbps, ap-south-1/ap-south-2 only with an SCP, lineage block on every record, separate GST fields. Stress that the 30-minute ODP limit sets the floor for freshness, which is why 45 minutes is the honest promise.

## Slide 4 - Architecture overview
- Hybrid: ODP delta every 30 min (Tier 1/2) + daily bulk (Tier 3)
- SAP Extraction Agent (Pune) -> Direct Connect -> Ingestion Gateway -> MSK Kafka -> Transformation -> Loader -> FinSight
- Reconciliation Service, control store, S3 audit (Object Lock 8 years), monitoring stack
- Visual: `diagrams/png/DGM_C4_Container.png`

**Speaker notes:** Follow one GL document through the container diagram (D1 section 4). Point out the EIP patterns: polling consumer, message channel, content-based router, idempotent receiver, dead letter channel, claim check, wire tap. Kafka is the shock absorber: it decouples SAP's schedule from FinSight's availability and gives 7 days of replay.

## Slide 5 - Key design decisions
- ODP-based OData on CDS views, not table reads or SLT
- Kafka (MSK) over RabbitMQ: retention and replay
- Custom services on AWS over SAP CPI / iPaaS: cost, India residency, own reconciliation
- Idempotency key = SHA-256 of `S4H|domain|businessKey|changeSeq`

**Speaker notes:** Present each decision with the rejected alternative and the reason (D1b weighted scoring). SLT puts triggers on SAP tables, which Basis rejected. Direct table reads break on upgrades and are unsupported. A pure nightly batch fails the CFO goal. iPaaS control planes may sit outside India. The idempotency key makes every retry and replay safe. This one choice removes a whole class of duplicate-posting incidents.

## Slide 6 - Freshness tiers and capacity
- Tier 1 GL/AP/AR/Bank <= 45 min; Tier 2 <= 60 min; Tier 3 by 07:00
- Sized for 10x (700,000 transactions/day); 5x festival spike tested for 8 h
- Peak network use ~1 Mbps against a 100 Mbps cap; FinSight <= 480 req/min normal load + 60 req/min retry budget (540 of 600) per tenant

**Speaker notes:** Explain why tiers: real-time for everything would cost more and stress SAP without business value (Case Study 4). Show the arithmetic from D1 section 11: 175,000 records/day, a 30-minute window at 10x is 70,000 records, processed in under 10 minutes. The limit is SAP extraction, not the cloud side. KEDA scales consumers on lag.

## Slide 7 - Transformation and data quality
- 125 field mappings across 12 domains (D3), versioned `transformVersion`
- Fiscal variant V3: periods 13-16 -> period 12 with `isSpecialPeriod`
- Amounts carried as SAP posted them (LC/TC/GC); GST split preserved
- 43 DQ rules; 15% invalid vendor GSTINs quarantined, pipeline keeps running

**Speaker notes:** Pick two concrete rules. First, the document key `MC01-2025-100000123` from MAP-GL-001. Second, the GSTIN rule: regex plus mod-36 check digit plus state code. Mention that the reference implementation is runnable: `tests/automation`, 79 pytest cases pass. Case Study 3: bad vendor records go to the AP owner's business exception queue and clean records continue.

## Slide 8 - Error handling strategy
- 4 categories, 10 error classes, 74 error codes (all 20 Appendix J codes)
- Backoff `min(300, random(2, 2*2^n))`; Retry-After on 429; linear 60 s on 503
- Circuit breaker per SAP / FinSight tenant; bulkheads per domain
- DLQ (30 days) + Ops Console replay with the original idempotency key
- Visual: `diagrams/png/DGM_SEQ_02_ErrorRetryDLQ.png`

**Speaker notes:** Explain the classification first (D4): transient errors retry, permanent errors stop, and data-quality errors go to business owners, not engineers. Show how the breaker opens (50% of 20 calls, or 5 in a row) and that tenant breakers isolate MC02 from an MC01 problem. Mention the retry budget (10%), which prevents retry storms.

## Slide 9 - Reconciliation and audit
- Three levels: counts, control totals (debit = credit, per period/GL), record hashes
- Batch recon within 5 min of load; daily report by 09:00 (Appendix D format)
- Lineage SAP document -> Kafka offset -> FinSight record ID
- S3 Object Lock 8 years (Companies Act sec 128)
- Visual: `diagrams/png/DGM_DFD_04_ReconciliationAudit.png`

**Speaker notes:** This slide is for Dr. Kulkarni. Explain the INR 1.50 test (TST-REC-001): the system detects it, alerts, and lists the exact line. Independent SAP totals come from `Z_C_GLTRIALBALANCE`. Name the honest gap: FinSight has no totals API yet, so we proposed PC-01 to the platform team (D9c).

## Slide 10 - Monitoring and alerting
- 12 Appendix F panels (MON-001..012) in Meridian's Grafana via Azure AD SSO
- 34 alert rules (ALR-001..034), P1-P4 with PagerDuty, Teams, Nagios
- 12-field JSON logs, W3C tracing end to end, 6 SLOs with error budgets
- Each alert links to a runbook RB-01..RB-17

**Speaker notes:** Show the overview dashboard JSON or a mock-up. Explain alert design: alert on symptoms users feel (freshness, breaks), with causes as supporting alerts. Maintenance windows are muted so on-call is not woken by planned events. Integration into the client's Nagios keeps their NOC in the loop.

## Slide 11 - Testing
- 38 scenarios: 25 mandatory (Appendix G) + 13 from case studies and constraints
- Every FR/NFR and every Appendix J and B code traced to a test (D7 section 9)
- Tools: pytest, Newman, k6, Toxiproxy, Chaos Mesh, OWASP ZAP
- Environments: DEV, QAS, PRD-like PERF; Internal Audit witnesses recon tests

**Speaker notes:** Highlight three tests. TST-FIN-001 cuts the SAP connection mid-batch and checks that the delta token is not advanced. TST-NFR-006 runs the 5x festival spike for 8 hours. TST-FIN-006 imports a test transport that changes I_JournalEntry. Exit criteria: no S1/S2 defects, and Internal Audit sign-off before go-live.

## Slide 12 - Deployment and rollback
- Waves: MC01 GL/AP/AR -> Tier 1 MC02/MC03 -> Tier 2/3
- Blue-green consumer groups, 5% canary per domain via feature flags
- 24-item pre-deployment checklist, 18 post-deployment checks
- Rollback < 15 min; decision matrix with named authority

**Speaker notes:** Walk through D8 quickly. The default rollback is to turn a domain flag off, which takes under a minute and needs no redeploy. Expand-only DB migrations mean no schema rollback. Data already in FinSight is corrected by replay, never deleted. Go-live dates avoid Diwali, month-end and maintenance weekends. Hypercare lasts 2 weeks with clear exit criteria.

## Slide 13 - Stakeholder communication
- One design, four documents: CFO summary, IT handoff, platform review, communication plan
- Persona matrix: needs, format, frequency, channel, owner
- Conflict handled: German IT Director's auth policy -> decision memo DM-01

**Speaker notes:** Show D9a's first table to prove the no-jargon style: 24 hours to 45 minutes, about 110 hours a month saved (stated assumption), about INR 1.2 crore of working-capital benefit. Then the Case Study 2 scenario. Wave 1 runs on the current method plus compensating controls, Wave 2 moves to `private_key_jwt` with keys in KMS. The policy is met, the API is unchanged and the date holds. Both a technical memo and an executive note were written.

## Slide 14 - Risks, next steps and asks
- Top risks: SAP impact, unexplained breaks, SAP build / Direct Connect delays (D1a)
- Next: build 8 weeks, test 9 weeks, Wave 1 on 16 Nov 2025 (indicative)
- Asks: CFO approval of tier SLAs and budget; platform PC-01, PC-03, PC-08; Basis transport slots

**Speaker notes:** End with the risk register's top three in business words and their owners. Repeat the three asks. Invite questions and point to the Q&A document if evaluators want depth on any area.
