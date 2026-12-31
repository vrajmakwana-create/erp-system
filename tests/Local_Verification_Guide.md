# Local Verification Guide

How to check the D7 test scenarios by hand on the local simulation, one scenario at a time. For each scenario there is what it proves, the commands, and what you should see. Every command and expected output here was run and checked on scratch databases.

Scenario IDs come from [D7](../docs/D7_Integration_Testing_Plan_v1.md#8-scenario-catalogue). Error codes come from D4.

## 0. Setup (do this once per PowerShell window)

1. Start the simulation: `.\run_all.ps1`.
2. **Close the 5 worker tabs** (extractor, transformer, loader, reconciler, domains). **Keep the 2 mock tabs** (mock-sap, mock-finsight) open. You run each stage yourself, so you can see every step and nothing runs before you are ready.
3. Open a new PowerShell window in the project folder and create a short alias:

```powershell
cd "D:\AvinyaaEdtech\Zetheta Projects\FDE-9B-493560B"
function sim { & .\venv\Scripts\python.exe -m sim.cli @args }
```

4. **Before each scenario, start from empty tables:**

```powershell
sim reset --yes
```

> `reset` deletes all simulation data in the three databases named in `.env`. Do this only if you don't need the current data.

5. Optional: let psql connect without asking for the password in this window:

```powershell
$env:PGPASSWORD = "<the password from your .env>"
$psql = "C:\Program Files\PostgreSQL\18\bin\psql.exe"
```

**How to read the output.** The commands print JSON log lines. In each line, look at `event` (for example `load.request.retry`), `error_code` and `message`. The key line is always `recon.batch.completed`: it gives the final status of the batch.

**Commands used below:**

| Command | What it does |
|---|---|
| `sim generate` | Creates SAP documents in mock SAP |
| `sim run-once --ignore-interval --sources gl` | Runs extract, transform, load and reconcile once, now (ignores the schedule) |
| `sim extract` / `transform` / `load` / `reconcile` | Runs one stage only |
| `sim status` | Delta tokens, freshness, queue counts, latest batches, mock stats |
| `sim beq list` / `sim dlq list` | Messages parked in the business exception queue / dead letter queue |
| `sim fs-fault` / `sim sap-fault` | Makes mock FinSight / mock SAP fail on purpose |

If `extract` says `SKIPPED` with reason `batch_window` or `sap_maintenance`, you are inside a blocked time window (TST-NFR-007). Try again after the window.

---

## 1. TST-FUN-001: Happy path GL extraction

**Proves:** documents go from SAP to FinSight with nothing lost and the totals matching, and the delta token moves forward only after reconciliation.

```powershell
sim reset --yes
sim generate --docs 30 --sources gl --seed 1
sim run-once --ignore-interval --sources gl
sim status
```

**Expected:**
- `extract` shows `'status': 'EXTRACTED', 'documents': 30, 'lines': 81`.
- `transform 30 documents`, `load 30 documents`.
- `recon.batch.completed`: `RECONCILED: 30 documents, 0 quarantined, 0 in DLQ, 0 breaks; delta token committed`.
- `sim status`: GL `committed token D000000000030`, pending batch `-`, freshness `OK`, the batch `RECONCILED`.

**Pass:** status `RECONCILED`, 0 breaks, lines extracted = lines in FinSight (81).

## 2. TST-FUN-004: Each company code goes to its own tenant

**Proves:** MC01, MC02 and MC03 data are loaded into their own FinSight tenant and never mixed.

Same commands as scenario 1. Then look at the last line of `sim status` (mock FinSight), or open http://localhost:8002/admin/stats.

**Expected:** three tenants, each with its own documents. With seed 1:
`TNT-MER-MC01-SBX 12 documents / 34 lines`, `TNT-MER-MC02-SBX 10 / 25`, `TNT-MER-MC03-SBX 8 / 22`.

To check that no line is in the wrong tenant (should return 0 rows):

```powershell
& $psql -U postgres -d fde_finsight_test -c "SELECT tenant_id, payload->>'companyCode' FROM domain_records WHERE domain='gl' AND tenant_id <> 'TNT-MER-' || (payload->>'companyCode') || '-SBX';"
```

## 3. TST-FIN-004: 10 malformed records in a batch of 100

**Proves:** bad records are stopped and parked in the business exception queue (BEQ). The 90 good records still load, and the batch is not blocked.

```powershell
sim reset --yes
sim generate --docs 100 --bad-count 10 --sources gl --seed 3
sim run-once --ignore-interval --sources gl
sim beq list
```

**Expected:**
- `generate` lists the 10 broken documents and the rule each should hit (DQ-015 future date, DQ-018 cost centre, DQ-025 GST mix, DQ-017 unknown account, DQ-005 invalid date).
- The transform prints 10 `WARN` lines, one per quarantined document.
- `sim beq list` shows exactly those 10, each with its error code and rule. For example: `MC01-2026-100000004 ERR-MAP-020 {"rule": "DQ-015", ... "posting date is in the future"}`.
- `recon.batch.completed`: `RECONCILED_WITH_EXCEPTIONS: 100 documents, 10 quarantined, 0 in DLQ, 0 breaks`.

**Pass:** 10 in the BEQ, each caught by the expected rule, 90 loaded, no break.

## 4. TST-REC-002: Orphan cost centre

**Proves:** a line that uses a cost centre unknown to FinSight is quarantined with ERR-MAP-003 (rule DQ-018). It doesn't cause a reconciliation break.

```powershell
sim reset --yes
sim generate --docs 20 --bad-count 2 --kinds unknown_cost_centre --sources gl --seed 4
sim run-once --ignore-interval --sources gl
sim beq list
```

**Expected:**
- `load 18 documents`.
- `sim beq list` shows 2 documents with `ERR-MAP-003 {"rule": "DQ-018", "field": "KOSTL", "value": "0000999999", ... "cost centre not found or not valid on posting date"}`.
- Status `RECONCILED_WITH_EXCEPTIONS`, 0 breaks.

## 5. TST-FIN-002: FinSight HTTP 429 (rate limit)

**Proves:** when FinSight says "too many requests", the loader waits and tries again. Nothing goes to the DLQ.

```powershell
sim reset --yes
sim fs-fault 429 --count 3
sim generate --docs 20 --sources gl --seed 8
sim run-once --ignore-interval --sources gl
```

**Expected:**
- 3 lines `load.request.retry ERR-LOAD-001 FinSight HTTP 429 RATE_LIMITED (attempt 1)`, then attempts 2 and 3.
- Then `load.batch.completed` for all three tenants.
- `RECONCILED: 20 documents, 0 quarantined, 0 in DLQ, 0 breaks`.

**Pass:** all 20 loaded, DLQ empty.

## 6. TST-FUN-012: DLQ, then replay

**Proves:** a record that keeps failing goes to the DLQ instead of being lost, and after the cause is fixed it can be replayed.

```powershell
sim reset --yes
sim fs-fault 500 --count 3 --tenant TNT-MER-MC01-SBX
sim generate --docs 20 --sources gl --seed 7
sim run-once --ignore-interval --sources gl
sim dlq list
sim dlq replay
sim load --sources gl
sim reconcile --sources gl
```

**Expected:**
- 3 `load.request.retry ERR-LOAD-015 FinSight HTTP 500 INTERNAL_ERROR`, then 8 lines `load.record.dead_lettered MC01-... -> dlq.gl.v1 (ERR-LOAD-015)`.
- MC02 and MC03 load normally.
- First reconcile: `RECONCILED_WITH_EXCEPTIONS: 20 documents, 0 quarantined, 8 in DLQ, 0 breaks`.
- `sim dlq list`: 8 MC01 documents, each with `"500 after 3 attempts"` and the 3 failed attempts.
- `sim dlq replay`: `replayed 8 DLQ message(s)`.
- `sim load`: `TNT-MER-MC01-SBX: 8 documents loaded`.
- Second reconcile: `RECONCILED: 20 documents, 0 quarantined, 0 in DLQ, 0 breaks`.

**Pass:** 12 + 8 = 20 documents in FinSight, nothing lost. With the worker tabs open, only `sim dlq replay` is needed; the loader and reconciler tabs do the rest.

## 7. TST-FIN-007 (a): FinSight 503, circuit breaker

**Proves:** when FinSight is unavailable, the loader retries 5 times, then opens the circuit breaker and keeps the documents in the queue. Once FinSight is back, they load.

```powershell
sim reset --yes
sim fs-fault 503 --count 5
sim generate --docs 15 --sources gl --company-codes MC03 --seed 10
sim run-once --ignore-interval --sources gl
# wait about 5 seconds (circuit open time 60 s x TIME_SCALE 0.05 = 3 s)
sim load --sources gl
sim reconcile --sources gl
```

**Expected:**
- 5 lines `load.request.retry ERR-LOAD-002 FinSight HTTP 503 SERVICE_UNAVAILABLE (attempt 1..5)`.
- `load.tenant.paused ERR-LOAD-002 TNT-MER-MC03-SBX: 503 after 5 linear retries; circuit opened; 15 documents returned to queue`.
- `load 0 documents`, `reconcile 0 batch(es)`: the batch waits, it doesn't fail.
- After the wait: `TNT-MER-MC03-SBX: 15 documents loaded`, then `RECONCILED`.

**Pass:** nothing goes to the DLQ, nothing is lost, everything loads after recovery.

## 8. TST-FIN-007 (b): Tenant locked

**Proves:** if one tenant is locked, only that tenant pauses. The other companies keep loading.

```powershell
sim reset --yes
sim tenant lock TNT-MER-MC02-SBX
sim generate --docs 30 --sources gl --seed 11
sim run-once --ignore-interval --sources gl
sim tenant unlock TNT-MER-MC02-SBX
# wait about 1 minute (tenant circuit 900 s x TIME_SCALE 0.05 = 45 s)
sim load --sources gl
sim reconcile --sources gl
```

**Expected:**
- `load.request.failed ERR-LOAD-008 FinSight HTTP 403 TENANT_LOCKED`.
- `load.tenant.paused ERR-LOAD-008 TNT-MER-MC02-SBX ... paused; 7 documents returned to queue`.
- MC01 (14 documents) and MC03 (9 documents) load at once. `reconcile 0 batch(es)`: the batch waits for MC02.
- After the unlock and the wait: `TNT-MER-MC02-SBX: 7 documents loaded`, then `RECONCILED: 30 documents`.

## 9. FinSight 504 after commit (no duplicates)

**Proves:** FinSight saved the data but the answer timed out. The loader asks FinSight whether the batch arrived instead of sending it twice.

```powershell
sim reset --yes
sim fs-fault 504-after-commit --count 1
sim generate --docs 10 --sources gl --company-codes MC01 --seed 12
sim run-once --ignore-interval --sources gl
```

**Expected:** one `load.request.retry ERR-LOAD-016 FinSight HTTP 504 GATEWAY_TIMEOUT`, then `10 documents loaded ... 'created': 27`, then `RECONCILED`. FinSight holds exactly 27 lines (http://localhost:8002/admin/stats), not 54.

## 10. TST-SEC-001: Token expiry during a run

**Proves:** when the FinSight access token expires, the loader gets a new one and carries on.

```powershell
sim reset --yes
sim generate --docs 5 --sources gl --seed 13
sim run-once --ignore-interval --sources gl
sim tokens expire
sim generate --docs 5 --sources gl --seed 14
sim run-once --ignore-interval --sources gl
```

**Expected:** `tokens expire` returns `{"expired": 1}`. The second run still loads all 5 documents and ends `RECONCILED: 5 documents`. The second batch reads from `D000000000005` to `D000000000010`, so it picks up only the new documents.

## 11. TST-SEC-002: Invalid tokens and unauthorised access

**Proves:** FinSight and SAP refuse calls with no token, a wrong secret or a token without write permission.

Paste this into PowerShell (mock tabs running):

```powershell
function Try-Call($label, [scriptblock]$call) {
    try { & $call | Out-Null; "${label}: succeeded (expected an error)" }
    catch { "{0}: HTTP {1} {2}" -f $label, [int]$_.Exception.Response.StatusCode, $_.ErrorDetails.Message }
}
$fs = "http://localhost:8002"; $batch = "$fs/api/v2/tenants/TNT-MER-MC01-SBX/journal-entries:batch"
$id = "mer-int-loader"; $secret = "<FINSIGHT_CLIENT_SECRET from your .env>"

Try-Call "1 no token" { Invoke-WebRequest $batch -Method Post -Body "{}" -ContentType "application/json" -UseBasicParsing -TimeoutSec 10 }

$bad = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("${id}:wrong"))
Try-Call "2 wrong secret" { Invoke-WebRequest "$fs/oauth2/token" -Method Post -Body "grant_type=client_credentials" -Headers @{Authorization="Basic $bad"} -UseBasicParsing -TimeoutSec 10 }

$good = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("${id}:${secret}"))
$token = (Invoke-RestMethod "$fs/oauth2/token" -Method Post -Body "grant_type=client_credentials&scope=finsight.batches.read" -Headers @{Authorization="Basic $good"} -TimeoutSec 10).access_token
Try-Call "3 read-only token" { Invoke-WebRequest $batch -Method Post -Body "{}" -ContentType "application/json" -Headers @{Authorization="Bearer $token"} -UseBasicParsing -TimeoutSec 10 }

Try-Call "4 SAP without login" { Invoke-WebRequest "http://localhost:8001/sap/opu/odata/sap/ZFI_GL_JOURNALENTRY_ODP_SRV/FactsOfJournalEntryItem" -UseBasicParsing -TimeoutSec 10 }
```

**Expected:**

| Check | Result |
|---|---|
| 1 no token | `HTTP 401 ... "code":"INVALID_TOKEN" ... "Missing bearer token"` |
| 2 wrong secret | `HTTP 401 {"error":"invalid_client", ...}` |
| 3 read-only token | `HTTP 403 ... "code":"INSUFFICIENT_SCOPE" ... "Token lacks scope finsight.gl.write"` |
| 4 SAP without login | `HTTP 401 {"detail":"Logon failed for technical user"}` |

The revoked-token case (the loader pauses with ERR-LOAD-006 and alerts security) is checked by `pytest tests\sim\test_e2e.py -k SEC_002`.

## 12. TST-FIN-001: SAP fails in the middle of a batch

**Proves:** if SAP fails after some pages were read, nothing is published and the delta token doesn't move. The next run reads everything again.

The batch must have several pages, so make the page size 5 **in this window only**:

```powershell
sim reset --yes
$env:SAP_PACKAGE_SIZE = "5"
sim generate --docs 20 --sources gl --seed 19
sim sap-fault 503 --count 5 --skip 1
sim extract --ignore-interval --sources gl
sim status
# wait about 5 seconds (SAP circuit breaker)
sim run-once --ignore-interval --sources gl
Remove-Item Env:SAP_PACKAGE_SIZE
```

**Expected:**
- Page 1 succeeds, then 5 lines `extract.package.retry ERR-EXT-006 SAP HTTP 503`.
- `extract.run.failed ERR-EXT-006 ... HTTP 503 after 5 attempts; circuit opened; nothing published, delta token unchanged`, and `{"status": "FAILED", "error_code": "ERR-EXT-006"}`.
- `sim status`: no queue messages, GL committed token `(none)`.
- The next run: `20 documents from 11 OData page(s), token None -> D000000000020`, then `RECONCILED`.

Without `SAP_PACKAGE_SIZE=5`, 20 documents fit in one page, the fault never hits, and the test proves nothing.

## 13. TST-REC-001: INR 1.50 difference is a break

**Proves:** reconciliation finds a 1.50 rupee difference on one line, marks the batch `BREAK` and doesn't commit the delta token.

```powershell
sim reset --yes
sim generate --docs 10 --sources gl --company-codes MC01 --seed 17
sim extract --ignore-interval --sources gl
sim transform --sources gl
sim load --sources gl
sim tamper --tenant TNT-MER-MC01-SBX --line MC01-2026-100000001-001 --delta 1.50
sim reconcile --sources gl
```

If `tamper` returns `{"updated": 0}`, find a real line ID:

```powershell
& $psql -U postgres -d fde_finsight_test -c "SELECT business_key FROM domain_records WHERE domain='gl' AND tenant_id='TNT-MER-MC01-SBX' ORDER BY 1 LIMIT 1;"
```

**Expected:**
- `tamper`: `{"updated": 1}`.
- `recon.batch.completed ERR-RECON-002 BREAK: 10 documents, 0 quarantined, 0 in DLQ, 1 breaks; delta token kept, next run repeats the delta`.
- `"committedToken": null`.
- The report in `reports\recon\<batch id>.md` lists the break with a variance of 1.50.

## 14. Missing record is a break, and the next run heals it

**Proves:** a document missing in FinSight is found (ERR-RECON-001). Because the token wasn't committed, the next run sends it again.

```powershell
sim reset --yes
sim generate --docs 10 --sources gl --company-codes MC02 --seed 18
sim extract --ignore-interval --sources gl
sim transform --sources gl
sim load --sources gl
sim delete-doc --tenant TNT-MER-MC02-SBX --doc MC02-2025-100000001
sim reconcile --sources gl
sim run-once --ignore-interval --sources gl
```

**Expected:**
- `delete-doc`: `{"deletedLines": 2}`.
- `ERR-RECON-001 BREAK: 10 documents, ... 1 breaks; delta token kept`.
- The next run extracts the same 10 documents again (`token None -> D000000000010`). The load shows `'created': 2, 'unchanged': 22`: only the missing lines are created again.
- `RECONCILED: 10 documents, 0 breaks; delta token committed`.

## 15. TST-FIN-009: Duplicate delivery is harmless

**Proves:** if the same messages arrive twice, FinSight doesn't create duplicates or new versions.

```powershell
sim reset --yes
sim generate --docs 10 --sources gl --seed 22
sim run-once --ignore-interval --sources gl
& $psql -U postgres -d fde_finsight_test -c "SELECT sum(version), count(*) FROM domain_records;"
& $psql -U postgres -d fde_integration_test -c "INSERT INTO message_queue (topic, msg_key, payload, batch_id, correlation_id) SELECT topic, msg_key, payload, batch_id, correlation_id FROM message_queue WHERE topic='finsight.ready.gl.v1' AND status='DONE';"
sim load --sources gl
& $psql -U postgres -d fde_finsight_test -c "SELECT sum(version), count(*) FROM domain_records;"
```

**Expected:**
- The insert says `INSERT 0 10`: 10 messages delivered a second time.
- The load shows `'created': 0, 'updated': 0, ... 'unchanged': 14` and `'unchanged': 18`.
- Both counts are the same before and after (`32 | 32` with seed 22).

## 16. TST-REC-003: Lineage from FinSight back to SAP

**Proves:** every line in FinSight can be traced back to its SAP document, extraction batch and queue message.

After any successful run (for example scenario 1):

```powershell
& $psql -U postgres -d fde_finsight_test -c "SELECT business_key, payload->'lineage'->>'sapDocumentNumber' AS sap_doc, payload->'lineage'->>'extractionBatchId' AS batch, payload->'lineage'->>'kafkaOffset' AS queue_msg FROM domain_records WHERE domain='gl' ORDER BY 1 LIMIT 3;"
```

**Expected:** each line shows its SAP document number (for example `0100000001`), the batch (`BATCH-GL-...-001`) and the queue message (`sap.raw.gl.v1:0:<id>`). To see the original SAP message, put the number after the last `:` into this query:

```powershell
& $psql -U postgres -d fde_integration_test -c "SELECT batch_id, payload->'lines'->0->>'BELNR' AS belnr, payload->'lines'->0->>'HSL' AS amount FROM message_queue WHERE id = <id>;"
```

The BELNR and amount must match the FinSight line.

## 17. All 12 domains end to end

**Proves:** every source (SRC-001 to SRC-012) reaches its destination and reconciles.

```powershell
sim reset --yes
sim generate --docs 20 --seed 30
sim run-once --ignore-interval
```

**Expected:** a `recon.batch.completed ... RECONCILED` line for gl, ap, ar, bank, matledger, po, so, inventory, profitcentre, costcentre, fixedasset and budget. Tier 3 runs in the order profitcentre, costcentre, fixedasset, budget. The summary table at the end shows every domain reconciled.

---

## Checked by automated tests only

These need a fake clock or internal hooks, so run them with pytest:

| Scenario | Command |
|---|---|
| TST-NFR-007 Batch window, SAP maintenance, ODP 30-minute interval | `pytest tests\sim\test_e2e.py -k NFR_007` |
| TST-SEC-002 Revoked token (ERR-LOAD-006) | `pytest tests\sim\test_e2e.py -k SEC_002` |
| Truncated SAP package (ERR-EXT-010) | `pytest tests\sim\test_e2e.py -k truncated` |
| Conflicting payload for the same key | `pytest tests\sim\test_e2e.py -k conflicting` |
| 12 mandatory log fields | `pytest tests\sim\test_e2e.py -k mandatory` |
| Transformation rules (fiscal periods, GSTIN, rounding, keys, backoff) | `cd tests\automation; ..\..\venv\Scripts\python.exe -m pytest -v` |

> `tests\sim` wipes the `*_test` databases named in `.env`, which are the same databases you work in. To keep your data, first point the tests at other databases in that window, for example `$env:SAP_DB_URL="postgresql+asyncpg://postgres:<password>@localhost:5432/fde_sap_verify_test"` (and the same for `FINSIGHT_DB_URL` and `INTEGRATION_DB_URL`). The tests create missing databases.

## Not testable on a PC

These need AWS, Kafka, a real SAP system or load tools. They are checked by reviewing their specification in `tests/`: clear steps, measurable pass criteria and the tool to use.

- TST-NFR-001 to 006: load, concurrency, scalability, endurance, 5x spike
- TST-FIN-003 Kafka broker failure, FIN-005 network partition, FIN-008 RFC pool exhaustion, FIN-010 pod crash and disk pressure
- TST-SEC-003 encryption, SEC-004 data residency
- TST-NFR-008 rollback in under 15 minutes, TST-FIN-006 SAP schema change, TST-FUN-013 historical initial load

## After testing

Run `sim reset --yes`, then start `.\run_all.ps1` again with all tabs open for normal operation. Scenarios 13 and 14 leave a `BREAK` batch behind, so reset after them.
