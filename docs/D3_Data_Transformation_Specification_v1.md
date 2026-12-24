# D3 - Data Transformation Specification

| Item | Value |
|---|---|
| Document ID | D3 |
| Title | Data Transformation Specification (SAP S/4HANA -> Zetheta FinSight) |
| Version | v1.0 |
| Date | Project Day 7 |
| Author | `Vinet Kakadea` (Forward Deployed Engineer, Zetheta) |
| Status | Draft for design review |
| Project | 493560B - Custom API Integration between Meridian Manufacturing SAP S/4HANA and Zetheta FinSight |
| Related | D1 Integration Architecture, D2 API Specification (`api/`), D4 Error Handling Framework, D5 Reconciliation and Data Quality (`docs/D5_Reconciliation_and_Data_Quality_v1.md`), field mappings `mappings/MAP_All_Domains_v1.md` / `.xlsx` |

---

## 1. Purpose and scope

This document specifies how the Transformation Engine turns SAP records (12 sources SRC-001..SRC-012) into FinSight request objects (12 destinations DST-001..DST-012). It covers the processing stages, the mapping conventions, and the cross-cutting rules that the field mappings depend on: currency, fiscal periods, hierarchies, master-data ordering, tenant routing, signs, leading zeros, encoding, versioning, reversals and the GSTIN quarantine workflow. The field-level rules (125 mappings) are in `mappings/MAP_All_Domains_v1.md`; this document is the normative reference that those rows cite as "D3 s.N".

Out of scope: extraction mechanics (D1/D2), retry and circuit breaker parameters (D4), reconciliation and DQ rule catalogue (D5).

## 2. Transformation architecture

### 2.1 Position in the pipeline

```mermaid
flowchart LR
  A[SAP Extraction Agent<br/>Pune DC] -->|mTLS| B[Ingestion Gateway]
  B --> C[(Kafka MSK<br/>sap.raw.domain.v1)]
  C --> D[Transformation Engine<br/>EKS, consumer group per domain]
  D --> E[(finsight.ready.domain.v1)]
  E --> F[FinSight Loader]
  D -->|DQ / mapping failure| G[(dlq.domain.v1 +<br/>business exception queue)]
  D -->|wire tap| H[(integration.audit.v1)]
  D -->|control totals| I[(integration.recon.v1)]
  D <-->|caches, FX, tenant map,<br/>parked records| J[(integration_control<br/>PostgreSQL)]
```

The engine is a set of Python 3.12 services, one Kafka consumer group per domain (`te-gl`, `te-ap`, ... `te-inventory`). Each group is a bulkhead: its own pods, its own partitions (gl 24, ap/ar 12, others 6), its own DLQ. A failure in AP mapping does not slow GL.

### 2.2 Processing stages

Each message passes through seven stages. Stages are pure functions on a record (or a document group) plus read-only lookups, so a record can be replayed from `sap.raw.*` or from S3 raw (`mer-int-raw-aps1`) with the same result for the same `transformVersion`.

| # | Stage | What it does | Failure route | Metric |
|---|---|---|---|---|
| 1 | Parse | Avro deserialise with Glue Schema Registry; resolve claim check (S3 pointer for packages > 1 MB); attach `correlationId`, `extractionBatchId`, `kafkaOffset` | Schema incompatible or writer schema unknown -> ERR-MAP-007 (CLS-PRM-02), domain halted; undeserialisable message -> ERR-MAP-014 (poison, DLQ) | `te_parse_errors_total` |
| 2 | Normalise | Types and formats: DATS -> ISO date, ALPHA_OUT, Decimal amounts, currency code upper-case, UTF-8 NFC, SAP sign rules (s.9) | ERR-MAP-002 / ERR-MAP-004 -> fix or DLQ | `te_normalise_fixes_total` |
| 3 | Validate | Record-level DQ rules (D5 s.10: null, format, range, cross-field) | BLOCK -> DLQ; QUARANTINE -> business exception queue; WARN -> flag and continue | `te_dq_failures_total{rule}` |
| 4 | Enrich | Lookups: tenant map, CoA map, cost/profit centre cache, vendor/customer cache, FX rates (s.4), hierarchy paths (s.6), GST components | Missing reference -> park and on-demand sync (s.7), then business exception | `te_enrich_miss_total` |
| 5 | Map | Build target object per mapping rows MAP-xx-nnn; add `lineage` block | ERR-MAP-006 -> DLQ, alert engineering | `te_records_mapped_total` |
| 6 | Aggregate (where needed) | Document- or set-level steps: GL document balance and GST totals (DQ-022, DQ-026); PO history sums (GR/IR); budget unpivot/pivot; bank statement balance; credit exposure per customer | Whole document/statement held: ERR-MAP-010 (imbalance), ERR-MAP-015 (GST), ERR-MAP-022 (other control totals) | `te_documents_rejected_total` |
| 7 | Serialise | JSON camelCase per D2 schema, Decimal to JSON number with fixed scale; compute Idempotency-Key (s.10); group into chunks of <= 1,000 records or 5 MB per tenant; publish to `finsight.ready.{domain}.v1` | Size/serialisation errors -> DLQ | `te_ready_published_total` |

Aggregation runs on a document group, not across documents. The Extraction Agent emits an end-of-request control message per ODP delta request (record count, SUM(HSL) by DRCRK, key hash). All lines of one accounting document belong to the same delta request and the same Kafka partition (key `{companyCode}|{documentKey}`), so the engine buffers lines per `(requestId, documentId)` and closes the group when the end-of-request message arrives. The same control message feeds batch reconciliation (D5 s.4).

### 2.3 Content-based routing

The router (Hohpe/Woolf Content-Based Router) runs after Parse and selects the mapping pipeline from message content, not only from the topic:

| Rule | Condition | Route |
|---|---|---|
| R1 Domain | Topic `sap.raw.{slug}.v1` and header `domain` | Domain pipeline (12) |
| R2 Account type | SRC-002/003 item `FinancialAccountType` K / D | AP / AR pipeline; any other value -> DLQ (contract error) |
| R3 Tax lines | GL line with tax group or GST tax key (Lookups L-04) | GST enrichment branch (MAP-GL-021/022) |
| R4 Reversal | `IsReversal`/`STBLG` set | Reversal branch (s.11) |
| R5 Deletion | ODP record mode `ODQ_CHANGEMODE = 'D'` | Deletion branch (s.11) |
| R6 Tenant | `companyCode` via tenant map | Tenant-specific output batch; unknown -> halt that company code (s.8) |
| R7 Master data | Domains costcentre, profitcentre, fixedasset | Master-data priority lane in Loader (s.7) |

### 2.4 Throughput sizing

Design load is 350K records/day at peak (5x), architecture 700K/day. The slowest stage is Enrich (cache lookups, in-memory, < 0.2 ms per lookup). With 24 GL partitions and one pod per 4 partitions, the engine processes ~2,000 records/s, so a 500K-record catch-up batch (TST-NFR-001) needs about 4-5 minutes of transformation time, well inside the 2-hour SLA. Scale-out is by partitions: adding pods up to one per partition raises GL capacity to about 8,000 records/s.

## 3. Mapping conventions

### 3.1 Mapping template

Every mapping row has the eight required elements from the Day 6 template, plus a CDS element column:

| Column | Content |
|---|---|
| Mapping ID | `MAP-{DOMAIN}-{NNN}`, domains GL, AP, AR, CC, PC, ML, PO, SO, FA, BNK, BUD, INV |
| Source (table.field) | SAP table field per Appendix A (ACDOCA.HSL) |
| CDS element | Element of the CDS view read by the agent (I_JournalEntryItem.AmountInCompanyCodeCurrency); `custom Z_*` marks client-specific views |
| Target field | FinSight object and field in camelCase (`journalEntry.amountLC`) |
| Data type | SAP DDIC type -> target type (CURR(23,2) -> decimal(17,2)) |
| Transformation rule | Pseudo-code using the functions in 3.2 |
| Validation rule | Rule text with DQ-xxx reference (D5 s.10) |
| Error handling | ERR-MAP-xxx code and route |
| Business context | Why the field matters to Meridian's finance users |

### 3.2 Pseudo-functions

| Function | Definition |
|---|---|
| `FORMAT(d,'YYYY-MM-DD')` | SAP DATS `YYYYMMDD` -> ISO date; `00000000` or blank -> null |
| `ALPHA_OUT(x)` | All-digit value: strip leading zeros, all zeros -> `'0'`; otherwise TRIM (s.9.2) |
| `ALPHA_IN(x, n)` | Left-pad all-digit value with zeros to length n (used when querying SAP by key) |
| `LOOKUP name(key)` | Read from versioned lookup table in `integration_control` (Lookups L-01..L-12 in the mapping file) |
| `convert(amount, from, to, type, date)` | s.4 |
| `ROUND_HALF_EVEN(x, n)` | Python `Decimal.quantize` with `ROUND_HALF_EVEN` |
| `NFC(s)` | Unicode normalisation form C |
| `tenant_map(bukrs)` | MC01 -> TNT-MER-MC01, MC02 -> TNT-MER-MC02, MC03 -> TNT-MER-MC03 (`-SBX` suffix outside PRD) |

### 3.3 Naming and structure

- Target objects: `journalEntry`, `payable`, `receivable`, `costCentre`, `profitCentre`, `materialValuation`, `purchaseOrder`, `salesOrder`, `fixedAsset`, `bankTransaction`, `budgetActual`, `inventoryPosition`.
- All objects carry `tenantId`, `companyCode` and a `lineage` block (sapDocumentNumber, companyCode, fiscalYear, lineItem, extractionBatchId, kafkaOffset, transformVersion, finsightRecordId).
- Records are line-level (one journal line, one open item, one PO item). Header fields are repeated on each line so FinSight can process lines independently.
- Amounts: `amountLC` (company code currency, INR), `amountTC` (transaction currency), `amountGC` (group currency). Derived INR values on documents that SAP does not hold in INR (PO, SO, credit limit) carry an `fx` block: `fx.rate`, `fx.rateType`, `fx.rateDate`, `fx.isStaleRate`, `fx.triangulated`.
- Enumerations are upper snake case (`DEBIT`, `D31_60`, `DELIVERED_NOT_BILLED`).

### 3.4 Mapping summary

Field mappings: [`mappings/MAP_All_Domains_v1.md`](../mappings/MAP_All_Domains_v1.md) (Excel: `mappings/MAP_All_Domains_v1.xlsx`).

| Domain | Source -> Destination | Target object | Brief minimum | Mappings | Key patterns covered |
|---|---|---|---|---|---|
| GL General Ledger | SRC-001 -> DST-001 | journalEntry | 12 | 24 | Composite key, 3 currencies, fiscal period + special periods, reversal, GST breakdown, tenant routing, intercompany partner |
| AP Accounts Payable | SRC-002 -> DST-002 | payable | 8 | 15 | Vendor enrichment, GSTIN/PAN validation, ageing buckets, net due date, clearing, MSME |
| AR Accounts Receivable | SRC-003 -> DST-003 | receivable | 8 | 16 | Credit limit (FSCM), credit utilisation, dunning level, ageing, O2C link |
| CC Cost Centre | SRC-004 -> DST-004 | costCentre | 6 | 10 | Time-dependent master, hierarchy flattening (7 levels) |
| PC Profit Centre | SRC-005 -> DST-005 | profitCentre | 4 | 7 | Segment alignment, hierarchy, multi-company assignment |
| ML Material Ledger | SRC-006 -> DST-006 | materialValuation | 5 | 9 | Actual costing (periodic unit price), price difference allocation |
| PO Purchase Orders | SRC-007 -> DST-007 | purchaseOrder | 4 | 10 | Pricing conditions, GR/IR balance, FX conversion |
| SO Sales Orders | SRC-008 -> DST-008 | salesOrder | 3 | 9 | Revenue recognition stage |
| FA Fixed Assets | SRC-009 -> DST-009 | fixedAsset | 3 | 8 | Depreciation method and area, NBV, time-dependent assignment |
| BNK Bank Statements | SRC-010 -> DST-010 | bankTransaction | 3 | 9 | MT940/BAI2/CAMT.053 normalisation, statement balance |
| BUD Budget vs Actual | SRC-011 -> DST-011 | budgetActual | - | 4 | Unpivot WKG001-016, plan/actual pivot, variance |
| INV Inventory | SRC-012 -> DST-012 | inventoryPosition | - | 4 | Stock categories, storage-location valuation |
| **Total** | | | **50** | **125** | |

## 4. Currency conversion specification

### 4.1 Principles

1. SAP amounts are carried as extracted. `amountLC` = HSL, `amountTC` = WSL, `amountGC` = KSL. SAP already converted them at posting with its own rate; re-converting would create differences against SAP reports and break reconciliation.
2. Conversion happens only for values SAP does not store in INR: PO net value (EKPO.NETWR in EKKO.WAERS), SO net value (VBAP.NETWR in WAERK), FSCM credit limit in a non-INR segment currency, bank foreign amounts where needed, and the plausibility check of AP/AR document rates (MAP-AP-011).
3. Rate source: SAP table TCURR, rate type `M` (average rate), replicated daily at 05:00 IST into `integration_control.fx_rate` and refreshed on demand when a lookup misses. TCURR is maintained by Meridian's existing daily rate upload; the integration never writes rates.

### 4.2 TCURR inverted date

TCURR.GDATU stores the validity date as `99999999 - YYYYMMDD` (CHAR8), so the newest rate sorts first. Conversion:

```text
inv(date)      = 99999999 - INT(FORMAT(date,'YYYYMMDD'))      # 2025-08-15 -> 99999999-20250815 = 79749184
date(gdatu)    = 99999999 - INT(gdatu)                         # 79749184 -> 20250815
valid rate on D = row with KURST='M', FCURR=f, TCURR=t and the smallest GDATU >= inv(D)
                 (= the latest validity date on or before D)
```

### 4.3 Rate calculation

```python
def rate(f, t, d):                              # returns (Decimal rate, rate_date, stale, triangulated)
    if f == t: return Decimal(1), d, False, False
    r = tcurr_lookup('M', f, t, d)              # direct pair, s.4.2
    if r is None:
        inv = tcurr_lookup('M', t, f, d)        # inverse pair
        r = invert(inv) if inv else None
    tri = False
    if r is None and 'INR' not in (f, t):       # triangulation via INR
        r1, r2 = rate(f, 'INR', d), rate('INR', t, d)
        r, tri = combine(r1, r2), True
    if r is None:                               # ERR-MAP-005: nearest available date
        r = tcurr_nearest('M', f, t, d)         # nearest before, else nearest after
        if r is None: raise MapError('ERR-MAP-005')   # no rate at all -> DLQ
        r.stale = True
    if (d - r.rate_date).days > 4: r.stale = True     # weekend + 1 holiday tolerance
    return r

def effective(row):                             # one TCURR row -> units of TCURR per 1 unit of FCURR
    u = Decimal(row.UKURS)
    base = u if u > 0 else 1 / abs(u)           # negative UKURS = indirect quotation
    return base * Decimal(row.TFACT) / Decimal(row.FFACT)   # ratio factors, e.g. 100 JPY = 56 INR

def convert(amount, f, t, d):
    r = rate(f, t, d)
    raw = Decimal(amount) * r.value             # full precision (28 digits) until here
    return quantize(raw, minor_units(t), ROUND_HALF_EVEN), fx_block(r)
```

Example: EKKO.WAERS = USD, NETWR = 12,500.00, BEDAT = 2025-08-15, TCURR M USD->INR GDATU 79749185 (2025-08-14) UKURS 87.45000, FFACT 1, TFACT 1. The rate dated 14 Aug is the latest on or before 15 Aug. `netValueLC = 12,500.00 x 87.45 = 10,93,125.00` INR, `fx = {rate: 87.45, rateType: "M", rateDate: "2025-08-14", isStaleRate: false, triangulated: false}`.

### 4.4 Rounding and minor units

| Item | Rule |
|---|---|
| Arithmetic | Python `Decimal`, context precision 28; no binary floating point anywhere in the engine |
| Final rounding | `ROUND_HALF_EVEN` to the target currency's ISO 4217 minor units, once, at the end of a calculation |
| Minor units | INR, USD, EUR, GBP 2; JPY, KRW 0; KWD, BHD, OMR 3 |
| SAP internal format | SAP stores CURR fields with 2 decimals; for currencies with other decimals (TCURX.CURRDEC) the value is shifted (JPY 1,000 is stored as 10.00). OData CDS services with currency annotations return the external value. If a source returns internal format (RFC/JCo reads), the engine applies `external = internal x 10^(2 - CURRDEC)`. Verified per service in DEV (S4D client 100). |
| Rates | Kept at 5 decimals as in TCURR.UKURS |
| Allocation remainders | When an amount is split (price difference allocation, MAP-ML-007), the last share is computed as total minus the others so the parts add up exactly |

### 4.5 Stale-rate handling (ERR-MAP-005)

If no rate exists on or before the date, the engine uses the nearest available date (Appendix J default action: the nearest earlier rate, else the nearest later rate) and sets `fx.isStaleRate = true`. The record is loaded, counted in the D5 accuracy dimension as "converted with stale rate", and listed in the daily reconciliation dashboard. If no rate exists at all for the pair (including triangulation), the record goes to the DLQ. A rate more than 4 calendar days older than the conversion date is also flagged stale.

## 5. Fiscal period mapping (variant V3)

### 5.1 Rule

Meridian uses fiscal year variant V3 (April to March). SAP fiscal year 2025 runs 1 April 2025 to 31 March 2026 (GJAHR = 2025).

```text
p = INT(POPER)                                   # 1..16
fiscalYear     = 'FY' + GJAHR + '-' + RIGHT(GJAHR+1, 2)          # FY2025-26
if 1 <= p <= 9 :  calendarMonth = p + 3;  calendarYear = GJAHR
if 10 <= p <= 12: calendarMonth = p - 9;  calendarYear = GJAHR + 1
if 13 <= p <= 16: calendarMonth = 3;      calendarYear = GJAHR + 1
fiscalPeriod     = min(p, 12)
isSpecialPeriod  = p >= 13
adjustmentPeriod = p if p >= 13 else null
```

For normal periods the posting date must lie in the mapped calendar month (DQ-024). Special periods 13-16 have a March posting date (SAP only allows special periods with a posting date in the last regular period). Full table: Lookups L-01 in the mapping file.

### 5.2 Worked examples

| Case | BUDAT | GJAHR | POPER | fiscalYear | fiscalPeriod | calendarYear-Month | isSpecialPeriod | adjustmentPeriod |
|---|---|---|---|---|---|---|---|---|
| First month | 2025-04-10 | 2025 | 001 | FY2025-26 | 1 | 2025-04 | false | null |
| Diwali sales | 2025-10-21 | 2025 | 007 | FY2025-26 | 7 | 2025-10 | false | null |
| Calendar rollover | 2026-01-20 | 2025 | 010 | FY2025-26 | 10 | 2026-01 | false | null |
| Year-end close | 2026-03-31 | 2025 | 012 | FY2025-26 | 12 | 2026-03 | false | null |
| Audit adjustment | 2026-03-31 | 2025 | 014 | FY2025-26 | 12 | 2026-03 | true | 14 |
| Invalid | 2026-03-31 | 2025 | 017 | - | - | - | - | ERR-MAP-012 -> DLQ |

FinSight monthly views group by `calendarYear`/`calendarMonth`; audit views use `isSpecialPeriod` to show period 12 before and after adjustments. This satisfies TST-FNC-005 (periods 001-012 map to their month, 013-016 map to 012 with the flag).

## 6. Hierarchy flattening algorithm

### 6.1 Sources

| Hierarchy | Root | Nodes | Leaves |
|---|---|---|---|
| Cost centre standard hierarchy | TKA01.KHINR for controlling area MCCA | SETNODE with SETCLASS `0101`, SUBCLASS `MCCA` (SETNAME parent -> SUBSETNAME child, ordered by LINEID/SEQNR) | CSKS.KHINR per validity interval (standard hierarchy); SETLEAF ranges VALFROM..VALTO for alternative groups |
| Profit centre standard hierarchy | Standard hierarchy of MCCA (TKA01 / KE59 setting) | SETNODE SETCLASS `0106` | CEPC.KHINR per validity interval |

If Meridian later moves profit centre hierarchies to S/4HANA Global Hierarchies (HRRP_* tables, time-dependent), the same algorithm runs per hierarchy validity interval and the result is intersected with master data intervals.

### 6.2 Output

One row per cost centre (or profit centre) and validity interval: `id, validFrom, validTo, hierarchy.level1 .. hierarchy.level7, hierarchy.path, hierarchy.depth, hierarchy.isOrphan, hierarchy.version`. Seven level columns cover the 7-level hierarchy in TST-FNC-006. Ragged branches are filled down: if a leaf hangs at level 4, levels 5-7 repeat the level 4 node, and `depth = 4` shows the true depth.

### 6.3 Pseudo-code

```python
MAX_LEVELS = 7

def flatten(root, setnode_rows, masters):
    children = defaultdict(list)
    for r in sorted(setnode_rows, key=lambda r: (r.SETNAME, r.LINEID)):
        children[r.SETNAME].append(r.SUBSETNAME)

    node_path, warnings = {}, []
    def walk(node, path, on_path):
        if node in on_path:                                   # cycle
            raise MapError('ERR-MAP-017', f'cycle at {node}')
        if node in node_path:                                 # node under two parents
            warnings.append(('ERR-MAP-017', f'duplicate parent for {node}')); return
        path = path + [node]
        node_path[node] = path
        for c in children.get(node, []):
            walk(c, path, on_path | {node})
    walk(root, [], frozenset())

    rows = []
    for m in masters:                                         # one CSKS/CEPC validity interval each
        p = node_path.get(m.KHINR)
        orphan = p is None
        if orphan:
            p = [root, 'UNASSIGNED']; warnings.append(('ERR-MAP-017', f'orphan {m.id}'))
        if len(p) > MAX_LEVELS:
            warnings.append(('ERR-MAP-017', f'depth {len(p)} > 7 for {m.id}'))
        levels = (p[:MAX_LEVELS] + [p[min(len(p), MAX_LEVELS) - 1]] * MAX_LEVELS)[:MAX_LEVELS]
        rows.append(dict(id=m.id, validFrom=m.DATAB, validTo=m.DATBI,
                         level=levels, path='/'.join(p), depth=len(p), isOrphan=orphan))
    version = sha256('\n'.join(sorted(f'{a}>{b}' for a in children for b in children[a])))
    return rows, version, warnings
```

### 6.4 Rules

| Topic | Rule |
|---|---|
| Time dependency | SET hierarchies (SETNODE/SETLEAF) have no validity dates; the time dependency is in the master data. A cost centre with two CSKS intervals (DATAB/DATBI) can sit under different nodes in each interval, so the engine emits one flattened row per interval. FinSight keeps them as type-2 history and joins postings by `postingDate` between `validFrom` and `validTo`. |
| Hierarchy changes | Daily 05:00 full read. `hierarchy.version` (SHA-256 of the sorted edge list) is compared with the last published version; unchanged versions are not re-sent. A changed version re-publishes all rows of that hierarchy via DST-004/DST-005 PUT. |
| Orphans | Leaf whose node is not reachable from the root: `level1 = root`, `level2 = 'UNASSIGNED'`, `isOrphan = true`, WARN ERR-MAP-017, reported to the CO master data owner. Postings are not blocked. |
| Cycles | The whole new hierarchy version is rejected (not published); FinSight keeps the previous version; P3 ticket to SAP CO team. |
| Max depth | 7 level columns; deeper nodes stay in `path`, WARN. SAP itself has no fixed limit. |
| Leaf ranges | SETLEAF `VALOPTION = 'BT'` ranges are expanded against the CSKS key list; `EQ` taken as is; `VALSIGN = 'E'` (exclude) removes keys. |

## 7. Master-data dependency ordering

FinSight rejects transactions that reference unknown master data (404 RESOURCE_NOT_FOUND, 422 REFERENTIAL_INTEGRITY). Load order:

```mermaid
flowchart LR
  T[Tenant map + CoA map<br/>config] --> S[Segments]
  S --> PC[Profit centres<br/>DST-005]
  PC --> CC[Cost centres + hierarchy<br/>DST-004]
  CC --> FA[Fixed assets<br/>DST-009]
  CC --> TX[Transactions<br/>GL, AP, AR, PO, SO, ML, INV, BNK]
  PC --> TX
  CC --> BUD[Budget vs actual<br/>DST-011]
```

| Mechanism | Detail |
|---|---|
| Daily order | Airflow DAG `md_daily` at 05:00 IST: profitcentre -> costcentre (incl. hierarchy) -> fixedasset -> budget. Each task waits for the previous Loader batch to reach `COMPLETED` (GET /batches/{batchId}). Target finish 07:00 (Tier 3 SLA). |
| Loader priority | Master-data topics use a priority lane in the Loader: within a tenant's 480 requests/min normal-load quota (D1 section 11.6; plus 60 req/min retry budget, 540 of the 600 limit), master data is sent before queued transactions. |
| Intraday new master data | A cost centre created at 10:00 and used at 11:00 is not yet in the daily load. The engine detects the miss in Enrich (cache lookup), parks the record in `integration_control.parked_record`, and triggers an on-demand single-key read (`I_CostCenter(ControllingArea='MCCA',CostCenter='...')` OData) followed by a DST-004 PUT. Parked records are retried each 30-minute cycle, maximum 2 cycles (60 min); then they go to the business exception queue with ERR-MAP-003 / ERR-MAP-013 / ERR-MAP-021. |
| Caches | Vendor, customer, material, cost/profit centre and CoA caches in `integration_control`, loaded into engine memory, refreshed on each master-data batch and on-demand miss. |
| Late reference after load | If FinSight still returns 422 REFERENTIAL_INTEGRITY, D4 handling applies (CLS-DQ-02) and D5 raises ERR-RECON-003 to trigger master-data resync. |

## 8. Multi-company-code tenant routing

| Rule | Detail |
|---|---|
| Mapping | MC01 -> `TNT-MER-MC01`, MC02 -> `TNT-MER-MC02`, MC03 -> `TNT-MER-MC03`; non-prod tenants add `-SBX`. Table `integration_control.tenant_map` (versioned, change via Git + Argo CD). |
| Record level | Each record's `tenantId` is derived from its own `companyCode` (RBUKRS/BUKRS), never from the batch. |
| Batch level | Serialise groups records by tenant; one FinSight batch contains one tenant only. The Loader checks `record.tenantId == path tenantId` before sending (cross-contamination guard, TST-FNC-004). |
| Cross-company postings | SAP creates one accounting document per company code (linked by BKPF.BVORG). Each goes to its own tenant; `tradingPartner` (RASSC) supports intercompany elimination. |
| Shared master data | Profit centres assigned to several company codes are published once per tenant (MAP-PC-006). The controlling area MCCA spans all three company codes; cost centres go to the tenant of CSKS.BUKRS. |
| Unknown company code | ERR-MAP-008 (CLS-PRM-03): records of that company code are held in the DLQ, other company codes continue, P2 alert. A new company code needs a tenant map change and a FinSight tenant. |
| Credentials and limits | OAuth tokens, rate-limit buckets and circuit breakers are per tenant (D4). |

## 9. Normalisation rules

### 9.1 Sign handling

FinSight convention: debit positive, credit negative, plus an explicit `debitCreditIndicator`.

| Source | SAP storage | Rule |
|---|---|---|
| ACDOCA HSL/WSL/KSL | Signed (debit +, credit -) | Carry as is; DRCRK S/H -> DEBIT/CREDIT |
| BSEG, BSIK/BSAK, BSID/BSAD DMBTR/WRBTR | Unsigned + SHKZG | `amount = value x (-1 if SHKZG = 'H' else 1)` |
| Negative postings (BSEG.XNEGP = 'X') | Side kept, sign reversed | Keep indicator, amount sign as SAP; `isNegativePosting = true`; excluded from sign check DQ-023 |
| EKBE (PO history) | Unsigned + SHKZG | Same as BSEG; reversed GR (SHKZG = 'H') reduces GR totals |
| FEBEP KWBTR | Unsigned + EPVOZ | `S` (debit, outflow) -> negative, `H` (credit, inflow) -> positive |
| COSP/COSS WKG001-016 | Signed | Carry as is |
| ANLC accumulated depreciation | Negative | Sent as positive `accumulatedDepreciationLC`; NBV = APC - accumulated |
| GST (BSET HWSTE) | Signed by tax direction | Components sent as absolute values per tax group; direction follows the line they belong to |

Document check: `SUM(amountLC) = 0` per documentId (DQ-022) before any line of the document is published.

### 9.2 Leading zeros (ALPHA conversion)

SAP stores all-digit keys left-padded to field length (internal format): cost centre `0000110510`, vendor `0000300125`, document `0100004711`. Alphanumeric keys are stored unpadded (`MC01PUNE`).

- Outbound to FinSight: `ALPHA_OUT` (strip leading zeros from all-digit values; keep `'0'` for all zeros; alphanumeric values only trimmed). All domains apply the same function, so `journalEntry.costCentre` always equals `costCentre.costCentreId`.
- Inbound to SAP (on-demand reads): `ALPHA_IN` with field length (KOSTL 10, LIFNR 10, KUNNR 10, BELNR 10, MATNR 40 when MATCONV lexicographic is off).
- Item numbers (BUZEI, EBELP, POSNR, ESNUM) keep their fixed width in composite keys so keys sort correctly.

### 9.3 Character encoding

| Rule | Detail |
|---|---|
| Encoding | SAP S/4HANA is Unicode. OData returns UTF-8 JSON; JCo strings (UTF-16) are encoded to UTF-8. Kafka/Avro strings, PostgreSQL (`UTF8`) and FinSight JSON are UTF-8 end to end. |
| Normalisation | Unicode NFC; strip C0/C1 control characters (TAB, CR and LF become a space); trim; collapse internal runs of spaces. |
| Scripts | Vendor and customer names may be in Devanagari (Pune, Nashik, Aurangabad: Marathi/Hindi), Gujarati (Ahmedabad, Rajkot) or Tamil (Chennai, Coimbatore). Kept as is, never transliterated. Test strings: `मेरिडियन ट्रेडर्स`, `રાજકોટ ફોર્જિંગ`, `கோயம்புத்தூர் இன்ஜினியரிங்`. |
| Lengths | SAP CHAR lengths are characters, not bytes. Truncation (if a FinSight limit is shorter) counts code points and never splits a combining sequence (Devanagari matras, Tamil vowel signs). |
| Invalid bytes | Not expected from SAP; if found, DQ-039 fails, the field is replaced with U+FFFD for display fields and the record is flagged. Key fields with invalid characters go to the DLQ. |

## 10. Idempotency, change sequence and schema versioning

### 10.1 Idempotency key and changeSeq

`Idempotency-Key = SHA-256('S4H|{domain}|{businessKey}|{changeSeq}')`. FinSight keeps keys 72 h, we keep 7 days. `changeSeq` identifies a business change, so a re-extracted unchanged record produces the same key and is skipped, while a real change produces a new one.

| Domain | businessKey | changeSeq |
|---|---|---|
| GL | lineItemId | `P` posted; `R` when the original is later reversed (isReversed update) |
| AP / AR | payableId / receivableId | `O` open; `C{AUGBL}` cleared; daily re-age `A{asOfDate}` |
| PO / SO | item ID | CDS `LastChangeDateTime` (UTC, yyyyMMddHHmmss) |
| CC / PC / FA | id + validFrom | `h` + first 16 hex of SHA-256 of the canonical business payload |
| ML / BUD | valuationId / budgetActualId | content hash as above |
| INV | inventoryPositionId (includes snapshotDate) | content hash |
| BNK | bankTransactionId | `{VB1OK}{VB2OK}` posting state |

For timestamp-based changeSeq the Loader keeps the last applied value per business key and drops older ones (out-of-order guard).

### 10.2 transformVersion

| Change type | Example | Version bump | Effect |
|---|---|---|---|
| Patch | Fix a lookup value, correct a rounding bug that changes no field definitions | 1.0.0 -> 1.0.1 | Same topics; affected records may be replayed |
| Minor | Add an optional target field (e.g. `gst.placeOfSupply`) | 1.0.x -> 1.1.0 | Avro BACKWARD compatible; same topics; D2 minor version |
| Major | Rename/remove a field or change its meaning | 1.x -> 2.0.0 | New topic `finsight.ready.{domain}.v2`, D2 major version, parallel run, cut-over per domain feature flag |

- Mapping rules and lookups are versioned configuration in Git, deployed by Argo CD with the engine image. The engine stamps `lineage.transformVersion` on every record.
- Each mapping change is logged in CHANGELOG.md with the Mapping ID and approved in design review.
- Replay: raw messages are kept 7 days in Kafka and in S3 raw (`mer-int-raw-aps1`) for longer; replay with a new version runs through the same stages. A corrective replay of already-loaded records uses `changeSeq + '.r{n}'` to get a new Idempotency-Key and must use FinSight's replace semantics; this is coordinated with Marcus Wei (open item OI-03), because Appendix B treats a same-key different payload as DUPLICATE_ENTRY.

## 11. Deletions and reversals

| Case | SAP behaviour | Integration rule |
|---|---|---|
| GL reversal (FB08, MR8M, VF11) | New document with STBLG/STJAH reference; original gets reversal reference; ACDOCA XREVERSING / XREVERSED | Reversal document sent as new journal entries with `isReversal = true`, `reversedDocumentId`; original lines re-sent with `isReversed = true` (changeSeq `R`). Nothing is deleted in FinSight. Validation: reversal lines sum to -1 x original per account. |
| Original arrives after reversal (ordering across delta requests) | - | Reversal is parked up to 2 cycles (ERR-MAP-021) until the original is known, then business exception. |
| Negative posting | Same side, negative amount | s.9.1 |
| Posted FI documents | Cannot be deleted in SAP | ODP deletion records (`ODQ_CHANGEMODE = 'D'`) for GL come only from archiving; they are logged and ignored, never propagated. |
| Parked/held documents | Not in ACDOCA | Not extracted. |
| AP/AR clearing | Item moves BSIK -> BSAK (BSID -> BSAD) | Same payableId updated to `CLEARED` (changeSeq `C{AUGBL}`); no delete. |
| Clearing reset (FBRA) | Clearing removed, item open again | Update back to `OPEN` with changeSeq `O.{timestamp}`. |
| PO item deleted / blocked | EKPO.LOEKZ = 'L' / 'S' | `itemStatus = DELETED` / blocked; record kept. |
| SO item rejected | VBAP.ABGRU set | `revenueRecognitionStage = CANCELLED`. |
| Master data deletion (rare) | ODP 'D' record | PUT with status `DELETED` (soft delete); historic transactions keep their reference. |
| Bank statement deleted before posting | FEBKO/FEBEP removed | ODP 'D' -> `bankTransaction` status `VOID`; posted items cannot be deleted. |

## 12. GSTIN quarantine workflow (case study 3)

Scenario: about 15% of vendor master records extracted from SAP have GSTINs that fail validation. The pipeline must quarantine those records, notify Accounts Payable and continue with clean records.

### 12.1 Validation (vendor cache refresh on every AP cycle and daily full at 05:00)

| Rule | Check | DQ rule |
|---|---|---|
| Format | `^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$` after upper-case and space removal | DQ-007 |
| Check digit | Character 15 = mod-36 checksum of characters 1-14 (GSTN algorithm) | DQ-008 |
| PAN | LFA1.J_1IPANNO matches `^[A-Z]{5}[0-9]{4}[A-Z]$` | DQ-009 |
| GSTIN-PAN | GSTIN characters 3-12 = PAN | DQ-010 |
| State | GSTIN characters 1-2 = GST state code of LFA1.REGIO (e.g. Maharashtra 27, Gujarat 24, Tamil Nadu 33) | DQ-011 |
| Duplicate | Same GSTIN on more than one active vendor | DQ-041 (warn) |

Blank GSTIN is valid only for vendor account groups configured as unregistered or foreign (`gstinStatus = NOT_REGISTERED`).

### 12.2 Flow

```mermaid
sequenceDiagram
  participant AG as Extraction Agent
  participant TE as Transformation Engine (te-ap)
  participant Q as dq_quarantine + business exception queue
  participant LD as FinSight Loader
  participant AP as AP team (Teams/email)
  participant SAP as SAP BP (master data)
  AG->>TE: I_Supplier delta + open items
  TE->>TE: DQ-007..011 per vendor
  alt valid
    TE->>LD: payables with vendorGstin, gstinStatus=VALID
  else invalid
    TE->>Q: quarantine vendor (ERR-MAP-016, CLS-DQ-01)
    TE->>LD: payables with vendorGstin=null, gstinStatus=INVALID_QUARANTINED, gst block intact
    Q->>AP: daily 09:30 digest + Teams card
    AP->>SAP: correct tax number (BP, category IN3)
    SAP->>AG: BP change in next ODP delta
    AG->>TE: corrected vendor
    TE->>Q: release (RELEASED)
    TE->>LD: re-send open items, gstinStatus=VALID
  end
```

### 12.3 Rules

1. **Quarantine scope.** The vendor master record is quarantined, not the money. Open items of a quarantined vendor are still loaded, with `vendorGstin = null`, `gstinStatus = INVALID_QUARANTINED` and the GST components preserved. Blocking them would make the AP subledger disagree with the GL in FinSight and create reconciliation breaks for a master-data issue. FinSight ITC analytics exclude flagged items.
2. **Record.** `integration_control.dq_quarantine`: vendorId, companyCode, failed rules, submitted value, first seen, last seen, open AP value, GST at risk (sum of `gst.*` on open items), status (OPEN, RELEASED, WAIVED). Each entry is also published to `dlq.ap.v1` as a business exception (category DATA_QUALITY) so the ops UI shows it with the other exceptions.
3. **Notify.** Accounts Payable master-data team: Teams card on the first occurrence of each vendor; daily 09:30 IST email digest with CSV (vendor, name, plant, company code, GSTIN value, failed rule, suggested fix, open value, GST at risk). Quarantined vendors with open items above INR 10,00,000 are highlighted.
4. **SLA and escalation.** Correction within 5 business days; after 5 business days escalate to the AP manager; after 10 business days to the CFO office (Ananya Krishnan) as ITC exposure. Ageing is shown on the daily reconciliation dashboard (D5 s.6.2).
5. **Release.** The vendor change in SAP (BP transaction, tax category IN3, synchronised to LFA1.STCD3) arrives in the next ODP delta, passes DQ-007..011, the quarantine row is set RELEASED and the vendor's open items are re-sent with `gstinStatus = VALID`. Every state change is written to the audit store.
6. **Systemic failure guard.** 15% is a data problem; a sudden jump points to a pipeline defect (for example reading STCD1 instead of STCD3). If more than 30% of vendors in one refresh fail, or the failure rate rises by more than 10 percentage points over the 7-day average, the engine keeps the last good vendor cache, raises a P2 alert to the FDE on-call, and transactions continue with the last good vendor data.
7. **Phase 2 (not in v1).** Online verification against the GST Network through a licensed GST Suvidha Provider, as an asynchronous enrichment, not in the 30-minute path.

## 13. Worked end-to-end example

### 13.1 Source document

A staff canteen vendor invoice in Pune (MC01, intra-state), posted 15 Aug 2025 with document type KR. The canteen service is blocked input tax credit (CGST Act s.17(5)), so the non-deductible CGST and SGST (2.5% each, illustrative) are part of the expense line and SAP records them in BSET with tax key NVV. The document has two lines.

BKPF: BUKRS `MC01`, BELNR `0100004711`, GJAHR `2025`, BLART `KR`, BUDAT `20250815`, BLDAT `20250812`, MONAT `05`, USNAM `APCLERK07`, XBLNR `CAN/2025/0815`, STBLG blank.

| Field (ACDOCA) | Line 001 (vendor) | Line 002 (expense) |
|---|---|---|
| BUZEI / DOCLN | 001 / 000001 | 002 / 000002 |
| RACCT | 0021100000 (Sundry creditors - domestic) | 0052040000 (Staff welfare - canteen) |
| KOART / LIFNR | K / 0000300125 | S / - |
| HSL / RHCUR | -105000.00 INR | 105000.00 INR |
| WSL / RWCUR | -105000.00 INR | 105000.00 INR |
| KSL / RKCUR | -105000.00 INR | 105000.00 INR |
| DRCRK | H | S |
| RCNTR | blank | 0000110510 |
| PRCTR | 0000110100 | 0000110100 |
| SEGMENT | SEG_AUTO | SEG_AUTO |
| POPER | 005 | 005 |
| MWSKZ / KTOSL | - | G5 (illustrative) / blank |
| SGTXT | Canteen services Aug 2025 | Canteen services Aug 2025 |

BSET (tax group 01, belongs to line 002): KSCHL `JICG` HWBAS 100000.00 HWSTE 2500.00 KTOSL `NVV`; KSCHL `JISG` HWBAS 100000.00 HWSTE 2500.00 KTOSL `NVV`.

### 13.2 Stage trace

| Stage | Result |
|---|---|
| Parse | Avro record from `sap.raw.gl.v1`, partition 7, offset 1048576; batch `BATCH-GL-202508151030-001` |
| Normalise | Dates -> `2025-08-15`, `2025-08-12`; RACCT -> `21100000`, `52040000`; RCNTR -> `110510`; PRCTR -> `110100`; amounts to Decimal |
| Validate | DQ-001..016 pass; DQ-023 sign checks pass |
| Enrich | tenant `TNT-MER-MC01`; coa_map: 21100000 LIABILITY, 52040000 EXPENSE; CC 110510 valid on 2025-08-15; PC 110100 known; GST lookup L-04: JICG -> cgst, JISG -> sgst, NVV -> not ITC eligible |
| Map | MAP-GL-001..024 applied |
| Aggregate | DQ-022: -105000.00 + 105000.00 = 0.00 OK; DQ-026: no deductible tax lines, deductible GST = 0 = tax-line total OK; GST 5000.00 recorded as non-deductible |
| Serialise | 2 records, Idempotency-Keys below, published to `finsight.ready.gl.v1` for tenant TNT-MER-MC01 |

Idempotency-Keys: line 001 `SHA-256('S4H|gl|MC01-2025-100004711-001|P')` = `90fb57b858bfaccf7031927607a3898b6d80521039b6d5bd5ac30b86ed7cd265`; line 002 = `01b95a9bb67986ca5ca198d78b70c0e9d9d41f8998a82d8cb0dcd8b8ef4b8d00`.

### 13.3 Transformed payload (records for DST-001; batch envelope per D2)

```json
[
  {
    "tenantId": "TNT-MER-MC01",
    "companyCode": "MC01",
    "documentId": "MC01-2025-100004711",
    "lineItemId": "MC01-2025-100004711-001",
    "documentType": "VENDOR_INVOICE",
    "isReversal": false,
    "isReversed": false,
    "reversedDocumentId": null,
    "postingDate": "2025-08-15",
    "documentDate": "2025-08-12",
    "fiscalYear": "FY2025-26",
    "fiscalPeriod": 5,
    "isSpecialPeriod": false,
    "adjustmentPeriod": null,
    "calendarYear": 2025,
    "calendarMonth": 8,
    "glAccount": "21100000",
    "accountClass": "LIABILITY",
    "debitCreditIndicator": "CREDIT",
    "isNegativePosting": false,
    "amountLC": -105000.00,
    "amountTC": -105000.00,
    "amountGC": -105000.00,
    "localCurrency": "INR",
    "transactionCurrency": "INR",
    "groupCurrency": "INR",
    "costCentre": null,
    "profitCentre": "110100",
    "segment": "SEG_AUTO",
    "tradingPartner": null,
    "taxComponent": null,
    "gst": null,
    "lineage": {
      "sapDocumentNumber": "0100004711",
      "companyCode": "MC01",
      "fiscalYear": "2025",
      "lineItem": "001",
      "extractionBatchId": "BATCH-GL-202508151030-001",
      "kafkaOffset": "sap.raw.gl.v1:7:1048576",
      "transformVersion": "1.0.0",
      "finsightRecordId": null
    }
  },
  {
    "tenantId": "TNT-MER-MC01",
    "companyCode": "MC01",
    "documentId": "MC01-2025-100004711",
    "lineItemId": "MC01-2025-100004711-002",
    "documentType": "VENDOR_INVOICE",
    "isReversal": false,
    "isReversed": false,
    "reversedDocumentId": null,
    "postingDate": "2025-08-15",
    "documentDate": "2025-08-12",
    "fiscalYear": "FY2025-26",
    "fiscalPeriod": 5,
    "isSpecialPeriod": false,
    "adjustmentPeriod": null,
    "calendarYear": 2025,
    "calendarMonth": 8,
    "glAccount": "52040000",
    "accountClass": "EXPENSE",
    "debitCreditIndicator": "DEBIT",
    "isNegativePosting": false,
    "amountLC": 105000.00,
    "amountTC": 105000.00,
    "amountGC": 105000.00,
    "localCurrency": "INR",
    "transactionCurrency": "INR",
    "groupCurrency": "INR",
    "costCentre": "110510",
    "profitCentre": "110100",
    "segment": "SEG_AUTO",
    "tradingPartner": null,
    "taxComponent": null,
    "gst": {
      "taxCode": "G5",
      "taxableValue": 100000.00,
      "cgst": 2500.00,
      "sgst": 2500.00,
      "igst": 0.00,
      "utgst": 0.00,
      "cess": 0.00,
      "isItcEligible": false
    },
    "lineage": {
      "sapDocumentNumber": "0100004711",
      "companyCode": "MC01",
      "fiscalYear": "2025",
      "lineItem": "002",
      "extractionBatchId": "BATCH-GL-202508151030-001",
      "kafkaOffset": "sap.raw.gl.v1:7:1048577",
      "transformVersion": "1.0.0",
      "finsightRecordId": null
    }
  }
]
```

Line 001 also produces a `payable` record (SRC-002 path) with `payableId = MC01-2025-100004711-001`, `vendorId = 300125`, `netDueDate` from payment terms and the same GST components. For a deductible intra-state invoice, SAP would post separate CGST and SGST input tax lines; those lines carry `taxComponent = "CGST"` / `"SGST"`, the base line carries the `gst` block with `isItcEligible = true`, and DQ-026 checks that the block equals the tax-line amounts.

## 14. Assumptions and open items

| ID | Item | Owner |
|---|---|---|
| OI-01 | Confirm custom CDS views (Z_C_JOURNALENTRYTAX, Z_C_COSTCENTERHIERFLAT, Z_C_PROFITCENTERHIERFLAT, Z_C_MATLEDGERPERIOD, Z_C_PURCHASEORDERHISTORY, Z_C_ASSETVALUATION, Z_C_CUSTOMERCREDIT, Z_C_BANKSTATEMENTITEM, Z_C_COBUDGETACTUAL) and transports | Priya Deshmukh |
| OI-02 | Confirm client values for tax keys/condition types (cess), KOSAR categories, depreciation keys and areas, FEBKO.EFART codes, segments (Lookups L-04..L-11) | Meridian finance/CO/tax |
| OI-03 | FinSight replace/upsert semantics for corrective replays | Marcus Wei |
| OI-04 | PAN and MSME fields: LFA1.J_1IPANNO / J_1ISSIST exposure via I_Supplier extension | Priya Deshmukh |
| A-01 | Group currency = INR, so amountGC = amountLC for all three company codes | - |

## 15. References

- Hohpe, G. and Woolf, B., *Enterprise Integration Patterns* (Content-Based Router, Claim Check, Wire Tap, Dead Letter Channel, Idempotent Receiver).
- SAP Help Portal: Universal Journal (ACDOCA), CDS view I_JournalEntryItem, ODP-based extraction of CDS views, exchange rate table TCURR and currency decimals TCURX, fiscal year variants, set-based hierarchies (SETNODE/SETLEAF), Material Ledger actual costing, S/4HANA Finance for India (GST).
- GSTN: GSTIN structure (state code, PAN, entity number, `Z`, check digit).
- Central Goods and Services Tax Act 2017, s.17(5) (blocked credits); MSMED Act 2006, s.15; Ind AS 108, 109, 115.
- Kleppmann, M., *Designing Data-Intensive Applications* (idempotence, schema evolution).
- Unicode Standard Annex #15 (normalisation forms).
