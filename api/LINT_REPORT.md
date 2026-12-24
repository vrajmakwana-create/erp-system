| Field | Value |
|---|---|
| Document ID | D2-LINT-01 |
| Title | OpenAPI Lint Report - SAP Source and FinSight Destination specifications |
| Version | v1.0 |
| Date | Project Day 5 (re-run on 2026-12-23 15:49 IST after aligning the destination spec with the mapping specification) |
| Author | Vinet Kakadea |
| Status | Final - zero errors, zero warnings; mapping cross-check 100% |

# OpenAPI Lint Report (Deliverable D2)

## 1. What was linted

| File | OpenAPI | Operations | Lines |
|---|---|---|---|
| `api/API_SAP_Source.yaml` | 3.0.3 | 12 (SRC-001..SRC-012) | 4,564 |
| `api/API_FinSight_Destination.yaml` | 3.0.3 | 17 (DST-001..DST-012 with DST-004 and DST-005 as PUT + batch POST, SUP-01..SUP-03) + 1 callback (`BatchEvents`) | 6,364 |

## 2. Tool and ruleset

| Item | Value |
|---|---|
| Linter | Stoplight Spectral CLI **6.17.1** (`npx -y @stoplight/spectral-cli`) |
| Ruleset | `api/.spectral.yaml` = `extends: ["spectral:oas"]` plus 7 project rules |
| Second opinion | Redocly CLI 2.98.0, `lint --extends=minimal` (structural OpenAPI validation) |
| Runtime | Node.js v26.13.0 on Windows, Windows PowerShell 5.1 |

Project rules in `api/.spectral.yaml`:

| Rule | Severity | Checks |
|---|---|---|
| `fde-operation-endpoint-id` | error | Every operation has `x-endpoint-id` matching `SRC-001..012`, `DST-001..012` or `SUP-0n` |
| `fde-summary-starts-with-endpoint-id` | warn | Summary starts with the endpoint ID (catalogue, Swagger UI and Postman line up) |
| `fde-operation-id-camel-case` | error | `operationId` is lowerCamelCase with endpoint prefix (`src001...`, `dst001...`, `sup01...`) |
| `fde-source-extraction-block` | error | Every SAP `_SRV` operation documents `x-extraction` (method, frequency, package size, parallelism, blackout windows, Kafka topic) |
| `fde-write-requires-idempotency-and-trace-headers` | error | Every FinSight POST/PUT under `/tenants/` accepts `Idempotency-Key`, `X-Correlation-ID`, `X-Batch-ID`, `X-Source-System` |
| `fde-429-retry-after` | error | Every 429 response defines `Retry-After` |
| `fde-finsight-operation-scopes` | error | Every FinSight tenant operation declares per-operation OAuth2 scopes |

The project rules were checked against deliberately broken copies (wrong `x-endpoint-id`, summary without ID,
missing `x-extraction.method`, missing `Idempotency-Key`): each was reported with the expected severity, so a
clean run is a real result and not a rule that never fires.

## 3. Commands and output

```powershell
npx -y @stoplight/spectral-cli lint api/API_SAP_Source.yaml api/API_FinSight_Destination.yaml --ruleset api/.spectral.yaml
```

```text
No results with a severity of 'error' found!
```

Strict run (fails on anything, including warnings, infos and hints):

```powershell
npx -y @stoplight/spectral-cli lint api/API_SAP_Source.yaml api/API_FinSight_Destination.yaml --ruleset api/.spectral.yaml --fail-severity hint --format json
```

```text
[]No results with a severity of 'hint' or higher found!
exit=0
```

Second opinion:

```powershell
npx -y @redocly/cli@latest lint api/API_SAP_Source.yaml api/API_FinSight_Destination.yaml --extends=minimal
```

```text
validating api\API_SAP_Source.yaml...
api\API_SAP_Source.yaml: validated in 170ms
validating api\API_FinSight_Destination.yaml...
api\API_FinSight_Destination.yaml: validated in 159ms
Woohoo! Your API descriptions are valid.
```

## 4. Result

| Severity | `API_SAP_Source.yaml` | `API_FinSight_Destination.yaml` |
|---|---|---|
| Error | 0 | 0 |
| Warning | 0 | 0 |
| Info | 0 | 0 |
| Hint | 0 | 0 |

## 5. Issues found and fixed during authoring

| # | Rule | Problem | Fix |
|---|---|---|---|
| 1 | `oas3-valid-media-example`, `oas3-valid-schema-example` | SAP keys with leading zeros such as `0090000456` and `00087` were written as unquoted YAML scalars and parsed as integers by the YAML 1.2 parser | All numeric-looking strings are now quoted in the YAML |
| 2 | `oas3-valid-media-example` | `KHINR` example `MCCA_PL01_PRD` was longer than CHAR 12 | Hierarchy node renamed `PL01_PROD` |
| 3 | `oas3-valid-media-example` | `nullable: true` next to `allOf` (no `type`) is not allowed in OpenAPI 3.0 | `errorCode` / `error` are now optional properties, left out of the payload when empty |
| 4 | (design change, not a lint finding) | Destination field names differed from the canonical mapping specification `mappings/MAP_All_Domains_v1.md` | Request schemas rebuilt from the mapping target fields (section 7); nullable sub-objects (`gst`) are declared `nullable` on the referenced schema itself, so no `allOf` + `nullable` is needed. Spectral confirmed the number-typed amount examples (a deliberately string-typed `amountLC` in a test copy was reported as `oas3-valid-media-example` error) |

## 6. Postman collection checks

| Check | Result |
|---|---|
| `api/postman/FDE-9B_Integration.postman_collection.json` against the official Postman v2.1.0 collection JSON schema (Python `jsonschema`) | 0 errors |
| JSON parse of the collection, of all 61 saved response bodies and of all 14 raw request bodies (after `{{variable}}` substitution) | 0 errors |
| JavaScript syntax of all 34 pre-request/test scripts (`new Function()` in Node.js) | 0 syntax errors |
| Batch Idempotency-Key computed with the pre-request script logic for each of the 12 DST batch bodies | 12/12 equal the spec values (DST-001 `7b658369...3d23`) |
| Record `tenantId` in every Postman body (16 records in 12 batch bodies + 2 PUT bodies) | `{{tenantId}}`, so it always equals the path tenant (`TNT-MER-MC01-SBX` in the sandbox) |
| `api/postman/FDE-9B_Sandbox.postman_environment.json` | Valid JSON, 11 variables (secrets typed `secret`, empty) |
| Collection size | 30 requests, 61 saved responses (every Appendix B code appears in at least one) |

## 7. Mapping specification cross-check

The mapping specification `mappings/MAP_All_Domains_v1.md` is canonical for target field names. A script
(`xcheck_mapping_vs_spec.py`, kept with the spec generators outside the repository) parses the "Target field" column
of all 125 mapping rows, expands the shorthand (`gst.sgst` relative to the row object, bare names inheriting the
previous parent, `hierarchy.level1 .. level7`, `pricingConditions[] {...}`), adds the common fields of rules CR-01
(`tenantId`, `companyCode`) and CR-02 (8 `lineage.*` fields) to each of the 12 objects, and resolves every path in the
request schema of that object (following `$ref`/`allOf`/array items). Types are compared with the target side of the
"Data type (src -> tgt)" column where it aligns one-to-one with the fields of the row (decimal -> `number`,
integer -> `integer`, boolean -> `boolean`, date / date-time -> `string` with that format, enum -> `string` + `enum`,
array -> `array`), and by a field-name rule otherwise (`...LC`/`...Qty` -> number, `is...` -> boolean, `...Date` -> date).

```text
Mapping rows parsed: 125
Target field paths (incl. common CR-01/CR-02 fields per object): 404
Present in spec schema: 404/404 = 100.0%
Type-checked: 404/404 paths (260 from the mapping data-type column or CR rules, 144 by field-name rule), compatible: 404/404
Per object: journalEntry 47, payable 44, receivable 45, costCentre 32, profitCentre 28, materialValuation 28, purchaseOrder 43, salesOrder 31, fixedAsset 29, bankTransaction 31, budgetActual 22, inventoryPosition 24
```

The `.xlsx` copy of the mapping has the same Mapping ID -> Target field values as the `.md` (125 rows, 0 differences).

Reverse check (spec fields that no mapping row populates), all optional:

| Object | Fields | Reason kept |
|---|---|---|
| all 12 | `lineage.sourceEndpoint`, `lineage.sourceObject`, `lineage.extractedAt` | Extra lineage detail for audit queries |
| `costCentre`, `profitCentre` | `hierarchy.version` | Hierarchy version hash used to skip unchanged hierarchies (D3 s.6) |
| `profitCentre` | `hierarchy.isOrphan` | Produced by the same flattening algorithm as MAP-CC-009 |
| `budgetActual` | `fiscalYear`, `adjustmentPeriod` | `fiscalPeriod` alone is ambiguous; same rules as MAP-GL-015 / MAP-GL-011 |

Protocol fields outside the domain objects are also kept: the record wrapper (`idempotencyKey`, `changeType`) and the
batch envelope (`batchId`, `sourceSystem`, `domain`, `recordCount`, `extractedAt`, `callbackUrl`).

## 8. How to re-run

1. From the repository root run the two commands in section 3 (Node.js 18+; `npx` downloads Spectral on first use).
2. CI suggestion (D8 runbook): add the Spectral command as a pull-request check that fails on `--fail-severity warn`.
