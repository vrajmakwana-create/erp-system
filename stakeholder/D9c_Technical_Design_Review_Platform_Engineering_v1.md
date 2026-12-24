| Field | Value |
|---|---|
| Document ID | D9c |
| Title | Technical Design Review for Platform Engineering - FinSight API v2 Usage by the Meridian Integration |
| Version | v1.0 |
| Date | Project Day 13 |
| Author | `Vinet Kakadea` (Forward Deployed Engineer, Zetheta) |
| Audience | Marcus Wei, Zetheta Platform Engineer, and the FinSight platform team |
| Status | For review |

Full contract: `api/API_FinSight_Destination.yaml` (OpenAPI 3.0, DST-001..DST-012 and SUP-01..SUP-03); Postman collection `api/postman/FDE-9B_Integration.postman_collection.json`. Sections follow the Appendix H template.

## Section 1: API Contract

Base URL `https://api.finsight.zetheta.com/api/v2/tenants/{tenantId}`; tenants `TNT-MER-MC01`, `TNT-MER-MC02`, `TNT-MER-MC03` (sandbox `-SBX`). All batch endpoints are asynchronous `POST .../<resource>:batch` (max 1,000 records or 5 MB). Cost centres and profit centres also use a single-record `PUT` (`/cost-centres/{costCentreId}`, `/profit-centres/{profitCentreId}`).

Record field names, paths and types are the target fields of the mapping specification `mappings/MAP_All_Domains_v1.md` (canonical, 125 mappings). Each record is `{idempotencyKey, changeType, <object>}`; the object carries `tenantId`, `companyCode` and its `lineage` block. The tenant stays in the URL path, and the body `tenantId` is required and must equal it (mismatch: `400 INVALID_REQUEST`). Amounts are JSON numbers with fixed scale, written from `Decimal`.

| ID | Endpoint | Scope | Record object |
|---|---|---|---|
| DST-001 | `POST /journal-entries:batch` | `finsight.gl.write` | `journalEntry` |
| DST-002 | `POST /payables:batch` | `finsight.ap.write` | `payable` |
| DST-003 | `POST /receivables:batch` | `finsight.ar.write` | `receivable` |
| DST-004 | `PUT /cost-centres/{costCentreId}`, `POST /cost-centres:batch` | `finsight.masterdata.write` | `costCentre` |
| DST-005 | `PUT /profit-centres/{profitCentreId}`, `POST /profit-centres:batch` | `finsight.masterdata.write` | `profitCentre` |
| DST-006 | `POST /material-valuations:batch` | `finsight.inventory.write` | `materialValuation` |
| DST-007 | `POST /purchase-orders:batch` | `finsight.procurement.write` | `purchaseOrder` |
| DST-008 | `POST /sales-orders:batch` | `finsight.sales.write` | `salesOrder` |
| DST-009 | `POST /fixed-assets:batch` | `finsight.assets.write` | `fixedAsset` |
| DST-010 | `POST /bank-transactions:batch` | `finsight.treasury.write` | `bankTransaction` |
| DST-011 | `POST /budget-actuals:batch` | `finsight.planning.write` | `budgetActual` |
| DST-012 | `POST /inventory-positions:batch` | `finsight.inventory.write` | `inventoryPosition` |
| SUP-01 | `POST https://auth.finsight.zetheta.com/oauth2/token` | - | token |
| SUP-02 | `GET /batches/{batchId}` | `finsight.batches.read` | status + control totals |
| SUP-03 | `GET /batches/{batchId}/records` | `finsight.batches.read` | per-record results (cursor) |

Mandatory headers on every write: `Authorization: Bearer`, `Idempotency-Key` (SHA-256 of `S4H|{domain}|{businessKey}|{changeSeq}`), `X-Correlation-ID` (UUID v4), `X-Batch-ID` (`BATCH-{DOMAIN}-{YYYYMMDDHHmm}-{seq3}`), `X-Source-System: S4H-MER-PRD`, `traceparent`.

### 1.1 Journal entries (DST-001)

```bash
curl -sS -X POST "https://api.finsight.zetheta.com/api/v2/tenants/TNT-MER-MC01/journal-entries:batch" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -H "Content-Encoding: gzip" \
  -H "Idempotency-Key: 7b6583692a5184f9561fbf6b6a2790f0df47f9f0b6daa511954868d72a993d23" \
  -H "X-Correlation-ID: 3f1c2a9e-8d7b-4c55-9a51-0c2b6f0e7d11" -H "X-Batch-ID: BATCH-GL-202504151034-001" \
  -H "X-Source-System: S4H-MER-PRD" -H "traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01" \
  --data-binary @<(gzip -c batch-gl.json)
```

Request body (one line shown, the expense base line of an FB60 invoice that carries the `gst` block; a batch holds all lines of each document, which must balance to 0.00):

```json
{
  "batchId": "BATCH-GL-202504151034-001",
  "sourceSystem": "S4H-MER-PRD",
  "domain": "gl",
  "extractedAt": "2025-04-15T05:00:41Z",
  "recordCount": 5,
  "callbackUrl": "https://int-gw.meridian-int.in/webhooks/finsight",
  "records": [{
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
      "costCentre": "110100", "profitCentre": "101000", "segment": "SEG_AUTO",
      "tradingPartner": null, "taxComponent": null,
      "gst": {"taxCode": "G1", "taxableValue": 100000.00, "cgst": 9000.00, "sgst": 9000.00, "igst": 0.00,
              "utgst": 0.00, "cess": 0.00, "isItcEligible": true},
      "lineage": {"sapDocumentNumber": "0100000123", "companyCode": "MC01", "fiscalYear": "2025", "lineItem": "002",
                  "extractionBatchId": "BATCH-GL-202504151030-001", "kafkaOffset": "sap.raw.gl.v1:7:1843221",
                  "transformVersion": "1.0.0", "finsightRecordId": null}
    }
  }]
}
```

The CGST and SGST tax lines (003, 004) carry `taxComponent: "CGST"` / `"SGST"` and `gst: null`; the supplier line 001 is `amountLC: -116000.00` with `accountClass: "LIABILITY"`.

Response `202 Accepted`:

```json
{"batchId": "BATCH-GL-202504151034-001", "finsightBatchId": "fsb_01HVK3KZ8D4N", "tenantId": "TNT-MER-MC01",
 "domain": "gl", "status": "ACCEPTED", "receivedRecords": 5, "acceptedAt": "2025-04-15T05:04:51Z",
 "statusUrl": "https://api.finsight.zetheta.com/api/v2/tenants/TNT-MER-MC01/batches/BATCH-GL-202504151034-001",
 "idempotentReplay": false}
```

Error response (example `422 REFERENTIAL_INTEGRITY`, Appendix B format):

```json
{"error": {"code": "REFERENTIAL_INTEGRITY", "httpStatus": 422, "message": "costCentre MC01PL0177 not found",
  "retryable": false, "correlationId": "3f1c2a9e-8d7b-4c55-9a51-0c2b6f0e7d11",
  "batchId": "BATCH-GL-202504151034-001", "timestamp": "2025-04-15T05:04:52Z",
  "details": [{"recordIndex": 0, "businessKey": "MC01-2025-100000123-001", "field": "records[0].journalEntry.costCentre",
               "issue": "referenced cost centre not found", "rule": "REF-COSTCENTRE", "rejectedValue": "MC01PL0177"}]}}
```

### 1.2 Master data upsert (DST-004, DST-005)

```bash
curl -sS -X PUT "https://api.finsight.zetheta.com/api/v2/tenants/TNT-MER-MC01/cost-centres/110199" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -H 'If-Match: "*"' \
  -H "Idempotency-Key: $(printf 'S4H|costcentre|MCCA-110199-9999-12-31|%s' "$CHANGE_SEQ" | sha256sum | cut -d' ' -f1)" \
  -H "X-Correlation-ID: $(uuidgen)" -H "X-Batch-ID: BATCH-CC-202504151200-001" -H "X-Source-System: S4H-MER-PRD" \
  -d '{"idempotencyKey":"<same value as the Idempotency-Key header>","changeType":"UPSERT",
       "costCentre":{"tenantId":"TNT-MER-MC01","companyCode":"MC01","costCentreId":"110199","controllingArea":"MCCA",
         "name":"PL01 Assembly Line 9","description":"पुणे असेंब्ली लाइन 9","validFrom":"2025-04-01","validTo":"9999-12-31",
         "profitCentre":"101000","category":"PRODUCTION","responsiblePerson":"Rahul Patil","plant":"PL01",
         "hierarchy":{"level1":"MCCA","level2":"MCCA_MC01","level3":"MCCA_PL01","level4":"PL01_PROD","level5":"PL01_ASSY",
                      "level6":"PL01_ASSY_LINES","level7":"PL01_ASSY_L9","path":"MCCA/MCCA_MC01/MCCA_PL01/PL01_PROD/PL01_ASSY/PL01_ASSY_LINES/PL01_ASSY_L9",
                      "depth":7,"isOrphan":false},
         "isActualPostingBlocked":false,"isPlanPostingBlocked":false,
         "lineage":{"sapDocumentNumber":"0000110199","companyCode":"MC01","fiscalYear":null,"lineItem":null,
                    "extractionBatchId":"BATCH-CC-202504151200-001","kafkaOffset":"sap.raw.costcentre.v1:3:40388",
                    "transformVersion":"1.0.0","finsightRecordId":null}}}'
# 201 Created (new) or 200 OK (updated / unchanged)
```

`CHANGE_SEQ` is the first 16 hex characters of the SHA-256 of the canonical record without `lineage` (full-load rule, D2 section 6). Profit centres use the same pattern: `PUT /tenants/TNT-MER-MC01/profit-centres/101000` with a `profitCentre` object (`profitCentreId`, `name`, `segment`, `hierarchy`, `companyCodes`, `isLocked`, ...); the full example with its computed key `43763c8f...4338` is in D2 section 11 and the Postman collection. In both PUTs the path ID and tenant must equal the body (`400 INVALID_REQUEST` otherwise).

### 1.3 Batch status and per-record results (SUP-02, SUP-03)

```bash
curl -sS "https://api.finsight.zetheta.com/api/v2/tenants/TNT-MER-MC01/batches/BATCH-GL-202504151034-001" -H "Authorization: Bearer $TOKEN"
# -> {"status":"COMPLETED","counts":{"received":5,"created":5,"updated":0,"unchanged":0,"deleted":0,"rejected":0},"controlTotals":{"recordCount":5,"amountLCSum":0.00,...}}
curl -sS "https://api.finsight.zetheta.com/api/v2/tenants/TNT-MER-MC01/batches/BATCH-GL-202504151034-001/records?limit=500&cursor=<next>" -H "Authorization: Bearer $TOKEN"
```

Webhooks `batch.completed` / `batch.failed` are posted to `https://int-gw.meridian-int.in/webhooks/finsight` with an HMAC-SHA256 signature and timestamp (5-minute replay window). If no webhook arrives within 15 minutes, the Loader polls SUP-02 (ERR-LOAD-019).

## Section 2: Authentication Flow

```mermaid
sequenceDiagram
    autonumber
    participant L as FinSight Loader (per tenant)
    participant SM as AWS Secrets Manager
    participant A as auth.finsight.zetheta.com
    participant F as api.finsight.zetheta.com
    L->>SM: GetSecretValue mer-int/prd/finsight/TNT-MER-MC01 (cached 5 min)
    L->>A: POST /oauth2/token grant_type=client_credentials, scope=finsight.gl.write ... (HTTP Basic)
    A-->>L: access_token (TTL 3600 s), refresh_token (TTL 24 h), scope
    loop every batch call
        L->>F: POST /journal-entries:batch (Bearer access_token)
        F-->>L: 202 Accepted
    end
    Note over L: at 80% of TTL (2,880 s)
    L->>A: POST /oauth2/token grant_type=refresh_token
    alt refresh ok
        A-->>L: new access_token
    else invalid_grant
        L->>A: POST /oauth2/token grant_type=client_credentials
        A-->>L: new access_token
    end
    F-->>L: 401 TOKEN_EXPIRED (clock skew / revocation)
    L->>A: refresh once (RP-TOKEN), then repeat the request with the same Idempotency-Key
    F-->>L: 401 INVALID_TOKEN or 403 INSUFFICIENT_SCOPE
    Note over L: no blind retry: pause tenant/domain, ALR-012 to security and platform
```

**Token lifecycle:** one OAuth client per tenant (3 clients); access token TTL 3,600 s, refreshed at 2,880 s; refresh token TTL 24 h; token held in memory only, never logged. Client secret rotation every 90 days with two valid secrets during the overlap. Token endpoint failures (ERR-LOAD-022): the current token is used until expiry while retrying with backoff. **Change agreed in DM-01 (D9 section 6):** for Wave 1 the Meridian clients use a 15-minute access token TTL, 30-day secret rotation and an IP allowlist. From Wave 2, client authentication moves to `private_key_jwt` (PC-08) and the secret is retired. The flow above stays the same; only step 2 sends a signed `client_assertion` instead of HTTP Basic.

**Scopes per tenant client:**

| Wave | Scopes requested |
|---|---|
| Wave 1 | `finsight.gl.write`, `finsight.ap.write`, `finsight.ar.write`, `finsight.masterdata.write`, `finsight.batches.read` |
| Wave 2 | + `finsight.treasury.write` |
| Wave 3 | + `finsight.inventory.write`, `finsight.procurement.write`, `finsight.sales.write`, `finsight.assets.write`, `finsight.planning.write` |

## Section 3: Throughput Expectations

Basis: 70,000 SAP transactions/day today, 2.5 records per transaction (175,000 records/day), 70% posted in business hours (09:00-19:00), deltas every 30 minutes, design for 10x (D1 section 11). Figures are for all three tenants together; MC01 carries ~51%, MC02 ~20%, MC03 ~29%.

| Endpoint | Records/day (1x) | Avg records/min, business hours (1x) | Peak records/min (5x festival, +14% intra-day) | Records per 30-min window (10x) | Batch calls per window (10x, 1,000/batch) | Loader quota per tenant (req/min, D1 section 11.6) |
|---|---|---|---|---|---|---|
| DST-001 journal entries | 61,250 | 71 | 407 | 24,400 | 24 | 120 |
| DST-002 payables | 21,000 | 24 | 140 | 8,400 | 8 | 60 |
| DST-003 receivables | 17,500 | 20 | 116 | 7,000 | 7 | 60 |
| DST-010 bank transactions | 5,250 | 6 | 35 | 2,100 | 2 | 40 |
| DST-006 material valuations | 14,000 | 16 | 93 | 5,600 | 6 | 25 |
| DST-007 purchase orders | 14,000 | 16 | 93 | 5,600 | 6 | 25 |
| DST-008 sales orders | 15,750 | 18 | 105 | 6,300 | 6 | 25 |
| DST-012 inventory positions | 21,000 | 24 | 140 | 8,400 | 8 | 25 |
| DST-004/005 cost and profit centres | ~25 changes (2,500 + 600 objects on full reload) | daily at 05:00 | - | - | 1-4 | 25 each |
| DST-009 fixed assets | ~700 (+ depreciation at period end) | daily at 05:00 | - | - | 1 | 25 |
| DST-011 budget vs actual | ~200,000 period cells, full daily at 05:00 | daily at 05:00 | - | - | ~200 over ~8 min | 25 |

- **Shape:** traffic is bursty. Each provider's delta arrives within about 1 minute of its slot (GL :00/:30, AP :03/:33, ...), so a tenant sees short bursts of 1-15 calls, not a flat rate.
- **Batch sizes:** target 1,000 records; flush every 10 s for small deltas (so typical batches are 50-500 records in business hours); auto-split when > 5 MB (ERR-LOAD-018). Average payload ~2 KB per record, gzip ~6:1.
- **Catch-up bursts:** 04:45 after the SAP batch window (~26,000 records today, ~262,500 at 10x, of which MC01 GL ~48 calls), and 06:00 after FinSight maintenance on the 1st Sunday.
- **Historical load** (before Wave 1, weekend nights): ~126M records over 2-3 nights, limited by SAP to ~3,300 records/s overall. The Loader caps historical traffic at 50% of the tenant quota (240 req/min); see Section 6, request ESR-02.
- **Quota use:** at 10x the busiest minute needs ~13 calls for MC01 GL against a 120 req/min share. Normal load stays within 480 req/min per tenant (80% of 600); retries use a separate 60 req/min reserve, so the Loader never sends more than 540 req/min and leaves 60 req/min headroom.

## Section 4: Platform Limitations Encountered

| # | Limitation | Impact on the integration | Current workaround |
|---|---|---|---|
| PL-01 | No aggregate/totals query by tenant x fiscal period x GL account (only per-batch `controlTotals` in SUP-02) | Daily and period reconciliation (D5) must sum batch acknowledgements, which is a weaker control for Internal Audit (D0 ASM-08) | Recon keeps its own ledger of accepted records and sums them; proposal PC-01 |
| PL-02 | Idempotency keys kept 72 h, while our replay window is 7 days (DLQ 30 days) | A replay after 72 h could create a duplicate if our local key store missed a record | Local key store (7 days) with payload hash; "check-then-write" via SUP-03 lookups for older replays (RSK-13); proposal PC-03 |
| PL-03 | Rate limit 600 req/min per tenant is shared by all domains, live traffic and bulk loads | Historical load and 04:45 catch-up compete with Tier 1 freshness | Per-domain quotas (D1 section 11.6), 480 req/min normal-load cap plus 60 req/min retry reserve (540 max), historical load at 50% |
| PL-04 | 5 MB batch limit counts uncompressed bytes; Devanagari/Tamil text is 3 bytes per character in UTF-8 | Some 1,000-record batches with long texts exceed 5 MB | Byte-based batch assembly and auto-split |
| PL-05 | No delete or void operation for posted records | Corrections must be modelled as upserts (`changeType`, higher `changeSeq`); SAP reversals are separate records | Upsert by business key; reversals as their own documents (FR-06) |
| PL-06 | Webhook security is HMAC only; no mTLS and no documented signing-key rotation | Key rotation needs a coordinated cut-over | WAF IP allowlist + HMAC + 5-min timestamp window |
| PL-07 | Maintenance window (1st Sunday 02:00-06:00 IST) is published only as a calendar, not machine-readable; 503 during maintenance looks the same as an outage | Risk of false alerts and wasted retries | Static calendar in `integration_control`; alerts muted by Alertmanager time interval |
| PL-08 | No field for additive source attributes on record schemas | An additive SAP field (support pack) cannot be passed through until the FinSight schema changes | Keep in raw payload; mapping ticket (D4 section 10) |
| PL-09 | Sandbox (`-SBX`) quotas are lower than production | Load tests (TST-NFR-001/003/006) need a mock calibrated to sandbox latency | Prism + WireMock mock with 600 req/min, burst 50 |
| PL-10 | No endpoint to publish "data as of" freshness per tenant/domain | Users cannot see how fresh a figure is inside FinSight (FR-24) | Freshness shown in Grafana only; proposal PC-04 |

## Section 5: Proposed Changes

| # | Proposal | Type | Detail | Benefit |
|---|---|---|---|---|
| PC-01 | `GET /tenants/{tenantId}/journal-entries/totals?fiscalYear=FY2025-26&fiscalPeriod=1&groupBy=glAccount,companyCode` (and the same for payables/receivables open-item totals) | New endpoint (read, `finsight.batches.read` or new `finsight.recon.read`) | Returns count, sum of `amountLC` by debit/credit, and as-of timestamp | Independent 3-way reconciliation for Internal Audit (D5) |
| PC-02 | Bulk-load quota: temporary per-tenant limit of 1,200 req/min in agreed windows, or a separate quota bucket for requests with header `X-Load-Class: HISTORICAL` | Configuration | Applied for 3 weekend nights before each wave | Historical load in fewer nights, no impact on live traffic |
| PC-03 | Idempotency retention 7 days (configurable per tenant) | Configuration | Align with our replay window | Removes the duplicate risk after 72 h (RSK-13) |
| PC-04 | `PUT /tenants/{tenantId}/freshness/{domain}` with `{"dataAsOf": "...", "tier": 1}` | New endpoint | Shown as "data as of" on dashboards | Users see freshness (FR-24); fewer support calls |
| PC-05 | Optional `extensions` object (string map, max 2 KB) on all record schemas | Backward-compatible schema extension (minor version) | Unknown SAP fields carried without breaking the contract | Graceful handling of SAP support-pack changes |
| PC-06 | `GET /status/maintenance` (machine-readable windows) and `Retry-After` on maintenance 503s | New endpoint + behaviour | Scheduler reads planned windows | No false alerts, no wasted retries |
| PC-07 | Webhook signing with two active keys (`kid` header) and published rotation process | Behaviour | Overlapping keys during rotation | Zero-downtime key rotation |
| PC-08 | Support `token_endpoint_auth_method=private_key_jwt` (RFC 7523) with a JWKS registered per OAuth client (ES256) | Token endpoint change only | Client proves possession of a KMS-held key; no shared secret | Meets the group IT security policy (D9 decision memo DM-01); API resources unchanged |

All proposals are backward compatible with `/api/v2`. None blocks Wave 1; PC-01 and PC-03 are wanted before Internal Audit sign-off of Wave 2.

## Section 6: Engineering Support Requests

| # | Request | Needed by | Owner (platform) |
|---|---|---|---|
| ESR-01 | Provision tenants `TNT-MER-MC01..03` (PRD) and `-SBX` (non-prod); one OAuth client per tenant with the Wave 1 scopes (Section 2); register webhook URL and share HMAC key via Secrets Manager cross-account share | 6 weeks before Wave 1 | Marcus Wei |
| ESR-02 | Temporary bulk quota (PC-02) for the historical load weekends, or written confirmation that 600 req/min is all we get | 4 weeks before Wave 0 | Marcus Wei |
| ESR-03 | Sandbox capacity booking for load tests (TST-NFR-001, -003, -006): 2 x 4-hour slots with quota close to production | Test week T0+4 (D7) | Platform SRE |
| ESR-04 | Ability to purge SBX tenants between test cycles (admin API or ticket with 1-day turnaround) | Test start | Platform support |
| ESR-05 | Fault injection in sandbox: forced 429/503/`TENANT_LOCKED` responses on request (header or admin switch) for TST-FIN-002 and TST-FIN-007 | Test week T0+3 | Platform engineering |
| ESR-06 | Decision on PC-01 (totals endpoint) and PC-03 (idempotency retention) | Before Wave 2 | Platform product owner |
| ESR-07 | Contract-change notice: 30 days' notice for any change to `/api/v2` schemas or error codes; we run consumer contract tests against SBX in CI | Ongoing | Platform product owner |
| ESR-08 | Named platform on-call contact for P1 incidents during the go-live weekends and hypercare (escalation L3 in D6) | Wave 1 | Marcus Wei |
| ESR-09 | Confirm FinSight processing and storage stay in ap-south-1 (RBI localisation), including logs and backups | Before CAB | Platform security |
| ESR-10 | Deliver PC-08 (`private_key_jwt`) in production and sandbox; until then apply the Wave 1 compensating controls of DM-01: IP allowlist for our 3 NAT egress IPs, access token TTL 15 min for Meridian clients, 30-day secret rotation | Controls: before Wave 1; PC-08: 3 weeks before Wave 2 | Marcus Wei |
