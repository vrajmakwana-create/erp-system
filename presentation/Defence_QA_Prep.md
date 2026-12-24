| Field | Value |
|---|---|
| Document ID | PRES-02 |
| Title | Oral Defence - Likely Questions and Answers |
| Version | v1.0 |
| Date | Project Day 15 |
| Author | `Vinet Kakadea` (Forward Deployed Engineer, Zetheta) |
| Status | Final draft |

Answers are short on purpose: state the answer, give the reason, name the document.

**1. Why not real-time (seconds) instead of 45 minutes?**
Basis allows ODP delta at most once every 30 minutes per provider to protect the database. With the 30-minute poll, up to 3 minutes of slot offset and about 10 minutes of processing, 45 minutes at P95 is the honest promise. Sub-minute freshness would need SLT triggers or event enablement on SAP tables, which Basis rejected. The CFO's decisions are hourly, not per second (D0 BO-01, D1 section 14).

**2. Why ODP-based OData and not direct table reads or RFC_READ_TABLE?**
ODP is SAP's supported extraction framework, with delta queues, repeatable requests and authorisation checks. Table reads bypass authorisations, need `S_TABU_DIS`, break on upgrades and give no delta. The role deliberately excludes them (D9b section 4.2).

**3. Why Kafka? Isn't it overkill for 175,000 records a day?**
Volume is not the reason. Kafka gives retention and replay (7 days), ordering per document key, and decoupling, so FinSight's maintenance never blocks SAP extraction and SAP's batch window never blocks FinSight. RabbitMQ has no replay. MSK is a managed service with 3 brokers, so the operational cost is small (D1b).

**4. What happens if FinSight is down for 6 hours?**
The tenant circuit breaker opens and Loader consumers pause without committing offsets. Data waits in Kafka, and extraction continues. When FinSight returns, half-open probes succeed and the backlog drains at 50% then 100% of quota, Tier 1 first. Nothing is lost. Freshness alerts fire, and the CFO office is told after 4 h (D4 section 13, RB-09).

**5. How do you guarantee no duplicates?**
Every record carries an `Idempotency-Key`, the SHA-256 of `S4H|domain|businessKey|changeSeq`. We store keys for 7 days and FinSight for 72 h. Replays reuse the original key. A 409 with an identical payload is skipped, and a different payload goes to the DLQ with an alert. Recon checks uniqueness. Tested in TST-FIN-009.

**6. How do you prove to the auditor that every rupee arrived?**
There are three reconciliation levels: counts, control totals (debits = credits per document, totals by company code x period x GL account against the independent SAP view `Z_C_GLTRIALBALANCE`), and record hashes. Every record has an 8-field lineage block, and evidence sits in S3 with Object Lock for 8 years. Internal Audit witnesses TST-REC-001..003 (D5, D7).

**7. What if 15% of vendors have invalid GSTINs?**
The DQ rules (regex, mod-36 check digit, state code) flag them `INVALID_QUARANTINED`. The vendor record goes to the AP owner's business exception queue with one consolidated list, and open items still load with a flag. Nothing blocks, and corrections in SAP release automatically next cycle (MAP-AP-004, TST-FUN-011).

**8. A support pack changes I_JournalEntry. What happens?**
Before each cycle the agent compares a `$metadata` fingerprint with the registered contract. An additive field means we continue and raise a P3 mapping ticket. A breaking change halts only the GL domain, raises a P1 alert and sends a CFO notice that GL is frozen as of a stated time. Data is buffered, the mapping fix ships blue-green, and replay plus recon follow. QAS gets support packs first, so we usually catch this weeks earlier (D4 section 10, TST-FIN-006).

**9. How do you make sure you never hurt SAP performance?**
A global semaphore caps sessions at 40 of the 50, with per-domain quotas. Each provider gets at most 4 parallel requests in 50,000-row packages under a 60 s timeout. Polling is staggered and there is no extraction 01:00-04:30 or during SAP maintenance. Basis has a dashboard and an emergency stop. TST-NFR-002 requires dialog response time to rise no more than 10% with all 12 extractions running at once (D9b section 3).

**10. How do special periods 13-16 map?**
They go to `fiscalPeriod` 12 (March) with `isSpecialPeriod=true` and `adjustmentPeriod` 13-16, so year-end audit adjustments stay visible but fall in the right month. Unit tests cover all 16 periods (MAP-GL-011, `test_transformations.py`).

**11. Do you convert currencies?**
No, for amounts SAP already converted. We carry HSL (INR), WSL (transaction currency) and KSL (group) as posted. TCURR type M at posting date is used only for derived values. A missing rate uses the nearest earlier rate, else the nearest later rate, with `fx.isStaleRate=true` (ERR-MAP-005). Rounding is half-even with ISO 4217 minor units, so JPY has 0 decimals.

**12. How do you roll back in under 15 minutes?**
The default is turning off the domain flag, which takes under 1 minute with no redeploy. Version rollback uses Argo CD history or switching back to the blue consumer group (about 5-10 minutes). DB migrations are expand-only, so no schema revert is needed. Wrong data already loaded is corrected by replay as an upsert, never deleted. Rehearsed in QAS as TST-NFR-008 (D8 section 11).

**13. Who decides to roll back?**
The D8 decision matrix names an authority and a maximum decision time per trigger. SAP impact can be stopped by Basis or the Deployment Lead immediately. Wrong figures go to the Integration Lead with the finance lead (15 min). Security issues go to the Integration Lead with Rajesh (10 min). Overrunning the window is Rajesh's call as change owner.

**14. How does the 5x festival spike affect you?**
At 5x, about 30,000 records arrive per 30-minute window. SAP still needs one package per provider slot. Network use is about 0.6 Mbps. KEDA adds consumer pods when lag exceeds 5,000 per pod, and partitions are sized for 10x. FinSight stays below 480 req/min per tenant. TST-NFR-006 runs 5x for 8 h with zero loss and SLA held (D1 section 12).

**15. Why on AWS custom services instead of SAP Integration Suite (CPI)?**
CPI adds licence cost and still needs custom reconciliation, lineage and replay. The weighted evaluation in D1b also considered India residency of the control plane and the client's skills. CPI remains a valid option if Meridian standardises on BTP later. The agent and mapping specification would carry over.

**16. How is the agent secured on-prem?**
It runs on two RHEL VMs (active/passive) in an integration VLAN. Firewall rules are explicit (FW-01..13) and AWS can never connect into the DC. It uses mTLS with 90-day certificates from Meridian's PKI. The SAP user is a System user with an X.509 certificate and SNC. The spool is LUKS-encrypted, and secrets come from a Vault agent synced from Secrets Manager.

**17. How did you resolve the German IT Director's authentication demand?**
His policy forbids shared secrets. FinSight supports only client secrets. Changing the API edge to mTLS would delay go-live by about 2 months. Decision DM-01: Wave 1 uses compensating controls (IP allowlist, 15-minute tokens, 30-day rotation) under a time-boxed risk acceptance. From Wave 2 we use `private_key_jwt` with KMS-held keys, which changes only the token endpoint. I wrote a technical memo and a CFO note (D9 section 6).

**18. What is your biggest remaining risk?**
SAP build lead time: the custom CDS views and ODP services need transports through three systems, and Direct Connect provisioning can slip (RSK-02, RSK-04). Mitigation: transports planned in week 1, an interim IPsec VPN path, and a phased wave plan so MC01 can go live first.

**19. What did you not design, and why?**
Write-back to SAP, the MES/CRM feeds and the Snowflake load are out of scope (D0 section 4.2). They are not needed for the CFO goal and would add risk. The S3 curated layer is structured so Snowpipe can pick it up later without pipeline changes. Platform gaps (totals API, longer idempotency) are raised formally as PC-01..PC-08 in D9c.

**20. How do you know the design works if nothing is built yet?**
The specifications can be checked: the OpenAPI files are linted with Spectral (`api/.spectral.yaml`), and 79 pytest cases run the core transformation rules (periods, keys, dates, GSTIN, balance, backoff, idempotency). A k6 script models the load. Every requirement and error code traces to one of 38 test scenarios with measurable pass criteria. Capacity figures are calculated in D1 section 11 and are confirmed by the PERF tests before go-live.
