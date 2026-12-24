| Field | Value |
|---|---|
| Document ID | D9 |
| Title | Stakeholder Communication Plan |
| Version | v1.0 |
| Date | Project Day 13 |
| Author | `Vinet Kakadea` (Forward Deployed Engineer, Zetheta) |
| Status | For review |
| Companion documents | D9a `stakeholder/D9a_Executive_Summary_CFO_v1.md`, D9b `stakeholder/D9b_Technical_Handoff_Client_IT_v1.md`, D9c `stakeholder/D9c_Technical_Design_Review_Platform_Engineering_v1.md` |

## 1. Purpose

The same architecture has to be explained differently to each stakeholder (Case Study 2 lesson). This plan defines what each persona needs, in which format, how often, through which channel and who owns it, from the 15-day design phase through build, go-live and hypercare. It also records how a conflicting requirement was handled (section 6). The stakeholder matrix (influence, concerns) is in D0 section 7.

## 2. Communication matrix per persona

| Persona | Information needs | Format | Frequency | Channel | Owner |
|---|---|---|---|---|---|
| **Ananya Krishnan**, CFO (sponsor) | Freshness promise per tier, value (hours saved, working capital), go-live dates, top risks in business terms, decisions needed | D9a executive summary (1-2 pages); one-page KPI report (freshness P95, availability, recon breaks, hours saved); go/no-go note | Fortnightly steering (30 min); monthly KPI report after go-live; ad hoc for Tier 1 stale > 4 h | Steering meeting, email PDF | FDE (content), Zetheta Integration Lead (presents) |
| **Rajesh Venkataraman**, VP IT Infrastructure | SAP and network stability, security compliance, SLAs, change control, support model | D1, D8, D9b; CAB pack (risk assessment, rollback, test evidence); weekly status with RAG | Weekly technical review (45 min); CAB per change; daily during hypercare | Teams meeting, email, CAB portal | FDE |
| **Priya Deshmukh**, SAP Basis | Session/work-process load, ODP frequency, transports, roles, support-pack impact; uses SAP terms (SM66, ODQMON, ST03N, STMS, PFCG) | D9b sections 1, 3, 4, 7; SAP-impact dashboard; transport list; STAUTHTRACE results | Twice weekly during build; daily during go-live weeks; before each support pack | Teams chat `#mer-int-sap`, email, Grafana | FDE |
| **Marcus Wei**, Zetheta Platform Engineer | API contract stability, throughput per endpoint, schema compatibility, limits, support requests | D2 OpenAPI files, D9c design review, contract test results from CI | Weekly API sync (30 min) during design and build; per contract change; daily during go-live weeks | Shared Teams/Slack channel `#finsight-meridian`, GitHub PR reviews | FDE |
| **Dr. Sanjay Kulkarni**, Head of Internal Audit | Completeness and accuracy proof, lineage, segregation of duties, retention, test evidence | D5 reconciliation spec walkthrough; witnessed TST-REC tests; daily recon report (Appendix D format); monthly control summary | Walkthrough on Day 9; test witness in test week T0+3; daily report from Wave 1; monthly review | Meeting, email with signed PDF from the audit bucket | FDE (evidence), Integration Lead (sign-off) |
| **Fatima Al-Hassan**, Manufacturing Operations Director | Cost allocation by plant, production and inventory variances, Tier 2/3 timing | Variance report samples per plant from QAS; dashboard walkthrough; Wave 3 readiness note | Monthly ops review; 2 sample reviews before Wave 3 | Meeting, Grafana/FinSight demo | FDE |
| Finance users (GL/AP/AR leads, controllers) | What changes for them, business exception queue duties, "data as of" convention, GST clean-up list | Short user guide (2 pages), exception queue training (KT-4) | Before each wave; daily exception digest 08:00 | Email, Teams finance channels | FDE with finance lead |
| Meridian IT operations / NOC | Alerts they will see, L1 runbook steps, contacts | D8 section 13 (RB-01..RB-17), KT-1 | Before Wave 1; at hypercare exit | KT session, ITSM knowledge base | FDE |
| Zetheta Integration Lead | Progress, risks, decisions needed, escalations | Daily stand-up notes, RAID log | Daily | Teams | FDE |

Rules for all messages: one clear subject line with the action needed, numbers instead of adjectives, no acronyms for the CFO and finance users, every risk with an owner and a date.

## 3. Communication calendar

### 3.1 Design phase (15 project days)

| Day | Deliverable focus | Communication | Audience |
|---|---|---|---|
| 1 | Discovery, requirements (D0) | Kick-off (60 min): goals, constraints B8.3, success KPIs; stakeholder interviews scheduled | All personas |
| 2 | Architecture C4 1-3 (D1) | Architecture walkthrough draft; Direct Connect order request | Rajesh, Marcus |
| 3 | Data flows, sequences | SAP landscape session: ODP, sessions, batch window | Priya |
| 4 | Source API spec (SAP) | Review of OData services and custom CDS list; transport plan | Priya |
| 5 | Destination API spec (FinSight) | API contract review | Marcus |
| 6 | Mappings domains 1-5 | Finance mapping questions (GL, AP, AR, GST); GSTIN data-quality finding shared | GL/AP/AR leads |
| 7 | Mappings 6-10 + patterns | Operations mapping review (material ledger, inventory, cost centres) | Fatima's team |
| 8 | Error handling (D4) | Security and auth design note to client security (this triggered the section 6 conflict) | Rajesh, client security, German IT Director |
| 9 | Reconciliation and DQ (D5) | Reconciliation walkthrough, control objectives | Dr. Kulkarni |
| 10 | Monitoring (D6) | Alert routing and Nagios/Grafana integration review | Rajesh's ops team |
| 11 | Test plan (D7) | Test approach and witness plan; Basis test slots booked | Rajesh, Priya, Dr. Kulkarni |
| 12 | Runbook (D8) | CAB pre-read: deployment and rollback | Rajesh (CAB) |
| 13 | Stakeholder documents (D9) | D9a to CFO (steering), D9b to IT, D9c to platform; auth decision memo circulated | Each audience |
| 14 | QA and cross-reference | Consolidated open-items list sent for answers | All owners |
| 15 | Submission, presentation | Final presentation and Q&A; sign-off requests | Steering committee |

### 3.2 Build, test, go-live and hypercare

| When | Communication | Audience | Owner |
|---|---|---|---|
| Weekly (Monday 10:00) | Status report: RAG, milestones, risks, decisions | Rajesh, Integration Lead; CFO summary fortnightly | FDE |
| Test weeks T0+1..T0+5 | Daily test status in `#mer-int-testing`; weekly defect summary | Test team, Rajesh, Marcus | FDE |
| T-14 before each wave | Go-live announcement: date, scope, what users will see, contacts | All users of the wave's company codes | FDE + finance lead |
| T-5 | CAB submission | CAB | FDE |
| T-3 | Stakeholder notification (D8 PRE-21) | CFO office, finance, Basis, audit, platform | FDE |
| T-1 17:00 | Go/no-go meeting and minutes | Go/no-go board | Integration Lead |
| Go-live day | Bridge updates every 60 min; completion or rollback notice | Bridge members, CFO office | Deployment Lead |
| Hypercare days 1-10 | Daily 09:15 stand-up; daily status email; daily recon report by 09:00 | Rajesh, Priya, Marcus, finance; Dr. Kulkarni (recon) | FDE |
| Hypercare end (2 weeks) | Hypercare exit report; CFO one-page KPI update; handover sign-off (D9b RACI) | CFO, Rajesh, Dr. Kulkarni | Integration Lead |
| Monthly after go-live | KPI report (freshness, availability, breaks, DLQ, hours saved) | CFO, Rajesh, Fatima, Dr. Kulkarni | Integration Lead |

## 4. Escalation

| Situation | First contact | Escalate to | Inform | Within |
|---|---|---|---|---|
| P1 incident (D6) | FDE on-call | Zetheta Integration Lead (10 min no ack / 30 min not mitigated) -> Marcus Wei or Rajesh / Priya | CFO office if Tier 1 stale > 4 h | 5 min ack |
| Unexplained reconciliation break at 09:00 | FDE on-call | Integration Lead | Dr. Kulkarni, CFO office | 09:15 same day |
| Schema change halts GL | FDE on-call | Integration Lead, Priya | CFO office notice "GL frozen as of ..." | 30 min |
| Decision blocked > 3 working days | FDE | Integration Lead -> steering committee (CFO chair) | Affected owners | Next steering |
| Conflicting requirements between stakeholders | FDE prepares options memo | Decision owners per section 6 | All affected | 5 working days |
| Scope change request | FDE logs change request | Steering committee | Rajesh, Marcus | Next steering |

## 5. Message templates

**Go-live notice (users):** "From Sunday {date}, figures for {company code} {domains} in FinSight update every 30 minutes and are at most 45 minutes behind SAP. Each dashboard shows 'data as of {time}'. Nothing changes in SAP. Questions: {contact}."

**Incident notice (CFO office):** "{Domain} figures in FinSight are delayed since {time} (now {n} hours). Cause: {plain-language cause}. SAP is not affected. Expected recovery: {time}. Next update: {time}."

**Service change / rollback notice:** "The planned change {CHG id} on {date} was {completed / rolled back} at {time}. Impact on users: {none / description}. Next steps: {steps}."

## 6. Conflicting requirement: authentication method (Case Study 2 scenario)

### 6.1 Situation
On Day 8 the authentication design (OAuth 2.0 client credentials, D2/D4) went to client security. The German IT Director, who represents the group IT security policy, rejected the shared client secret. His policy requires that no long-lived shared secret is used for machine-to-machine authentication between companies. Only certificate- or key-based client authentication is allowed. FinSight 4.2 API v2 supports OAuth 2.0 client credentials with `client_secret_basic` only. It has no mTLS at the API edge (D9c PL-06). Changing the API authentication is a platform decision (Marcus Wei). A delay would put Wave 1 at risk.

### 6.2 Options considered

| Option | Security policy met? | Platform effort | Schedule impact | Assessment |
|---|---|---|---|---|
| A. Keep `client_secret_basic` as designed | No | None | None | Rejected by policy owner |
| B. mTLS on every API call to FinSight | Yes | High: API gateway change for all tenants | Wave 1 slips 6-8 weeks | Not feasible in time |
| C. OAuth 2.0 `private_key_jwt` client authentication (RFC 7523): Loader signs a short-lived JWT assertion with a private key held in AWS KMS (non-exportable); FinSight auth server verifies with our registered JWKS | Yes (no shared secret; key never leaves KMS) | Low-medium: change on the token endpoint only; API calls still use bearer tokens | Ready for Wave 2 | **Target** |
| D. OAuth 2.0 mutual-TLS client authentication with certificate-bound tokens (RFC 8705) | Yes (strongest) | High: token endpoint and API edge | Later | Roadmap item |
| E. Keep client secret with compensating controls: 30-day rotation, Secrets Manager + KMS, FinSight-side IP allowlist of our 3 NAT egress IPs, access token TTL cut to 15 min, FQDN egress firewall, alert on any token request from unknown IP | Partly (shared secret remains, risk reduced) | Low (configuration) | None | **Interim for Wave 1 only** |

### 6.3 Decision memo (technical)

| Field | Content |
|---|---|
| Memo ID | DM-01 Authentication method for Loader -> FinSight |
| Date | Project Day 13 |
| Decision | Wave 1 uses option E under a time-boxed risk acceptance signed by the German IT Director and Rajesh Venkataraman. From Wave 2, all tenant clients switch to option C (`private_key_jwt`, ES256 keys in AWS KMS, one key per tenant, 180-day key rotation with two keys published in the JWKS during the overlap). Option D is logged as a platform roadmap item. |
| Rationale | Option C meets the policy (no shared secret) and changes only the token endpoint, so the API contract (D2) and the Loader's request path are unchanged. Option B or D would delay go-live by about 2 months. Option E lowers the residual risk enough for one company code for about 6 weeks. |
| Platform impact | FinSight auth server supports `token_endpoint_auth_method=private_key_jwt` and JWKS registration per client (D9c PC-08, ESR-10). No change to `/api/v2` resources. |
| Integration impact | Loader token client: new signer using KMS `Sign` (ECDSA_SHA_256); assertion lifetime 60 s, `jti` unique, `aud` = token endpoint. Secrets Manager entry for the client secret removed after cut-over. Tests: TST-SEC-001/002 rerun with the new method. |
| Compensating controls (option E, Wave 1) | Secret rotation every 30 days; IP allowlist at FinSight for NAT EIPs; token TTL 15 min; ALR-012/ALR-013 routed to group security as well; monthly access log review by client security |
| Risks | Platform delivery of C slips (owner: Marcus Wei, due Wave 2 - 3 weeks); if it does, the risk acceptance is extended once by 4 weeks with the same controls, otherwise Wave 2 waits |
| Approvals | German IT Director (policy owner), Rajesh Venkataraman (client IT), Marcus Wei (platform), Zetheta Integration Lead |

### 6.4 Executive summary note (for the CFO)

"Group IT security asked for a stronger way for our system to log in to FinSight, using a digital key instead of a password. We agreed a two-step solution. Wave 1 goes live on time with the current method and extra safeguards. The stronger method arrives with Wave 2. The go-live date, cost and data freshness do not change. Group IT security has signed off this plan."

### 6.5 How the negotiation was run
1. Listened first. In a 45-minute call the FDE recorded the policy clause and the threat behind it: leaked shared secrets and no proof of key possession.
2. Separated what was fixed (the policy, the FinSight API surface, the Wave 1 date) from what could change (the token endpoint method, interim controls).
3. Brought options with effort and dates from Marcus Wei, not opinions, to a joint 30-minute session.
4. Wrote down the decision the same day (DM-01), with both the technical memo and the plain-language note, and recorded it in the RAID log as decision D-07.
5. Followed the German IT Director's preferred documentation style: a formal memo with clause references and named approvers, sent in advance.

## 7. Feedback and measurement
- After each steering meeting: 2-question pulse (clarity 1-5, decisions clear yes/no) for the CFO and Rajesh.
- Communication KPIs: status reports sent on time (100%), decisions closed within 5 working days (>= 90%), zero go-live surprises (no stakeholder learns of a change from users).
- The plan is reviewed at each wave exit and updated as v1.x.
