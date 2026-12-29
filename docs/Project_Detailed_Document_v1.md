# SAP S/4HANA to Zetheta FinSight Integration: Data Flow and Failure Handling

## 1. What the integration does

Meridian's SAP S/4HANA (Pune DC) runs in nightly batch mode, so the CFO sees figures 24 hours late. This integration moves SAP financial data into Zetheta FinSight (AWS Mumbai) within 45 minutes (P95) for GL, AP, AR and bank statements.

| Tier | Domains | How | Freshness (P95) |
|---|---|---|---|
| 1 | GL, AP, AR, Bank | ODP delta every 30 min | <= 45 min |
| 2 | Material Ledger, PO, SO, Inventory | ODP delta every 30 min | <= 60 min |
| 3 | Cost Centre, Profit Centre, Fixed Assets, Budget | Daily batch at 05:00 IST | By 07:00 IST |

---

## 2. End-to-end flow

```mermaid
flowchart TB
  subgraph PUNE["Pune DC (on-premise)"]
    SAP["SAP S/4HANA<br/>ODQ delta queue"]
    AG["SAP Extraction Agent"]
  end
  subgraph AWS["AWS ap-south-1 (Mumbai)"]
    IG["Ingestion Gateway"]
    RAW["Kafka<br/>sap.raw.domain.v1"]
    TE["Transformation Engine"]
    READY["Kafka<br/>finsight.ready.domain.v1"]
    LD["FinSight Loader"]
    REC["Reconciliation Service"]
    BEQ["Business exception queue"]
    DLQ["dlq.domain.v1"]
  end
  FS["Zetheta FinSight<br/>TNT-MER-MC01/02/03"]

  SAP -->|"1. OData ODP delta"| AG
  AG -->|"2. gzip, mTLS over MPLS + Direct Connect"| IG
  IG -->|"3. one message per document"| RAW
  RAW -->|"4"| TE
  TE -->|"5. validated + mapped"| READY
  TE -.->|"bad data"| BEQ
  READY -->|"6"| LD
  LD -->|"7. POST :batch, OAuth 2.0,<br/>Idempotency-Key"| FS
  LD -.->|"retries exhausted"| DLQ
  FS -->|"8. webhook / status"| LD
  LD --> REC
  SAP -.->|"control totals"| REC
```

| Step | Component | What happens |
|---|---|---|
| 1 | Extraction Agent | Calls the SAP ODP OData service with the last delta token and receives only the changed records |
| 2 | Extraction Agent | Compresses the data, adds Batch ID, Correlation ID and control totals, sends it to AWS over mTLS |
| 3 | Ingestion Gateway | Saves the raw package to S3 and writes one Kafka message per SAP document (key `companyCode\|documentKey`) |
| 4-5 | Transformation Engine | Runs data quality rules, maps SAP fields to FinSight fields, picks the tenant from the company code |
| 6-7 | Loader | Groups up to 1,000 records per call and posts them to FinSight with an idempotency key per record |
| 8 | Loader | Gets confirmation from FinSight and records the FinSight record ID |
| - | Reconciliation | Compares SAP totals with FinSight totals for every batch |

Freshness budget for Tier 1: wait for next poll up to 30 min + SAP extraction 3 min + transfer < 1 min + transform 2 min + load 6 min = **42 min** (target 45).

---

## 3. ODP data extraction

### 3.1 What ODP is

ODP (Operational Data Provisioning) is SAP's supported way to read changed data. SAP records every change to a CDS view in its delta queue (ODQ). The integration reads that queue through an OData service. Each read returns the changes plus a new **delta token**. The next read passes that token and gets only the changes after it.

The integration never reads SAP tables directly. It uses CDS views such as `I_JournalEntryItem` (GL, table ACDOCA), and custom `Z_*` views where SAP has no standard extraction-enabled view.

### 3.2 Delta cycle and token handling

```mermaid
sequenceDiagram
  autonumber
  participant SCH as Agent scheduler
  participant AG as Extraction Agent
  participant SAP as SAP ODP OData
  participant IG as Ingestion Gateway
  participant K as Kafka
  participant CTL as integration_control

  SCH->>AG: GL slot (:00), not in blackout
  AG->>CTL: read last token T41
  AG->>SAP: GET ...?!deltatoken=T41
  SAP-->>AG: changed rows in 50,000-row packages + new token T42
  AG->>AG: check $metadata fingerprint, compute control totals
  AG->>IG: push packages (mTLS)
  IG->>K: write messages, acks=all
  K-->>IG: stored on 2 of 3 replicas
  IG-->>AG: 201 accepted
  AG->>CTL: save token T42
  Note over AG,CTL: If anything fails before step 10, the token stays T41.<br/>The next run asks SAP for the same delta again.<br/>ODQ keeps unconfirmed data, so nothing is lost.
```

**Rule:** the delta token moves forward only after Kafka has safely stored every message of the delta (FR-05). A repeated delta can create duplicates, and the idempotency key removes them at FinSight.

### 3.3 Extraction rules (SAP protection)

| Client constraint | How the agent respects it |
|---|---|
| ODP delta at most once per 30 min per provider | 30-min interval; staggered start times GL :00, AP :03, AR :06, Bank :09, ML :12, PO :15, SO :18, Inventory :21 |
| Max 50 RFC connections | Integration uses at most 40; max 4 parallel requests per provider |
| Batch window 01:00-04:30 IST | No extraction; catch-up starts 04:45 |
| SAP maintenance 2nd/4th Sat 22:00-06:00 | Extraction pauses automatically |
| <= 25% of the 450 Mbps link in business hours | Agent limits itself to 100 Mbps 09:00-19:00 IST Mon-Sat, 300 Mbps otherwise |

### 3.4 What one ODP record contains

- **Change mode**: insert, update or delete. Each is sent as its own record. SAP reversals (field STBLG) are sent as new reversal records. Posted history in FinSight is never deleted.
- **Amounts**: carried exactly as SAP calculated them: `amountLC` (HSL, INR), `amountTC` (WSL), `amountGC` (KSL). The integration never re-converts them.
- **GST**: CGST, SGST, IGST, UTGST and Cess stay separate.
- **Fiscal period**: SAP uses April-March (variant V3). Period 001 = April, 012 = March. Periods 013-016 are year-end adjustments, flagged `isSpecialPeriod=true`.

### 3.5 Daily batch (Tier 3)

```mermaid
flowchart TB
  A["Airflow DAG<br/>05:00 IST"] --> B["Agent picks up jobs"]
  B --> C["Read master data<br/>full or delta"]
  C --> D["Chunks of 10,000 rows<br/>stored in S3"]
  D --> E["Transform<br/>flatten hierarchies"]
  E --> F["Load in order:<br/>profit centres, cost centres,<br/>fixed assets, budget"]
  F --> G{"Done by 06:45?"}
  G -->|"yes"| H["Daily reconciliation"]
  G -->|"no"| I["Alert ops,<br/>show 'data as of' banner"]
```

Master data loads first, so transactions that refer to a new cost centre find it in FinSight.

---

## 4. Transformation and routing

```mermaid
flowchart TB
  IN["Message from sap.raw.domain.v1"] --> DQ{"Data quality rules<br/>DQ-001..043"}
  DQ -->|"pass"| MAP["Map SAP fields to FinSight fields<br/>MAP-GL-001 ..."]
  DQ -->|"bad data, e.g. invalid GSTIN"| BEQ["Business exception queue<br/>finance team fixes in SAP"]
  MAP --> T{"Company code"}
  T -->|"MC01"| T1["TNT-MER-MC01"]
  T -->|"MC02"| T2["TNT-MER-MC02"]
  T -->|"MC03"| T3["TNT-MER-MC03"]
  T -->|"unknown"| DLQ["DLQ (CLS-PRM-03)"]
  T1 & T2 & T3 --> OUT["finsight.ready.domain.v1<br/>+ lineage block"]
```

Bad records are set aside and the rest of the batch continues. One bad invoice does not stop the GL load.

Each record carries a **lineage block** (SAP document number, company code, fiscal year, line item, batch ID, Kafka offset, transform version, FinSight record ID). It lets an auditor trace any FinSight figure back to the SAP document.

---

## 5. Failure handling

### 5.1 How a failure is classified

Every error is put into one of 4 categories (10 classes), and the category decides what happens next.

```mermaid
flowchart TB
  E["Failure at any stage"] --> C{"Classify"}
  C -->|"TRANSIENT<br/>timeout, 429, 503, lock"| R{"Retries left?"}
  C -->|"PERMANENT<br/>401/403, schema change, tenant locked"| P["Stop that domain or tenant<br/>alert P1/P2"]
  C -->|"DATA QUALITY<br/>bad format, missing master data"| BQ["Business exception queue"]
  C -->|"SYSTEM<br/>pod crash, DB, Kafka broker"| S["Restart / failover<br/>Kafka offset not committed"]
  R -->|"yes"| W["Wait with backoff"]
  W --> CB{"Circuit breaker"}
  CB -->|"closed"| RT["Retry"]
  CB -->|"open"| H["Hold; Kafka keeps the data"]
  H --> CB
  RT -->|"ok"| OK["Done"]
  RT -->|"fails"| C
  R -->|"no"| D["DLQ<br/>dlq.domain.v1"]
  P --> D
  D --> UI["Ops UI: inspect, fix, replay"]
  BQ --> UI
  UI -->|"same Idempotency-Key,<br/>no duplicates"| RT
  S --> RT
```

| Class | Meaning | Action |
|---|---|---|
| CLS-TRN-01 | Network / timeout | Retry with backoff |
| CLS-TRN-02 | Rate limited (429) | Wait for `Retry-After`, then retry |
| CLS-TRN-03 | Service unavailable / maintenance (503, 504) | Retry slowly, then open the circuit |
| CLS-TRN-04 | Lock / concurrent change (409) | Retry with backoff |
| CLS-PRM-01 | Authentication (401, 403) | Refresh token once; if still failing, stop and alert |
| CLS-PRM-02 | Schema / contract change | Stop the affected domain only, alert |
| CLS-PRM-03 | Tenant locked or unmapped | Hold the tenant, alert |
| CLS-DQ-01 | Validation failure | Business exception queue |
| CLS-DQ-02 | Missing reference (GL account, cost centre) | Hold up to 2 cycles, then business exception queue |
| CLS-SYS-01 | Infrastructure (pod, DB, broker, HTTP 500) | Restart; reprocess from the last committed offset |

### 5.2 Retry rules

| Case | Rule |
|---|---|
| Default transient | `wait = min(300 s, random(2 s, 2 s x 2^attempt))`, max 5 attempts |
| FinSight 429 | Honour `Retry-After` |
| FinSight 500 | Max 3 attempts, then DLQ |
| FinSight 503 | Every 60 s, 5 times, then open the circuit |
| FinSight 504 | Retry once after 30 s, then DLQ |

The random part (jitter) stops all workers from retrying at the same moment.

### 5.3 Circuit breaker

One breaker per downstream system: SAP OData, SAP RFC, and FinSight per tenant.

```mermaid
stateDiagram-v2
  [*] --> Closed
  Closed --> Open: 50% of last 20 calls fail, or 5 fail in a row
  Open --> HalfOpen: after 60 s, doubling up to 15 min
  HalfOpen --> Closed: 3 test calls succeed
  HalfOpen --> Open: a test call fails
```

While the circuit is open, no calls go to the failing system and messages wait in Kafka (7-day retention). When the system recovers, the backlog drains on its own.

### 5.4 Dead letter queue and replay

- Records that still fail after retries go to `dlq.{domain}.v1` (kept 30 days), with an index in PostgreSQL and the payload in S3.
- An operator uses the Ops UI to see the error, fix the cause, and replay. Each replay records who, when and why.
- A replay uses the same idempotency key, so FinSight never stores a record twice.

### 5.5 Common failure scenarios

| Scenario | What happens | Data loss? |
|---|---|---|
| SAP goes down mid-extraction | Run fails, nothing is published, delta token stays the same; next run repeats the delta | No |
| Network link to AWS drops | Agent writes to an encrypted local spool (24 h) and sends in order when the link returns | No |
| Agent VM fails | Standby VM takes over within 2 minutes (60 s leader lease) | No |
| Kafka broker fails (1 of 3) | Other 2 brokers hold every message (3 copies, min 2 in sync) | No |
| FinSight rate limit (429) | Loader waits for `Retry-After`, then continues | No |
| FinSight down or in maintenance | Circuit opens, data waits in Kafka, drains afterwards | No |
| OAuth token expires during a run | Loader refreshes the token (at 80% of its 1-hour life) and retries | No |
| Duplicate delivery | FinSight drops it by idempotency key (kept 72 h; integration keeps 7 days) | No duplicates |
| Bad record (e.g. invalid GSTIN) | That record goes to the business exception queue; the rest load | No, record is parked |
| SAP support pack changes a CDS view | `$metadata` fingerprint differs; only that domain stops and alerts | No |
| Amount mismatch (e.g. INR 1.50) | Reconciliation marks BREAK (ERR-RECON-002) and alerts | Found and reported |

---

## 6. Reconciliation

Reconciliation proves that FinSight holds exactly what SAP sent.

```mermaid
flowchart LR
  S["SAP control totals<br/>count, debit, credit per company code"] --> C{"Compare"}
  F["FinSight totals<br/>count, debit, credit"] --> C
  C -->|"all match"| OK["RECONCILED"]
  C -->|"differences explained by<br/>quarantine / DLQ"| EX["RECONCILED_WITH_EXCEPTIONS"]
  C -->|"unexplained difference"| BR["BREAK<br/>alert + evidence"]
```

- **Check per batch:** `extracted = loaded + duplicates skipped + DLQ + parked + filtered`. If the two sides differ, it is a break.
- **Amount tolerance:** INR 0.00. Amounts are never re-converted, so any difference is real.
- **Levels:** every batch, daily trial balance by company code / GL account / period (report by T+1 09:00 IST), and monthly for audit sign-off.
- **Target:** zero unexplained breaks.

Example from the simulation ([BATCH-GL-202612251220-001](../reports/recon/BATCH-GL-202612251220-001.md)): 157 extracted, 138 loaded, 19 quarantined, debit = credit = INR 1,16,49,514.43, variance INR 0.00, status RECONCILED_WITH_EXCEPTIONS.

---

## 7. Monitoring

| What | Detail |
|---|---|
| Dashboard | Grafana, 12 panels: freshness, throughput, errors, DLQ depth, reconciliation status, and others |
| Alerts | 34 Prometheus rules; each links to a runbook (RB-01..RB-17) |
| Severity | P1 page 24x7 (ack 5 min); P2 page in business hours (ack 15 min); P3 ticket; P4 weekly review |
| Logs | JSON with 12 fields, including `correlation_id` and `batch_id` to follow one record end to end |

---

## 8. Running the flow locally

The `sim/` folder runs the GL flow on a laptop with PostgreSQL (no Docker). A database table stands in for Kafka.

```
mock SAP -> extractor -> sap.raw.gl.v1 -> transformer -> finsight.ready.gl.v1 -> loader -> mock FinSight
                                             |-> beq.gl.v1 (bad data)            |-> dlq.gl.v1
             reconciler: compares totals, writes reports/recon/, then commits the delta token
```

In the simulation, the delta token is committed after reconciliation passes, which is stricter than the production rule in section 3.2.

```powershell
.\run_all.ps1                                             # start mocks and workers
.\venv\Scripts\python.exe -m sim.cli generate --docs 200 --bad-ratio 0.05
.\venv\Scripts\python.exe -m sim.cli status
```

Failure tests you can run:

| Test | Command |
|---|---|
| FinSight 429 | `sim.cli fs-fault 429 --count 3` |
| FinSight 500, then replay DLQ | `sim.cli fs-fault 500 --count 3 --tenant TNT-MER-MC01-SBX`, then `sim.cli dlq replay` |
| FinSight down | `sim.cli fs-fault 503 --count 5` |
| Token expiry | `sim.cli tokens expire` |
| SAP down mid-batch | `sim.cli sap-fault 503 --count 5 --skip 1` |
| Amount mismatch | `sim.cli tamper --tenant TNT-MER-MC01-SBX --line <lineItemId> --delta 1.50` |

Full detail: [D1 Architecture](D1_Integration_Architecture_v1.md), [D4 Error Handling](D4_Error_Handling_Retry_Framework_v1.md), [D5 Reconciliation](D5_Reconciliation_and_Data_Quality_v1.md), [sim/README.md](../sim/README.md).
