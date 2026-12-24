| Field | Value |
|---|---|
| Document ID | D2 |
| Title | API Specification Document - SAP S/4HANA Source and Zetheta FinSight Destination APIs |
| Version | v1.0 |
| Date | Project Day 5 |
| Author | Vinet Kakadea, Forward Deployed Engineer (Zetheta) |
| Status | Final for review |
| Project | 493560B - Custom API Integration between Meridian SAP S/4HANA and Zetheta FinSight |

# D2 - API Specification Document

## 1. Purpose and scope

This document specifies every API the integration uses between Meridian Manufacturing Ltd.'s SAP S/4HANA 2023 FPS02
(S4P, client 500, Pune DC) and Zetheta FinSight 4.2 (AWS ap-south-1):

* **12 source endpoints (SRC-001..SRC-012)**: SAP OData V2 services that the SAP Extraction Agent reads.
* **12 destination endpoints (DST-001..DST-012)**: FinSight REST v2 resources that the FinSight Loader writes.
* **Supporting endpoints**: SUP-01 token, SUP-02 batch status, SUP-03 record results, and the `BatchEvents` webhook callback.

The machine-readable contract is in the OpenAPI files. This document explains the design decisions behind them.
Architecture context is in D1 (`docs/D1_Integration_Architecture_v1.md`). The FinSight request field names, paths and
types follow the field mapping specification `mappings/MAP_All_Domains_v1.md` (annex to D3, 125 mappings), which is
the canonical source for target field names. Retry and DLQ behaviour per error code is in D4. Control totals returned by SUP-02 feed
reconciliation in D5.

### 1.1 Deliverable files

| File | Content |
|---|---|
| `api/API_SAP_Source.yaml` | OpenAPI 3.0.3, SRC-001..SRC-012, OData error model, `x-extraction` per endpoint |
| `api/API_FinSight_Destination.yaml` | OpenAPI 3.0.3, DST-001..DST-012 (DST-004 and DST-005 with batch POST + single PUT), SUP-01..SUP-03, `BatchEvents` callback, shared components |
| `api/.spectral.yaml` | Spectral ruleset (`spectral:oas` + 7 project rules) |
| `api/LINT_REPORT.md` | Lint run: 0 errors, 0 warnings; mapping-to-spec cross-check 100% |
| `api/postman/FDE-9B_Integration.postman_collection.json` | Postman v2.1 collection: Auth, SAP Source, FinSight Destination, FinSight Supporting; 30 requests, 61 saved responses |
| `api/postman/FDE-9B_Sandbox.postman_environment.json` | Sandbox environment (S4Q client 300, `TNT-MER-MC01-SBX`) |

## 2. Design principles applied

The brief's REST principles (A2.1) apply fully to the FinSight API. The SAP side is a set of OData V2 services that we
consume but do not design, so there the principles show up as rules for how we call those services.

| Principle (A2.1) | FinSight destination | SAP source |
|---|---|---|
| Resource-oriented URLs | Nouns only: `/journal-entries`, `/payables`, `/cost-centres/{costCentreId}`. Batch create uses the custom-method suffix `:batch` (Google API Design Guide, "custom methods"), so the URL still names a resource | OData entity sets (`FactsOfJournalEntryItem`, `AttrOfCostCenter`) |
| HTTP methods | `POST :batch` creates/upserts many records; `PUT` replaces one master-data record; `GET` reads batch status and results. No PATCH or DELETE: deletions are records with `changeType: DELETE` so they keep lineage | `GET` only (read-only technical user) |
| Status codes | 200, 201, 202, 400, 401, 403, 404, 409, 422, 429, 500, 503, 504, all with shared response components | 200, 400, 401, 403, 404, 500, 503 with the SAP Gateway error envelope |
| Pagination | Cursor-based on SUP-03 (`cursor`, `limit` max 500, `pagination.nextCursor`) | Server-driven `$skiptoken` paging, 50,000 rows per page |
| Versioning | Major version in path `/api/v2`; minor version in optional `X-API-Version` header | Gateway service version (`;v=0001`) |
| Idempotency | `Idempotency-Key` required on every POST/PUT; each record carries its own key as well | ODP repeat-delta: a failed run re-reads the same delta |
| Rate limiting | `X-RateLimit-Limit/Remaining/Reset` on every response, `Retry-After` on 429/503 | Client-side guard: 4 parallel requests per provider, 40-connection pool |

Other conventions:

* JSON property names are lowerCamelCase and are the target field names of the mapping specification
  (`mappings/MAP_All_Domains_v1.md`). Amounts, prices and quantities are **JSON numbers written from Python `Decimal`
  with a fixed scale** (`100000.00`; scale 2 for amounts, 3 for quantities, 6 for unit prices, 5 for rates; mapping
  rule CR-05). No binary floating point is used anywhere in the pipeline. Currency is ISO 4217, dates are ISO 8601
  (`YYYY-MM-DD`), timestamps are `date-time` (UTC, or IST with `+05:30` where the mapping says so).
* Every domain object carries `tenantId`, `companyCode` and a `lineage` block (mapping rules CR-01 and CR-02, baseline
  audit requirement). The tenant stays in the URL path as well. `tenantId` in the body is required and must equal the
  path `tenantId`; a mismatch rejects the call with `400 INVALID_REQUEST` (cross-tenant guard, TST-FNC-004).
* Every response echoes `X-Correlation-ID`.
* GST is a separate `gst` object on `journalEntry` (base line of each tax group: `taxCode`, `taxableValue`, `cgst`,
  `sgst`, `igst`, `utgst`, `cess`, `isItcEligible`), `payable` and `receivable` (`taxableValue`, `cgst`, `sgst`,
  `igst`, `utgst`, `cess`). Purchase order GST conditions travel in `purchaseOrder.pricingConditions[]`. GST amounts
  are never netted.
* Lists of enumerated codes (error codes, scopes, tenants) are closed `enum`s, so consumers can rely on them.

## 3. Endpoint catalogue

### 3.1 Source endpoints (SAP S/4HANA OData)

Base URL (PRD): `https://sapgw.meridian.local:44300/sap/opu/odata/sap`. QAS and DEV use `sapgw-qas` and `sapgw-dev`.
All SRC endpoints share these settings:

* Method `GET`.
* Authentication: X.509 client certificate for `INT_FINSIGHT`, with HTTP Basic as fallback.
* Page size 50,000 rows (`Prefer: odata.maxpagesize=50000`).
* At most 4 parallel requests per provider, inside the 40-connection pool.
* Kafka target topic `sap.raw.{slug}.v1`.

| ID | Path (service / entity set) | Purpose (SAP objects) | Method | Frequency / schedule (IST) | SAP session quota |
|---|---|---|---|---|---|
| SRC-001 | `/ZFI_GL_JOURNALENTRY_ODP_SRV/FactsOfJournalEntryItem` | GL line items (ACDOCA, BKPF, BSET) | ODP delta | 30 min, HH:00/HH:30 | 4 |
| SRC-002 | `/ZFI_AP_OPENITEM_ODP_SRV/FactsOfSupplierOpenItem` | Supplier items (BSIK/BSAK, LFA1, LFC1) | ODP delta | 30 min, HH:03/HH:33 | 4 |
| SRC-003 | `/ZFI_AR_OPENITEM_ODP_SRV/FactsOfCustomerOpenItem` | Customer items (BSID/BSAD, KNA1, KNC1) | ODP delta | 30 min, HH:06/HH:36 | 4 |
| SRC-004 | `/ZCO_COSTCENTER_ODP_SRV/AttrOfCostCenter` | Cost centres + texts + hierarchy (CSKS, CSKT, SETNODE/SETLEAF) | Delta, monthly full | Daily 05:00 run, step 2 (after SRC-005) + on demand | Tier 3 group: 4 OData + 4 RFC, sequential |
| SRC-005 | `/ZCO_PROFITCENTER_ODP_SRV/AttrOfProfitCenter` | Profit centres + texts (CEPC, CEPCT) | Delta, monthly full | Daily 05:00 run, step 1 + on demand | Tier 3 group |
| SRC-006 | `/ZCO_MATLEDGER_ODP_SRV/FactsOfMaterialLedgerValuation` | Material ledger (CKMLCR, CKMLHD, MBEW) | ODP delta | 30 min, HH:12/HH:42 | 2 |
| SRC-007 | `/ZMM_PURCHASEORDER_ODP_SRV/FactsOfPurchaseOrderItem` | PO items (EKKO, EKPO, EKET) | ODP delta | 30 min, HH:15/HH:45 | 2 |
| SRC-008 | `/ZSD_SALESORDER_ODP_SRV/FactsOfSalesOrderItem` | SO items (VBAK, VBAP, VBEP) | ODP delta | 30 min, HH:18/HH:48 | 2 |
| SRC-009 | `/ZFI_FIXEDASSET_ODP_SRV/FactsOfFixedAssetValue` | Assets (ANLA, ANLZ, ANLP, ANLC view) | ODP delta (daily) | Daily 05:00 run, step 3 + on demand | Tier 3 group |
| SRC-010 | `/ZFI_BANKSTATEMENT_ODP_SRV/FactsOfBankStatementItem` | Bank statements (FEBKO, FEBEP) via `Z_C_BANKSTATEMENTITEM` | ODP delta | 30 min, HH:09/HH:39 | 4 |
| SRC-011 | `/ZCO_BUDGETACTUAL_SRV/FactsOfCOBudgetActual` | Plan/actual (COSP, COSS) via `Z_C_COBUDGETACTUAL` | Full | Daily 05:00 run, step 4 + on demand | Tier 3 group |
| SRC-012 | `/ZMM_INVENTORY_ODP_SRV/FactsOfMaterialStock` | Stock (MARD/MATDOC, MBEW) | ODP delta | 30 min, HH:21/HH:51 | 2 |

The session quotas follow the SAP session budget in D1 section 13.4:

| Group | OData sessions | RFC sessions |
|---|---|---|
| GL | 4 | 0 |
| AP, AR, Bank (4 each) | 12 | 0 |
| ML, PO, SO, Inventory (2 each, staggered so at most 4 run at once) | 4 | 0 |
| Tier 3 (05:00 `tier3_daily` run, sequential: profit centres, cost centres, fixed assets, budget) | 4 | 4 |
| Reconciliation totals job, on-demand backfill | 4 | 0 |
| Hierarchy reads (JCo) / reserve | 0 | 8 |
| **Total** | **28** | **12** |

That keeps the total at the integration's hard limit of 40 out of SAP's 50 connections. The agent's global
semaphore counts OData and RFC sessions together.
All service names and CDS wrappers with a Z prefix are custom to Meridian. They are built on released views
(`I_JournalEntryItem`, `I_OperationalAcctgDocItem`, `I_CostCenter`, `I_ProfitCenter`, `I_PurchaseOrderItemAPI01`,
`I_SalesOrderItem`, `I_FixedAsset`, `I_MaterialStock`).

### 3.2 Destination endpoints (FinSight)

Base URL: `https://api.finsight.zetheta.com/api/v2/tenants/{tenantId}`. The tenant is `TNT-MER-MC01`, `TNT-MER-MC02` or
`TNT-MER-MC03`, with an `-SBX` suffix in non-prod. All DST endpoints share these settings:

* Authentication: OAuth 2.0 client credentials (bearer token).
* Rate limit: 600 requests/min per tenant, burst 50. The Loader uses at most 480 req/min per tenant for normal load
  plus 60 req/min reserved for retries (section 7.1).
* Batch size: up to 1,000 records or 5 MB per call.
* Load frequency follows the source endpoint. The Loader flushes a batch when it reaches 1,000 records, or 5 s after the last record of a delivery arrived.

| ID | Method | Path | Purpose | Scope | Source |
|---|---|---|---|---|---|
| DST-001 | POST | `/journal-entries:batch` | Journal entry lines | `finsight.gl.write` | SRC-001 |
| DST-002 | POST | `/payables:batch` | Supplier open/cleared items | `finsight.ap.write` | SRC-002 |
| DST-003 | POST | `/receivables:batch` | Customer open/cleared items | `finsight.ar.write` | SRC-003 |
| DST-004 | POST / PUT | `/cost-centres:batch`, `/cost-centres/{costCentreId}` | Cost centres + hierarchy (batch upsert; single upsert for corrections) | `finsight.masterdata.write` | SRC-004 |
| DST-005 | POST / PUT | `/profit-centres:batch`, `/profit-centres/{profitCentreId}` | Profit centres + hierarchy (batch upsert; single upsert for corrections and hierarchy re-publication) | `finsight.masterdata.write` | SRC-005 |
| DST-006 | POST | `/material-valuations:batch` | Material ledger valuations | `finsight.inventory.write` | SRC-006 |
| DST-007 | POST | `/purchase-orders:batch` | PO items | `finsight.procurement.write` | SRC-007 |
| DST-008 | POST | `/sales-orders:batch` | SO items | `finsight.sales.write` | SRC-008 |
| DST-009 | POST | `/fixed-assets:batch` | Asset period values | `finsight.assets.write` | SRC-009 |
| DST-010 | POST | `/bank-transactions:batch` | Bank statement lines | `finsight.treasury.write` | SRC-010 |
| DST-011 | POST | `/budget-actuals:batch` | Plan vs actual per period | `finsight.planning.write` | SRC-011 |
| DST-012 | POST | `/inventory-positions:batch` | Stock positions | `finsight.inventory.write` | SRC-012 |

The `operationId` values follow the pattern `dst001CreateJournalEntriesBatch` ... `dst012CreateInventoryPositionsBatch`.
The single upserts are `dst004UpsertCostCentre` and `dst005UpsertProfitCentre`. In both, the path ID and path tenant
must equal the ID and `tenantId` in the body.

### 3.3 Supporting endpoints

| ID | Method | URL | Purpose | Auth |
|---|---|---|---|---|
| SUP-01 | POST | `https://auth.finsight.zetheta.com/oauth2/token` | Access token (client credentials) and refresh | HTTP Basic (client ID/secret) |
| SUP-02 | GET | `/tenants/{tenantId}/batches/{batchId}` | Batch status, counts, control totals | `finsight.batches.read` |
| SUP-03 | GET | `/tenants/{tenantId}/batches/{batchId}/records` | Per-record outcome, FinSight record ID, error code; cursor pagination | `finsight.batches.read` |
| Callback | POST | `{callbackUrl}` = `https://int-gw.meridian-int.in/webhooks/finsight` | `batch.completed` / `batch.failed` events to the Ingestion Gateway | HMAC-SHA256 signature |

## 4. Authentication

### 4.1 SAP: X.509 client certificate (mutual TLS)

```mermaid
sequenceDiagram
    participant A as SAP Extraction Agent (Pune DC)
    participant V as Vault agent / keystore
    participant W as SAP Web Dispatcher
    participant G as SAP Gateway (S4P/500)
    A->>V: Load client cert CN=INT_FINSIGHT + private key
    A->>W: TLS 1.3 handshake, presents client certificate
    W->>W: Validate chain (Meridian internal CA), expiry, CRL
    W->>G: Forward request with certificate (SSL_CLIENT_CERT)
    G->>G: CERTRULE maps CN -> user INT_FINSIGHT (type System)
    G->>G: Authorisation check: S_SERVICE, S_RS_ODP_*, read-only objects
    G-->>A: 200 OData page (or 401/403 OData error)
```

* OpenAPI 3.0.3 has no `mutualTLS` security scheme type (that type only exists from OpenAPI 3.1). The spec therefore
  describes the certificate in the top-level `x-transport-security` extension and models it as the empty security
  requirement `{}`, meaning the caller is authenticated at the TLS layer. `sapBasicAuth` (HTTP Basic over TLS 1.3) is
  the documented fallback and is switched on only through a change request.
* Certificate validity is 1 year. It is renewed 30 days before expiry, and both certificates stay mapped during the overlap.
  The private key never leaves Vault or the encrypted keystore on the two agent VMs.
* `INT_FINSIGHT` is read-only. It has no dialog logon and only the OData services in section 3.1 in `S_SERVICE`.

### 4.2 FinSight: OAuth 2.0 client credentials with refresh at 80% TTL

```mermaid
sequenceDiagram
    participant L as FinSight Loader (EKS)
    participant S as AWS Secrets Manager
    participant T as auth.finsight.zetheta.com (SUP-01)
    participant F as api.finsight.zetheta.com
    L->>S: Read client_id / client_secret (per tenant)
    L->>T: POST /oauth2/token grant_type=client_credentials, scope=...
    T-->>L: access_token (3600 s), refresh_token (24 h)
    loop Every call
        L->>F: POST /tenants/TNT-MER-MC01/journal-entries:batch (Bearer)
        F-->>L: 202 + X-RateLimit-*
    end
    Note over L: At 80% of TTL (2,880 s) refresh in the background
    L->>T: POST /oauth2/token grant_type=refresh_token
    T-->>L: new access_token (+ rotated refresh_token)
    alt 401 TOKEN_EXPIRED (clock skew, early revoke)
        L->>T: refresh_token grant, then retry the call once
    else 401 INVALID_TOKEN
        L->>T: new client_credentials grant, alert security, no automatic retry of the call
    else refresh returns invalid_grant
        L->>T: new client_credentials grant
    end
```

* Token TTL is 3,600 s. A background refresh fires at 2,880 s, so in-flight calls never carry a token that expires
  mid-request. The refresh token TTL is 24 h. The Loader keeps one token per tenant client in memory only. Tokens are never logged.
* The token endpoint uses its own server (`https://auth.finsight.zetheta.com`), which the spec declares as a path-level `servers` override.

### 4.3 Scopes

| Scope | Endpoints |
|---|---|
| `finsight.gl.write` | DST-001 |
| `finsight.ap.write` | DST-002 |
| `finsight.ar.write` | DST-003 |
| `finsight.masterdata.write` | DST-004, DST-005 |
| `finsight.inventory.write` | DST-006, DST-012 |
| `finsight.procurement.write` | DST-007 |
| `finsight.sales.write` | DST-008 |
| `finsight.assets.write` | DST-009 |
| `finsight.treasury.write` | DST-010 |
| `finsight.planning.write` | DST-011 |
| `finsight.batches.read` | SUP-02, SUP-03 |

Every operation declares its own scope (Spectral rule `fde-finsight-operation-scopes`). In production each Loader
domain worker asks only for its domain scope plus `finsight.batches.read`, so a token leaked from the GL worker cannot
write payables.

## 5. Pagination and delta strategy

### 5.1 SAP ODP delta

1. **Initialisation** (once per provider and per company-code filter). The agent calls
   `GET .../FactsOfJournalEntryItem?sap-client=500&$filter=RBUKRS eq 'MC01' and RLDNR eq '0L'` with
   `Prefer: odata.track-changes, odata.maxpagesize=50000`. SAP creates the ODP subscription and returns the full image
   page by page. Each page carries `__next`, with a `$skiptoken`. The last page carries `__delta`, which holds `!deltatoken='D...'`.
2. **Delta runs** every 30 minutes, staggered as in section 3.1. The agent calls `GET ...?!deltatoken='D20250415050000_000018734'`
   without `$filter`, because the filter is fixed by the subscription. Pages are followed through `__next` the same way.
   Records carry `ODQ_CHANGEMODE` (C/U/D) and `ODQ_ENTITYCNTR`.
3. **Commit rule.** The new token from the last page is written to `integration_control.delta_token` only after every
   page has been acknowledged by Kafka (`acks=all`). If a run fails, the same token is used again. ODP then repeats the
   same delta, and the duplicates are absorbed by the idempotency keys (section 6).
4. **Recovery.** An invalid or expired token returns `400 ODQ/046` (class CLS-PRM-02). Recovery follows the runbook
   (D8): delete the subscription in ODQMON, re-initialise, and let FinSight deduplicate the re-sent records.
5. **Full loads** (SRC-011 daily, SRC-004/005 monthly) use `$inlinecount=allpages`. The returned `__count` becomes the
   source control count for reconciliation (D5).
6. **No extraction** during 01:00-04:30 IST or SAP maintenance (2nd/4th Saturday 22:00-06:00). Catch-up starts at 04:45.
   Each endpoint documents its windows in `x-extraction.blackoutWindows`.

Date fields arrive as `YYYYMMDD` strings (the CDS wrapper casts DATS to CHAR 8). This avoids OData V2 `/Date()/`
epoch values and time-zone shifts, and matches the transformation in Appendix C (MAP-GL-002/003).

### 5.2 FinSight cursor pagination

Only SUP-03 returns lists. It uses an opaque `cursor` and `limit` (default 100, max 500). The response has
`pagination: {limit, hasMore, nextCursor}`. Cursors are stable while records are added, unlike offsets, so the Loader
can page through 1,000 results of a large batch without skipping or repeating any.

## 6. Idempotency design

| Level | Key | Where |
|---|---|---|
| Record | `SHA-256("S4H|{domain}|{businessKey}|{changeSeq}")` (hex) | `records[].idempotencyKey` |
| Batch call | `SHA-256("S4H|{domain}|{batchId}|" + SHA-256(record keys joined by "|"))` | `Idempotency-Key` header |
| Single PUT | Record key | `Idempotency-Key` header |

The batch key uses the same baseline formula: `businessKey` is the batch ID and `changeSeq` is a manifest hash of
the records. Changing any record therefore changes the batch key.

* **domain** is one of the baseline slugs: `gl`, `ap`, `ar`, `costcentre`, `profitcentre`, `matledger`, `po`, `so`,
  `fixedasset`, `bank`, `budget`, `inventory`.
* **businessKey** is the record's business key as listed in section 12, for example the GL line key
  `journalEntry.lineItemId` = `MC01-2025-100000123-002` (`{BUKRS}-{GJAHR}-{LTRIM(BELNR,'0')}-{BUZEI}`, MAP-GL-013).
* **changeSeq** depends on the extraction method:
  * ODP delta domains: the delta token of the ODP request that delivered the change, for example
    `D20250415053000_000018735`. A CDS change-data-capture delta returns one image per key per request, so the
    key is unique per change.
  * Full-load domains (SRC-011, monthly full of SRC-004/005): the first 16 hex characters of the SHA-256 of the
    canonical transformed record without its `lineage` block (lineage changes with every extraction batch). An
    unchanged master record therefore produces the same key every day, and FinSight counts it as `UNCHANGED`
    without rewriting it.
* **Example** (DST-001 line 001): `SHA-256("S4H|gl|MC01-2025-100000123-001|D20250415053000_000018735")` =
  `5182bee4...c810b`. The Postman pre-request script computes the batch key the same way. For the example body it
  gives `7b658369...3d23`, the value printed in the spec.

**Server behaviour (FinSight).** FinSight keeps keys for 72 h.

* Same `Idempotency-Key` and same body: the original `202` is returned again with `Idempotent-Replayed: true`.
* Same key with a different body: `409 DUPLICATE_ENTRY`.
* A record key already processed: the record is counted as `UNCHANGED`.

**Client behaviour (Loader).** We keep keys for 7 days in `integration_control.idempotency_key`, because 7 days covers
Kafka retention and a replay after a long outage.

* Before sending, the Loader drops records whose key FinSight confirmed in the last 7 days.
* After a `504` or a network timeout, the Loader calls SUP-02 before retrying, because the batch may already have been accepted.
* For `409 DUPLICATE_ENTRY` the Loader compares payload hashes. An identical payload counts as success. A different
  payload raises an alert (D4).

## 7. Rate limiting and throttling

### 7.1 FinSight limits and our client-side guard

| Item | Value |
|---|---|
| FinSight limit | 600 requests/min per tenant, burst 50 |
| Loader quotas (per tenant, D1 section 11.6) | gl 120, ap 60, ar 60, bank 40, the other 8 domains 25 each: 480 requests/min in total for normal load (80% of the limit). Retries have a separate 60 req/min budget (D4 section 4.4), so at most 540 of 600 are used; the remaining 60 req/min headroom covers token calls and other Zetheta clients. Each Loader pod gets its domain quota divided by the replica count. Spec extension: `x-loader-rate-quota` on each DST operation (`requestsPerMinutePerTenant` for the domain, `normalLoadTotalPerTenant` 480, `retryReservePerTenant` 60, `loaderMaxPerTenant` 540, `headroomPerTenant` 60) |
| Max in-flight batch calls per tenant | 8 |
| Retry budget | 60 req/min per tenant (10% of the 600 limit), sliding 60 s window, across all domain workers (D4 section 4.4) |
| Reaction to headers | On 429 the local rate halves for 60 s and the Loader waits `Retry-After`; without the header it backs off `min(300, random(2, 2 * 2^attempt))` s. If `X-RateLimit-Remaining` drops below 60 (10%), new batches wait until `X-RateLimit-Reset` |

### 7.2 Peak volume arithmetic

Baseline volumes: 70K transactions/day on average, 350K/day at peak (5x festival spike), and 700K/day design capacity
(10x). The table works through the 10x design case. As a safety factor it also assumes all volume lands on one tenant,
even though MC01 actually holds about 3 of the 7 plants.

| Step | Calculation | Result |
|---|---|---|
| Records per day (design) | 700,000 | 700,000 |
| Batches per day at 1,000 records | 700,000 / 1,000 | 700 calls/day |
| + partial batches (at most 1 per domain per delta cycle) | 8 delta domains x 48 cycles | +384 calls/day, so at most 1,084 calls/day |
| Business-hours share | 80% of volume in 09:00-19:00 (600 min): 560 calls / 600 min | ~0.9 calls/min average |
| Worst 30-minute delta cycle (month-end; assume 10% of a design day in one cycle, all GL) | 70,000 records = 70 calls, within the 120/min GL quota | 70 calls/min (normal quota) |
| + retries (assume 10% of calls fail transiently) | 7 retries from the separate 60/min retry reserve | 7 of 60 retry req/min |
| + status polls (1 per open batch per minute) | 5 SUP-02 polls, inside the 60/min headroom | ~82 requests/min in total, far below 540 |
| Same cycle if each transaction expands to 3 GL lines | 210 calls at the 120/min GL quota; 21 retries from the 60/min reserve; 5 status polls | normal load drains in 210 / 120 = 1.75 min (about 2 minutes); retries add no delay because they have their own budget |
| Catch-up after 01:00-04:45 SAP blackout (assume 15% of the day queued, spread over domains) | 105,000 records = 105 calls | 105 / 480 = 0.2 min, under 1 minute within the 480/min normal total |
| Catch-up after FinSight maintenance (1st Sunday 02:00-06:00, 4 h at design rate) | 700,000 x 4/24 = 116,667 records = 117 calls | 117 / 480 = 0.25 min, under 1 minute within the 480/min normal total |

FinSight never sees more than 540 requests/min from one tenant's Loader (480 normal + 60 retries), because the quotas
cap both, and the worst realistic case (210 GL load calls) drains in about 2 minutes. That is well inside the 45-minute
Tier 1 freshness SLA.
The average business-hour minute uses less than 1% of the limit. The 1,000-record cap binds before the 5 MB cap: a GL
record is about 1.6 KB of compact JSON, so 1,000 records come to about 1.54 MB uncompressed (about 0.2-0.3 MB with gzip
on real data). The Loader still splits any batch that would exceed 4.5 MB, which leaves a 10% margin under the 5 MB limit.

### 7.3 SAP side limits

| Constraint | How the specs enforce it |
|---|---|
| ODP delta at most once per 30 min per provider | 8 delta providers x 2 polls/hour = 16 delta requests/hour (plus `$skiptoken` follow-ups), staggered GL :00, AP :03, AR :06, Bank :09, ML :12, PO :15, SO :18, Inventory :21 (D1) |
| Max 50 RFC connections | Hard limit 40 (28 OData + 12 RFC sessions); budget in `x-extraction-limits.sapSessionBudget` |
| Max 4 parallel requests per provider | `x-extraction.maxParallelRequests` (2-4 per endpoint) |
| Bandwidth no more than 25% of 450 Mbps in business hours | Agent capped at 100 Mbps 09:00-19:00 Mon-Sat (300 Mbps otherwise); gzip. A 50,000-row GL page (about 60 MB JSON, about 8 MB gzip) takes under 1 s at 100 Mbps |
| Timeouts | 5 s connect, 60 s read per package |

## 8. Webhook / callback specification

OpenAPI 3.0 has no top-level `webhooks` object (it was added in 3.1). The spec therefore models the event as a
**callback** (`components.callbacks.BatchEvents`) attached to every batch POST. The callback URL is taken from the
request body: `{$request.body#/callbackUrl}`.

| Item | Specification |
|---|---|
| Target | `https://int-gw.meridian-int.in/webhooks/finsight` (Ingestion Gateway route `/webhooks/finsight`; public hostname is an assumption, fronted by AWS WAF with FinSight IP allow-list) |
| Events | `batch.completed` (status `COMPLETED` or `COMPLETED_WITH_ERRORS`), `batch.failed` |
| Payload | `WebhookEvent`: eventId, eventType, occurredAt, tenantId, batchId, finsightBatchId, domain, status, counts, controlTotals, statusUrl, correlationId |
| Signature | `X-FinSight-Signature: sha256=<HMAC-SHA256(secret, "{X-FinSight-Timestamp}.{raw body}")>`; reject if the timestamp is older than 5 min (replay protection) or the eventId was already seen |
| Our response | `204` within 2 s after persisting the event; processing is asynchronous |
| FinSight retries | On non-2xx (assumed schedule 1 min, 5 min, 30 min, 2 h, 6 h) |
| Fallback | No event within 10 min of the 202: Loader polls SUP-02 every 60 s, then reads rejected records through SUP-03 |

## 9. Error response model

### 9.1 FinSight `ErrorResponse`

```json
{
  "error": {
    "code": "REFERENTIAL_INTEGRITY",
    "httpStatus": 422,
    "message": "glAccount 610200 is not in the tenant chart of accounts.",
    "retryable": false,
    "correlationId": "3f0c9a52-7d1e-4b8a-9a43-2c6b1f0e8d71",
    "batchId": "BATCH-GL-202504151034-001",
    "timestamp": "2025-04-15T05:04:51Z",
    "details": [{"recordIndex": 0, "businessKey": "MC01-2025-100000123-002",
                 "field": "records[0].journalEntry.glAccount", "issue": "unknown account",
                 "rule": "COA-EXISTS", "rejectedValue": "610200"}],
    "documentationUrl": "https://docs.finsight.zetheta.com/errors/referential-integrity"
  }
}
```

`error.code` is the `ErrorCode` enum, which contains exactly the 16 Appendix B codes. Errors that affect the whole
call come back synchronously (4xx/5xx on the POST). Errors on individual records come back asynchronously in SUP-03,
with the same codes in `errorCode`.

### 9.2 Appendix B codes: handling and error class

| HTTP | Code | Error class (D4) | Loader action |
|---|---|---|---|
| 400 | INVALID_REQUEST | CLS-PRM-02 | Log validation details, DLQ, no retry. Also returned when a record's `tenantId` differs from the path `tenantId` (the Loader checks this before sending, D3 s.8) |
| 400 | INVALID_DATE_FORMAT | CLS-DQ-01 | Re-format the date to ISO 8601 and retry once, then DLQ |
| 400 | INVALID_CURRENCY_CODE | CLS-DQ-01 | Apply the currency mapping table if the code is known, else DLQ |
| 401 | TOKEN_EXPIRED | CLS-PRM-01 | Refresh token (refresh_token grant), retry once |
| 401 | INVALID_TOKEN | CLS-PRM-01 | New client_credentials grant, alert security, no automatic retry |
| 403 | INSUFFICIENT_SCOPE | CLS-PRM-01 | Alert platform admin (Marcus Wei), no retry |
| 403 | TENANT_LOCKED | CLS-PRM-03 | Pause the tenant's pipeline (Kafka retains data), alert project manager, no retry |
| 404 | RESOURCE_NOT_FOUND | CLS-DQ-02 | Check master data sync, route to business exception queue |
| 409 | DUPLICATE_ENTRY | CLS-DQ-02 (ERR-LOAD-004 in D4) | Compare payload SHA-256: identical = skip and mark loaded (idempotent); different = DLQ with reason `DUPLICATE_DIFFERENT_PAYLOAD` and alert |
| 409 | CONCURRENT_MODIFICATION | CLS-TRN-04 | Retry after 5 s with optimistic locking (If-Match/ETag on PUT) |
| 422 | BUSINESS_RULE_VIOLATION | CLS-DQ-01 | Log rule name and full context, business exception queue |
| 422 | REFERENTIAL_INTEGRITY | CLS-DQ-02 | Trigger master-data sync (DST-004/005), park the record, replay after sync |
| 429 | RATE_LIMITED | CLS-TRN-02 | Honour Retry-After, else exponential backoff with jitter |
| 500 | INTERNAL_ERROR | CLS-SYS-01 | Backoff base 2 s, max 3 attempts, then DLQ |
| 503 | SERVICE_UNAVAILABLE | CLS-TRN-03 | Linear 60 s x 5, then open the circuit |
| 504 | GATEWAY_TIMEOUT | CLS-TRN-03 | Check SUP-02; retry once after 30 s, then DLQ with timeout flag |

The Postman collection holds at least one saved response for each of the 16 codes.

### 9.3 SAP OData errors

| HTTP | Typical code | Meaning | Class |
|---|---|---|---|
| 400 | `/IWBEP/CM_MGW_RT/022`, `ODQ/046` | Bad `$filter`; delta token invalid or subscription terminated | CLS-PRM-02 |
| 401 | `/IWFND/CM_CONSUMER/101` | Certificate not mapped or Basic credentials wrong | CLS-PRM-01 |
| 403 | `/IWFND/CM_MGW/003` | Missing authorisation | CLS-PRM-01 |
| 404 | `/IWFND/MED/170` | Service not activated or wrong version | CLS-PRM-02 |
| 500 | `/IWBEP/CM_MGW_RT/004` | ABAP runtime error, enqueue lock | CLS-SYS-01 / CLS-TRN-04 |
| 503 | `ICM/503` | Maintenance or no free work process | CLS-TRN-03 |
| - | (socket timeout) | No response within 60 s per package | CLS-TRN-01 |

Each SAP error response includes `innererror.transactionid`. The agent logs it next to `correlation_id`, so Basis
(Priya Deshmukh) can find the entry in `/IWFND/ERROR_LOG`.

## 10. Versioning and schema evolution

| Topic | Policy |
|---|---|
| FinSight major version | URL path `/api/v2`. A breaking change (removed field, new required field, changed type or meaning) requires `/api/v3`. v2 and v3 run in parallel for at least 6 months |
| FinSight minor version | Optional `X-API-Version: 2.n` header (A2.1). Without it, FinSight serves the latest 2.x, which is additive only (new optional fields, new enum values announced 30 days ahead) |
| Deprecation | FinSight signals with `Deprecation` and `Sunset` response headers. The Loader logs them and raises a P3 ticket |
| SAP services | Gateway service version (`0001`). Breaking CDS changes ship as a new service version, for example `ZFI_GL_JOURNALENTRY_ODP_SRV;v=0002`. The old version stays active until the agent is switched over by feature flag |
| Spec versions | `info.version` uses semantic versioning: source spec 1.0.0, destination spec 2.0.0 (follows the FinSight API major version). Each change lands as a Git commit with a lint run |
| Internal contract | Avro schemas in AWS Glue Schema Registry with BACKWARD compatibility. `lineage.transformVersion` records the transformation version that produced each record |
| Tolerant reader | The Loader and the agent ignore unknown response fields. The Transformation Engine fails closed on unknown required source fields (CLS-PRM-02) |

## 11. Example calls (curl)

**1. Obtain a token (SUP-01)**

```bash
curl -sS -X POST "https://auth.finsight.zetheta.com/oauth2/token" \
  -u "$FINSIGHT_CLIENT_ID:$FINSIGHT_CLIENT_SECRET" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  --data-urlencode "grant_type=client_credentials" \
  --data-urlencode "scope=finsight.gl.write finsight.batches.read"
```

**2. SAP GL delta read (SRC-001), certificate authentication**

```bash
curl -sS --cert int_finsight.crt --key int_finsight.key --cacert meridian-ca.pem \
  -H "Accept: application/json" -H "Accept-Encoding: gzip" --compressed \
  -H "X-Correlation-ID: 3f0c9a52-7d1e-4b8a-9a43-2c6b1f0e8d71" \
  "https://sapgw.meridian.local:44300/sap/opu/odata/sap/ZFI_GL_JOURNALENTRY_ODP_SRV/FactsOfJournalEntryItem?sap-client=500&\$format=json&!deltatoken='D20250415050000_000018734'"
```

**3. Load journal entry lines (DST-001)**

```bash
curl -sS -X POST "https://api.finsight.zetheta.com/api/v2/tenants/TNT-MER-MC01/journal-entries:batch" \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" -H "Content-Encoding: gzip" \
  -H "Idempotency-Key: 7b6583692a5184f9561fbf6b6a2790f0df47f9f0b6daa511954868d72a993d23" \
  -H "X-Correlation-ID: 3f0c9a52-7d1e-4b8a-9a43-2c6b1f0e8d71" \
  -H "X-Batch-ID: BATCH-GL-202504151034-001" \
  -H "X-Source-System: S4H-MER-PRD" \
  --data-binary @batch-gl-202504151034-001.json.gz
# -> 202 {"batchId":"BATCH-GL-202504151034-001","status":"ACCEPTED","statusUrl":".../batches/BATCH-GL-202504151034-001",...}
```

The body of call 3 is the `glBatch` example in the spec: a complete, balanced FB60 supplier invoice with 5 lines.
The lines are a supplier credit of -116,000, a service expense of 100,000, CGST of 9,000, SGST of 9,000 and TDS of -2,000.
Each record is `{idempotencyKey, changeType, journalEntry}`; `journalEntry` carries `tenantId` (`TNT-MER-MC01`, equal
to the path), `companyCode`, `lineItemId` and its `lineage` block. The `gst` block (taxCode G1, taxableValue 100,000,
CGST 9,000, SGST 9,000, isItcEligible true) sits on the base line 002; the tax lines 003 and 004 carry
`taxComponent` `CGST` and `SGST`, and the other lines have `gst: null`. Record (base line 002, lineage extras omitted):

```json
{
  "idempotencyKey": "fce846fa583ea560592eeb1631ffd4ea6a5b5fd0313ddd306f18fc74a7a665d9",
  "changeType": "UPSERT",
  "journalEntry": {
    "tenantId": "TNT-MER-MC01", "companyCode": "MC01",
    "documentId": "MC01-2025-100000123", "lineItemId": "MC01-2025-100000123-002",
    "postingDate": "2025-04-15", "documentDate": "2025-04-12",
    "fiscalYear": "FY2025-26", "fiscalPeriod": 1, "isSpecialPeriod": false, "adjustmentPeriod": null,
    "calendarYear": 2025, "calendarMonth": 4,
    "documentType": "VENDOR_INVOICE", "isReversal": false, "isReversed": false, "reversedDocumentId": null,
    "glAccount": "610200", "accountClass": "EXPENSE", "debitCreditIndicator": "DEBIT", "isNegativePosting": false,
    "amountLC": 100000.00, "amountTC": 100000.00, "amountGC": 100000.00,
    "localCurrency": "INR", "transactionCurrency": "INR", "groupCurrency": "INR",
    "costCentre": "110100", "profitCentre": "101000", "segment": "SEG_AUTO", "tradingPartner": null, "taxComponent": null,
    "gst": {"taxCode": "G1", "taxableValue": 100000.00, "cgst": 9000.00, "sgst": 9000.00, "igst": 0.00,
            "utgst": 0.00, "cess": 0.00, "isItcEligible": true},
    "lineage": {"sapDocumentNumber": "0100000123", "companyCode": "MC01", "fiscalYear": "2025", "lineItem": "002",
                "extractionBatchId": "BATCH-GL-202504151030-001", "kafkaOffset": "sap.raw.gl.v1:7:1843221",
                "transformVersion": "1.0.0", "finsightRecordId": null}
  }
}
```

**4. Upsert one profit centre (DST-005 PUT)**

```bash
curl -sS -X PUT "https://api.finsight.zetheta.com/api/v2/tenants/TNT-MER-MC01/profit-centres/101000" \
  -H "Authorization: Bearer $ACCESS_TOKEN" -H "Content-Type: application/json" \
  -H "Idempotency-Key: 43763c8fdedd69d2f27390fa6ae00c8a6abfa388e992d6ace509be0ae2374338" \
  -H "X-Correlation-ID: 3f0c9a52-7d1e-4b8a-9a43-2c6b1f0e8d71" \
  -H "X-Batch-ID: BATCH-PC-202504151200-001" -H "X-Source-System: S4H-MER-PRD" \
  -d '{"idempotencyKey":"43763c8fdedd69d2f27390fa6ae00c8a6abfa388e992d6ace509be0ae2374338","changeType":"UPSERT",
       "profitCentre":{"tenantId":"TNT-MER-MC01","companyCode":"MC01","profitCentreId":"101000","name":"Pune Gearbox",
         "description":"Pune plant - automotive gearbox business","validFrom":"2025-04-01","validTo":"9999-12-31",
         "segment":"SEG_AUTO",
         "hierarchy":{"level1":"MCCA","level2":"MCCA_MC01","level3":"MC01_AUTO","level4":"MC01_AUTO","level5":"MC01_AUTO",
                      "level6":"MC01_AUTO","level7":"MC01_AUTO","path":"MCCA/MCCA_MC01/MC01_AUTO","depth":3,"isOrphan":false,
                      "version":"9c3b1cb84cabd3414553a93cdfae917f7a4cae737abc069f4816443b1ef6d7db"},
         "companyCodes":["MC01"],"responsiblePerson":"Ananya Iyer","isLocked":false,
         "lineage":{"sapDocumentNumber":"0000101000","companyCode":"MC01","fiscalYear":null,"lineItem":null,
                    "extractionBatchId":"BATCH-PC-202504150500-001","kafkaOffset":"sap.raw.profitcentre.v1:3:11873",
                    "transformVersion":"1.0.0","finsightRecordId":null}}}'
# -> 201 {"id":"101000","tenantId":"TNT-MER-MC01","outcome":"CREATED","version":1,...} or 200 (updated / unchanged)
```

The Idempotency-Key of a single PUT is the record key: `SHA-256("S4H|profitcentre|MCCA-101000-9999-12-31|{changeSeq}")`,
where changeSeq is the 16-hex hash of the record without lineage (full-load rule, section 6). A body whose
`profitCentre.profitCentreId` differs from the path, or whose `tenantId` differs from the path tenant, returns
`400 INVALID_REQUEST`.

## 12. Target field names per DST endpoint (from the mapping specification)

The field names, paths and types below are the target fields of `mappings/MAP_All_Domains_v1.md` (canonical; 125 mappings MAP-GL-001 .. MAP-INV-004 plus the common rules CR-01 and CR-02). Every batch record has the form `{idempotencyKey, changeType (UPSERT|DELETE), <object>: {tenantId, companyCode, ..., lineage: {...}}}`; the single PUT for cost and profit centres takes one such record. In the lists, `*` marks a required field and (nullable) a field that may be `null`. The mapping-to-spec cross-check (method and result in `api/LINT_REPORT.md`) confirms that every mapped target path exists in the schema with a compatible type.

Common to every object:

* **`tenantId`\*** = tenant_map(companyCode) (CR-01). It must equal the `tenantId` path parameter; a mismatch returns `400 INVALID_REQUEST` (spec example `INVALID_REQUEST_TENANT_MISMATCH`). **`companyCode`\*** (MC01..MC03).
* **`lineage`\*** (`Lineage`, CR-02): sapDocumentNumber\*, companyCode\*, fiscalYear\*, lineItem\*, extractionBatchId\*, kafkaOffset\*, transformVersion\*, finsightRecordId\*, sourceEndpoint, sourceObject, extractedAt. `fiscalYear`, `lineItem` and `finsightRecordId` are nullable. `kafkaOffset` is the raw message position `{topic}:{partition}:{offset}` (e.g. `sap.raw.gl.v1:7:1843220`); `finsightRecordId` is `null` in requests and is filled from SUP-03 in the audit store. `sourceEndpoint`, `sourceObject` and `extractedAt` are optional extras that no mapping row populates.
* **`gst`** on `journalEntry` (`JournalEntryGst`, nullable, base line of each tax group): taxCode\*, taxableValue\*, cgst\*, sgst\*, igst\*, utgst\*, cess\*, isItcEligible\*. On `payable` and `receivable` (`GstAmounts`, nullable): taxableValue\*, cgst\*, sgst\*, igst\*, utgst\*, cess\*.
* **`hierarchy`** on `costCentre` and `profitCentre` (`Hierarchy`, D3 s.6): level1\*, level2\*, level3\*, level4\*, level5\*, level6\*, level7\*, path\*, depth\*, isOrphan, version. Ragged branches are filled down, so all seven levels are populated. `version` is optional and `isOrphan` is optional (populated by MAP-CC-009; the profit centre row MAP-PC-005 does not list it).
* Amounts (`...LC`, `...TC`, `amount`, balances), quantities (`...Qty`), unit prices (`...PerUnit`, `periodicUnitPrice`, `unitValueLC`), rates and percentages are JSON numbers with fixed scale (CR-05).

| ID | Object | Fields (besides tenantId, companyCode, lineage) |
|---|---|---|
| DST-001 | `journalEntry` | documentId\*, lineItemId\*, postingDate\*, documentDate\*, fiscalYear\*, fiscalPeriod\*, isSpecialPeriod\*, adjustmentPeriod\* (nullable), calendarYear\*, calendarMonth\*, documentType\*, isReversal\*, isReversed, reversedDocumentId (nullable), glAccount\*, accountClass\*, debitCreditIndicator\*, isNegativePosting\*, amountLC\*, amountTC\*, amountGC\*, localCurrency\*, transactionCurrency\*, groupCurrency\*, costCentre (nullable), profitCentre (nullable), segment (nullable), tradingPartner (nullable), taxComponent (nullable), gst (`JournalEntryGst`) |
| DST-002 | `payable` | payableId\*, vendorId\*, vendorName\*, vendorGstin (nullable), gstinStatus\*, vendorPan (nullable), vendorStateCode (nullable), vendorCountry\*, postingDate\*, documentDate\*, netDueDate\*, paymentTerms (nullable), daysPastDue (nullable), ageingBucket (nullable), asOfDate\*, amountLC\*, debitCreditIndicator\*, localCurrency\*, amountTC\*, transactionCurrency\*, exchangeRate, gst (`GstAmounts`), clearingStatus\*, clearingDate (nullable), clearingDocumentId (nullable), paymentBlock\*, paymentBlockReason (nullable), vendorMsmeCategory\*, reconciliationAccount\* |
| DST-003 | `receivable` | receivableId\*, customerId\*, customerName\*, customerGstin (nullable), postingDate\*, documentDate\*, netDueDate\*, paymentTerms (nullable), daysPastDue (nullable), ageingBucket (nullable), asOfDate\*, amountLC\*, debitCreditIndicator\*, localCurrency\*, amountTC\*, transactionCurrency\*, dunningLevel\*, lastDunningDate (nullable), dunningBlock\*, creditLimit (nullable), creditSegment (nullable), fx {isStaleRate\*}, creditExposure\*, creditUtilisationPct (nullable), clearingStatus\*, clearingDate (nullable), clearingDocumentId (nullable), billingDocumentId (nullable), salesOrderId (nullable), gst (`GstAmounts`) |
| DST-004 | `costCentre` | costCentreId\*, controllingArea\*, name\*, description (nullable), validFrom\*, validTo\*, profitCentre (nullable), category\*, responsiblePerson (nullable), plant (nullable), hierarchy\* (`Hierarchy`), isActualPostingBlocked\*, isPlanPostingBlocked\* |
| DST-005 | `profitCentre` | profitCentreId\*, name\*, description (nullable), validFrom\*, validTo\*, segment\*, hierarchy\* (`Hierarchy`), companyCodes[]\*, responsiblePerson (nullable), isLocked\* |
| DST-006 | `materialValuation` | valuationId\*, materialId\*, plant\*, priceControl\*, standardPricePerUnit\*, movingAveragePricePerUnit\*, periodicUnitPrice (nullable), priceDifferenceLC\*, exchangeRateDifferenceLC\*, priceDifferenceToInventoryLC\*, priceDifferenceToConsumptionLC\*, totalStockQty\*, totalStockValueLC\*, baseUnit\*, fiscalYear\*, fiscalPeriod\*, calendarYear\*, calendarMonth\* |
| DST-007 | `purchaseOrder` | purchaseOrderId\*, purchaseOrderItemId\*, vendorId\*, orderType\*, purchasingOrg\*, purchasingGroup\*, orderDate\*, materialId (nullable), itemText (nullable), plant (nullable), accountAssignment (nullable), orderedQty\*, unit\*, netPricePerUnit\*, netValueTC\*, transactionCurrency\*, netValueLC\*, fx\* {rate\*, rateDate\*, isStaleRate\*}, pricingConditions[]\* {conditionType\*, rate\*, valueTC\*, currency\*}, deliveryDate (nullable), openQty\*, grQty\*, grValueLC\*, irQty\*, irValueLC\*, grIrBalanceLC\*, grIrStatus\*, itemStatus\* |
| DST-008 | `salesOrder` | salesOrderId\*, salesOrderItemId\*, customerId\*, orderType\*, salesArea\*, materialId\*, itemText (nullable), orderedQty\*, unit\*, plant\*, netValueTC\*, transactionCurrency\*, netValueLC\*, fx\* {rate\*, rateDate\*, isStaleRate\*}, confirmedDeliveryDate (nullable), confirmedQty\*, revenueRecognitionStage\*, createdAt\*, profitCentre (nullable) |
| DST-009 | `fixedAsset` | assetId\*, assetClass\*, description\*, capitalisationDate (nullable), deactivationDate (nullable), status\*, depreciationMethod\*, depreciationArea\*, depreciationKey\*, usefulLifeMonths\*, acquisitionValueLC\*, accumulatedDepreciationLC\*, netBookValueLC\*, periodDepreciationLC\*, fiscalYear\*, fiscalPeriod\*, costCentre (nullable), profitCentre (nullable), plant (nullable) |
| DST-010 | `bankTransaction` | bankTransactionId\*, houseBankId\*, bankAccountId\*, statementNumber\*, statementDate\*, accountCurrency\*, sourceFormat\*, amount\*, direction\*, transactionType\*, externalCode (nullable), valueDate\*, bookingDate\*, clearingStatus\*, glDocumentId (nullable), counterpartyName (nullable), reference (nullable), chequeNumber (nullable), narrative (nullable), statement\* {openingBalance\*, closingBalance\*} |
| DST-011 | `budgetActual` | budgetActualId\*, costCentre\*, costElement\*, fiscalYear, fiscalPeriod\*, isSpecialPeriod\*, adjustmentPeriod (nullable), calendarYear\*, calendarMonth\*, planAmountLC\*, actualAmountLC\*, planVersion\*, varianceLC\*, variancePct\* (nullable) |
| DST-012 | `inventoryPosition` | inventoryPositionId\*, materialId\*, plant\*, storageLocation\*, snapshotDate\*, unrestrictedQty\*, qualityInspectionQty\*, blockedQty\*, returnsQty\*, inTransferQty\*, unitValueLC\*, stockValueLC\*, baseUnit\*, materialType\* |

Fields kept in the request schemas although no mapping row populates them (all optional): `lineage.sourceEndpoint`, `lineage.sourceObject`, `lineage.extractedAt` (all objects); `hierarchy.version` (cost and profit centres, D3 s.6); `profitCentre.hierarchy.isOrphan` (same flattening algorithm as MAP-CC-009); `budgetActual.fiscalYear` and `budgetActual.adjustmentPeriod` (fiscal year label and special period 13-16, needed because `fiscalPeriod` alone is ambiguous; same rules as MAP-GL-015 and MAP-GL-011). The batch envelope (`batchId`, `sourceSystem`, `domain`, `recordCount`, `extractedAt`, `callbackUrl`) and the record wrapper (`idempotencyKey`, `changeType`) are protocol fields, not mapped data.

Business keys used in the idempotency formula:

| ID | Business key |
|---|---|
| DST-001 | `lineItemId` |
| DST-002 | `payableId` |
| DST-003 | `receivableId` |
| DST-004 | `{controllingArea}-{costCentreId}-{validTo}` |
| DST-005 | `MCCA-{profitCentreId}-{validTo}` |
| DST-006 | `valuationId` |
| DST-007 | `purchaseOrderItemId` |
| DST-008 | `salesOrderItemId` |
| DST-009 | `{assetId}-{depreciationArea}-{GJAHR}-{PERAF}` |
| DST-010 | `bankTransactionId` |
| DST-011 | `budgetActualId` |
| DST-012 | `inventoryPositionId` |

Shared conventions for the target fields:

* Fiscal fields follow the baseline V3 mapping: `fiscalYear` takes the form `"FY2025-26"`, and `fiscalPeriod` runs 1-12.
  SAP special periods 013-016 are sent as `fiscalPeriod` 12 with `isSpecialPeriod: true` and `adjustmentPeriod` 13-16.
* Identifiers lose their SAP leading zeros (`ALPHA_OUT`, CR-04). The raw SAP key stays in `lineage.sapDocumentNumber`.
* Business keys carry the company code where SAP numbers are only unique per company code (`MC01-4500012345`, `MC01-10004567`).

## 13. How to view and test the specifications

1. **Swagger Editor:** open https://editor.swagger.io, then *File > Import file*, and choose `api/API_SAP_Source.yaml`
   or `api/API_FinSight_Destination.yaml`. The right pane renders operations, schemas and examples. The fictional
   servers do not resolve, so use the editor for reading, not "Try it out".
2. **Stoplight Studio / VS Code:** the OpenAPI (42Crunch) or Spectral extensions use `api/.spectral.yaml` automatically.
3. **Redoc HTML:** `npx -y @redocly/cli build-docs api/API_FinSight_Destination.yaml -o finsight-api.html` (write the output outside the repository or add it to `.gitignore`).
4. **Postman:** import both files from `api/postman/` and select the environment *FDE-9B Sandbox*. Enter `clientSecret`
   and `sapPassword` as current values only, and add the SAP client certificate under *Settings > Certificates*.
   The collection pre-request script does three things before each call:
   * generates `X-Correlation-ID`;
   * computes `Idempotency-Key` from the body;
   * refreshes the FinSight token at 80% of its TTL.

## 14. Lint result

Spectral 6.17.1 with `spectral:oas` plus 7 project rules reports **0 errors, 0 warnings, 0 infos, 0 hints** on both
files. Redocly CLI 2.98.0 also validates both files. The Postman collection validates against the official v2.1.0 schema.
A cross-check of the mapping specification against the destination spec finds all 404 mapped target field paths
(125 mappings plus the CR-01/CR-02 common fields of each of the 12 objects) in the request schemas with compatible
types (100%). The full output and the fixes made during authoring are in `api/LINT_REPORT.md`.

## 15. Assumptions and open points

| # | Item | Owner |
|---|---|---|
| A1 | FinSight API details (`:batch` custom method, 202 async processing, SUP-02/SUP-03, callback signature, retry schedule) are designed to match the brief; confirm against FinSight 4.2 docs with Marcus Wei | Zetheta Platform |
| A2 | Custom CDS wrappers and ODP services (Z*) need to be built and activated by Meridian SAP team; names are proposals | Priya Deshmukh (Basis) / SAP dev |
| A3 | Public webhook hostname `int-gw.meridian-int.in` and its WAF allow-list are assumptions; FinSight could instead deliver events through a private link if available | Rajesh Venkataraman |
| A4 | `X-Source-System` values `S4H-MER-QAS`/`S4H-MER-DEV` (non-prod) extend the baseline value `S4H-MER-PRD` | FDE |
| A5 | Supporting endpoint IDs SUP-01..SUP-03 are introduced by this document for traceability (not in the 12+12 count) | FDE |
| A6 | GST in FI documents is summed from BSET by condition type (JICG/JISG/JIIG/JIUG input, JOCG/JOSG/JOIG/JOUG output); the cess condition type is client-specific and must be confirmed | SAP FI team |

## 16. References

* OpenAPI Specification 3.0.3, https://spec.openapis.org/oas/v3.0.3 (callbacks, security schemes; `mutualTLS` and `webhooks` only in 3.1).
* Google API Design Guide, custom methods and pagination, https://cloud.google.com/apis/design.
* Microsoft REST API Guidelines, https://github.com/microsoft/api-guidelines.
* Stripe API, idempotent requests, https://stripe.com/docs/api/idempotent_requests.
* IETF RFC 6749 (OAuth 2.0) sections 4.4 and 6; RFC 6750 (Bearer tokens); IETF draft `RateLimit` header fields.
* SAP Help Portal: ODP-based data extraction via OData; CDS views with `@Analytics.dataExtraction` and change data
  capture; SAP Gateway error log `/IWFND/ERROR_LOG`; SAP Note 1797736 (Gateway error analysis).
* G. Hohpe, B. Woolf, *Enterprise Integration Patterns* (Polling Consumer, Idempotent Receiver, Claim Check, Dead Letter Channel).
* Stoplight Spectral documentation, https://docs.stoplight.io/docs/spectral.
