# D1a - Risk Register

| Field | Value |
|---|---|
| Document ID | D1a |
| Title | Risk Register: SAP S/4HANA to Zetheta FinSight Integration |
| Project | 493560B |
| Version | v1.0 |
| Date | Project Day 3 |
| Author | `Vinet Kakadea`, Forward Deployed Engineer (FDE), Zetheta |
| Status | Open, reviewed weekly in the technical review; top 5 reported to the steering committee |
| Related | D0 `D0_Requirements_v1.md`, D1 `D1_Integration_Architecture_v1.md` section 17 |

## 1. Scoring method

- Probability (P): 1 rare (< 10%), 2 unlikely (10-30%), 3 possible (30-50%), 4 likely (50-80%), 5 almost certain (> 80%), over the project and first 6 months of operation.
- Impact (I): 1 negligible, 2 minor (hours of delay, no data issue), 3 moderate (SLA miss for a day, rework < 1 week), 4 major (go-live slip > 2 weeks, audit finding, SAP user impact), 5 severe (data loss or misstatement, regulatory breach, SAP outage).
- Score = P x I. Rating: 15-25 High, 8-14 Medium, 1-7 Low. High and Medium risks need a named owner and an early-warning trigger.
- Owners are the six personas or the FDE (author role). Status: Open, Mitigating, Closed.

## 2. Register

| ID | Category | Description | P | I | Score | Mitigation | Owner | Trigger / early warning | Status |
|---|---|---|---|---|---|---|---|---|---|
| RSK-01 | SAP performance | Extraction load (OData work processes, HANA CPU, ODQ growth) slows dialog users or month-end close | 2 | 5 | 10 | Session budget 40 of 50 with global semaphore; 30-min staggered polling; blackout 01:00-04:30; package 50,000 rows / 60 s; load test in QAS with ST03N baseline; Basis sign-off before each wave | Priya Deshmukh | SM66 shows > 10 integration work processes; HANA CPU > 70% during extraction; dialog response time +20% vs baseline | Open |
| RSK-02 | Delivery / SAP build | Custom CDS views (`Z_C_BANKSTATEMENTITEM`, `Z_C_COBUDGETACTUAL`, wrappers) and ODP OData services are late or standard views are not delta-capable | 3 | 4 | 12 | Transport plan agreed on Day 4; ABAP effort estimated per view; use standard extraction-enabled views where available; Tier 1 views first (Wave 1 needs only GL/AP/AR) | Priya Deshmukh | Transport not in QAS by Day 8 equivalent milestone; ODQMON shows no delta subscription possible | Open |
| RSK-03 | Change / schema | SAP support pack changes CDS structure (e.g. I_JournalEntry), breaking mappings | 3 | 4 | 12 | Fingerprint check every cycle; contract tests in QAS after each SP import; Avro BACKWARD compatibility; graceful degradation per domain (D1 section 15) | Marcus Wei (mapping release), Priya Deshmukh (SP calendar) | SP scheduled in SPAM calendar; fingerprint mismatch in QAS | Open |
| RSK-04 | Network / delivery | AWS Direct Connect provisioning or MPLS integration takes longer than 6 weeks | 3 | 3 | 9 | Order DX on Day 2; IPsec VPN interim path at <= 50 Mbps (enough: peak need ~1 Mbps); historical load scheduled after DX is live | Rajesh Venkataraman | Carrier LOA not received within 2 weeks of order | Open |
| RSK-05 | Network | Integration traffic exceeds 25% of the 450 Mbps link in business hours, affecting plants | 2 | 3 | 6 | Shaper 100 Mbps; gzip; MPLS QoS class; historical load off-hours only | Rajesh Venkataraman | NetFlow shows integration class > 80 Mbps for 5 min | Open |
| RSK-06 | Third party | FinSight API outage, rate limiting or undocumented contract change | 3 | 3 | 9 | Kafka 7-day buffer; circuit breaker per tenant; rate quota 480 req/min + 60 req/min retry budget (540 of 600); consumer-driven contract tests against `-SBX` tenants in CI; versioned `/api/v2` | Marcus Wei | 429 rate > 1% of calls; 5xx > 2% over 15 min; contract test failure | Open |
| RSK-07 | Data quality | Master data defects (e.g. 15% of vendors with invalid GSTIN, missing cost centres) cause rejections and noisy DLQs | 4 | 3 | 12 | DQ rules at transform; quarantine to business exception queue; clean records continue; weekly DQ scorecard to AP/AR owners; pre-go-live data profiling in QAS | Ananya Krishnan (finance data owners) | Business exception queue > 500 open items; DQ validity < 99% | Open |
| RSK-08 | Compliance / audit | Reconciliation shows breaks that cannot be explained, so internal audit does not sign off go-live | 2 | 5 | 10 | 3-level recon; independent SAP totals (`Z_C_GLTRIALBALANCE`); lineage per record; dry-run reconciliation for 2 closed periods in QAS before Wave 1 | Dr. Sanjay Kulkarni | Any unexplained break in QAS dry run; recon report late after 09:00 | Open |
| RSK-09 | Compliance / residency | Financial data processed outside India through a misconfigured service or SaaS tool (e.g. telemetry, paging payloads) | 2 | 5 | 10 | SCP denying non-India regions; telemetry in AMP/OpenSearch ap-south-1; alert payloads contain IDs only, no amounts or names; AWS Config rules; vendor review for PagerDuty | Rajesh Venkataraman | AWS Config non-compliant resource; new tool proposed without residency check | Open |
| RSK-10 | Availability | Agent VM failure or DC hypervisor issue stops extraction | 2 | 4 | 8 | Active/passive VMs on separate hosts; 60 s leader lease; 24 h encrypted spool; ODP repeats unconfirmed deltas | Rajesh Venkataraman | Agent heartbeat missing > 2 min; spool usage > 20% | Open |
| RSK-11 | Security | Leakage of FinSight client secret, SAP technical-user certificate or agent certificate | 2 | 5 | 10 | Secrets Manager + KMS; 90-day rotation; one OAuth client per tenant with minimal scopes; system-type SAP user, display-only; mTLS with pinned CN; secret scanning in CI | Rajesh Venkataraman | INVALID_TOKEN from FinSight; secret accessed by unexpected principal (CloudTrail); SAP logon from unexpected host (SM20) | Open |
| RSK-12 | Capacity | 5x festival spike or month-end burst breaches freshness SLA | 3 | 3 | 9 | Partitions and nodes sized for 10x; KEDA lag scaling; 5x load test (TST-NFR) for 8 h; early-warning alert at 40 min | Marcus Wei | Consumer lag > 50,000 for 10 min; freshness P95 > 40 min | Open |
| RSK-13 | Data integrity | Duplicates in FinSight after a replay older than FinSight's 72 h idempotency window | 2 | 4 | 8 | Local key store 7 days with payload hash; replays older than 72 h run in "check-then-write" mode using FinSight lookups; recon uniqueness check | FDE (author) | Replay request for data older than 72 h; 409 DUPLICATE_ENTRY with different payload | Open |
| RSK-14 | Data loss | ODQ reorganisation removes unconfirmed delta data after a long outage (> retention), so a delta cannot be repeated | 2 | 5 | 10 | Agree ODQ retention >= 72 h with Basis (ODQMON reorganisation settings); alert if a provider has not been read for 4 h; re-initialise with full load and recon if lost | Priya Deshmukh | Provider not read for 4 h; ODQ retention changed | Open |
| RSK-15 | Stakeholder | CFO expects "real-time" (seconds) and sees 45 min as failure; or plant teams expect MES-level detail | 3 | 3 | 9 | Tier SLA agreed in writing (D9 executive brief); "data as of" timestamp on dashboards; monthly KPI report | Ananya Krishnan | Steering feedback on freshness; requests for intra-30-min data | Open |
| RSK-16 | Commercial | AWS run cost exceeds budget (estimate ~INR 4.2 lakh/month PRD on-demand, ~INR 3.6 lakh with 1-year Savings Plans/RIs, D1b) | 2 | 3 | 6 | Right-size after 30 days of metrics; Savings Plans for EKS nodes and RDS; non-prod scheduled off nights/weekends | Rajesh Venkataraman | Monthly bill > 110% of estimate | Open |
| RSK-17 | Functional / finance | Special periods 013-016, year-end close and reversal postings mapped wrongly, misstating FY figures in FinSight | 3 | 4 | 12 | V3 period table with `isSpecialPeriod`; test cases for each special period and reversals (D7); year-end dry run on QAS copy; finance controller sign-off of mapping (D3) | Ananya Krishnan (finance controller delegate) | Recon break concentrated in period 012-016; FinSight FY totals differ from SAP trial balance | Open |

## 3. Heat map

| Impact \ Probability | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|
| 5 | | RSK-01, 08, 09, 11, 14 | | | |
| 4 | | RSK-10, 13 | RSK-02, 03, 17 | | |
| 3 | | RSK-05, 16 | RSK-04, 06, 12, 15 | RSK-07 | |
| 2 | | | | | |
| 1 | | | | | |

No risk is rated High (>= 15) at v1.0. The four score-12 risks (RSK-02, 03, 07, 17) are reviewed weekly; residual score after mitigation is tracked from v1.1 onwards.

## 4. Review cadence

- Weekly technical review (Rajesh, Priya, Marcus, FDE): update P/I, triggers, status.
- Steering committee (fortnightly, CFO): top 5 by score in plain language (D9).
- New risks from incidents and test failures are added within 1 working day with the next free ID.
