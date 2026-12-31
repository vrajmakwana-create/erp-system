# sim: the runnable pipeline for all 12 domains

This folder is a small, working version of the integration. It moves data from a fake SAP system to a
fake FinSight system for all 12 sources (SRC-001 to SRC-012) and their destinations (DST-001 to DST-012).
Setup and run commands are in the [root README](../README.md#run-the-simulation-locally-no-docker).

- The General Ledger (SRC-001 -> DST-001) has four separate workers (`extractor/`, `transformer/`,
  `loader/`, `reconciler/`) and the most detailed rules: 20 data quality rules, document balancing,
  Appendix D reports, DLQ replay.
- The other 11 domains (SRC-002..SRC-012 -> DST-002..DST-012) run through `domains/`: one process with the
  same four stages per domain, the same SAP client, FinSight client, retry rules, queue and token handling.

## How data flows

```
mock SAP ──► extractor ──► sap.raw.gl.v1 ──► transformer ──► finsight.ready.gl.v1 ──► loader ──► mock FinSight
                                                  │                                     │
                                                  ├─► beq.gl.v1 (bad data, quarantined) └─► dlq.gl.v1 (load failed)
                                                  └─► dlq.gl.v1 (cannot be processed)

reconciler: compares SAP totals with FinSight totals per batch, writes reports/recon/<batch>.md/.json,
            and only then commits the SAP delta token so the next run reads new changes.
```

The other domains use the same shape with their own topics, for example
`sap.raw.ap.v1 -> finsight.ready.ap.v1 -> POST /payables:batch`, plus `beq.ap.v1` and `dlq.ap.v1`.

The arrows between workers are queue topics. In production they are Kafka topics; here each
message is a row in the `message_queue` table of the `fde_integration` database.

## Folder layout

| Path | What it does |
|---|---|
| `common/` | Code shared by all workers. |
| `common/config.py` | All settings, read from `.env`. |
| `common/db.py` | Creates database engines and tables. |
| `common/models.py` | Tables of `fde_integration`: the queue, delta tokens, batches, load calls. |
| `common/queue.py` | The message queue: `publish`, `claim`, `ack`, `release`. |
| `common/transforms.py` | Pure conversion functions: SAP dates, fiscal periods, keys, rounding. |
| `common/reference_data.py` | Fixed master data: company codes, tenants, chart of accounts, cost centres. |
| `common/time_windows.py` | When SAP may be called: batch window, 04:45 catch-up, maintenance, the FinSight drain ramp, IST date helpers and the tier `Schedule` (slot offsets, Tier 3 daily 05:00). |
| `common/resilience.py` | Circuit breaker and retry waits. |
| `common/errors.py` | Error codes and their categories. |
| `common/logs.py`, `common/metrics.py` | JSON logs and Prometheus metrics. |
| `common/runtime.py` | Bundles settings, DB engine, logger and breakers for one worker. |
| `contracts.py` | Pydantic models of the FinSight journal entry API (the target format). |
| `domain_contracts.py` | Pydantic models of DST-002..DST-012 and, per domain, resource path, scope and business key. |
| `domains/registry.py` | The 11 other domains: SAP path and keys, topics, batch prefix, how records group into messages. |
| `domains/mapping.py` | SAP -> FinSight mapping and data quality checks per domain (MAP_All_Domains_v1.md). |
| `domains/extract.py`, `transform.py`, `load.py`, `reconcile.py` | The four stages for those domains; `pipeline.py` runs them, `python -m sim.domains` in a loop. |
| `extractor/` | Reads changed GL lines from SAP (OData delta) and publishes one message per document. |
| `transformer/` | Checks data quality (`dq.py`), maps SAP fields to FinSight fields (`mapping.py`), routes each document (`worker.py`). |
| `loader/` | Sends documents to FinSight in batches (`worker.py`) with OAuth and retries (`client.py`). |
| `reconciler/` | Compares source and target totals, writes the batch report, commits the delta token. |
| `mock_sap/` | Fake SAP OData service with its own database `fde_sap`; `generator.py` creates GL documents. |
| `mock_sap/sources.py` | The other 11 SAP sources (SRC-002 to SRC-012): OData path, key fields, table, generator. |
| `mock_sap/source_generators.py` | Creates records for those sources: AP/AR items, master data, orders, assets, bank, budget, stock. |
| `mock_finsight/` | Fake FinSight API with its own database `fde_finsight`; `domain_api.py` holds DST-002..DST-012. |
| `cli.py` | Operator commands: create tables, generate data, inject faults, status, DLQ replay. |

Each worker folder has a `worker.py` with a `run_once` function (one pass of work) and a
`__main__.py` that calls it in a loop, so `python -m sim.loader` starts the loader.

## Follow one document

1. `cli.py generate` asks mock SAP to post documents (`mock_sap/app.py`, `generator.py`).
2. `extractor/worker.py: run_once` downloads the changes and publishes them to `sap.raw.gl.v1`.
3. `transformer/worker.py: run_once` runs `dq.check_document`, then `mapping.map_document`, and
   publishes to `finsight.ready.gl.v1` (or parks the document in `beq.gl.v1` / `dlq.gl.v1`).
4. `loader/worker.py: run_once` groups documents per tenant and calls `client.post_batch`.
5. `reconciler/worker.py: run_once` checks the batch and commits the delta token.

Reading the files in this order is the quickest way to understand the code.

## Databases

| Database | Used by | Tables |
|---|---|---|
| `fde_sap` | mock SAP | `acdoca_log`, `number_ranges` (GL); one table per other source, see below |
| `fde_finsight` | mock FinSight | `oauth_tokens`, `batch_requests`, `finsight_batches`, `record_results`, `domain_records` and `domain_record_keys` (records of all 12 destinations, `domain` = gl, ap, ..., inventory) |
| `fde_integration` | the workers and the CLI | `message_queue`, `delta_tokens`, `batch_runs`, `load_calls` (all domains) |

Tests use copies with a `_test` suffix (for example `fde_sap_test`), so running them never
touches your local data.

### Mock SAP sources and their destinations

Fill all 12 sources with `python -m sim.cli generate --docs 20` (`--sources` picks some), then move them
to FinSight with `python -m sim.cli run-once --ignore-interval` (or let `run_all.ps1` workers run).
Each `*_log` table works like `acdoca_log`: one row per version of a record, `data` holds the SAP fields.

| Source | Name | Table | OData entity set | Destination | Generated events |
|---|---|---|---|---|---|
| SRC-001 | GL | `acdoca_log` | `ZFI_GL_JOURNALENTRY_ODP_SRV/FactsOfJournalEntryItem` | DST-001 `/journal-entries:batch` | journal entries (`sim.cli generate`) |
| SRC-002 | `ap` | `bsik_bsak_log` | `ZFI_AP_OPENITEM_ODP_SRV/FactsOfSupplierOpenItem` | DST-002 `/payables:batch` | supplier invoices, payments that clear them |
| SRC-003 | `ar` | `bsid_bsad_log` | `ZFI_AR_OPENITEM_ODP_SRV/FactsOfCustomerOpenItem` | DST-003 `/receivables:batch` | customer invoices, incoming payments |
| SRC-004 | `costcentre` | `csks_log` | `ZCO_COSTCENTER_ODP_SRV/AttrOfCostCenter` | DST-004 `/cost-centres:batch`, PUT | initial master, new cost centres, new person responsible |
| SRC-005 | `profitcentre` | `cepc_log` | `ZCO_PROFITCENTER_ODP_SRV/AttrOfProfitCenter` | DST-005 `/profit-centres:batch`, PUT | initial master, new profit centres, new person responsible |
| SRC-006 | `matledger` | `ckmlcr_log` | `ZCO_MATLEDGER_ODP_SRV/FactsOfMaterialLedgerValuation` | DST-006 `/material-valuations:batch` | current period valuation, stock and price changes |
| SRC-007 | `po` | `ekpo_log` | `ZMM_PURCHASEORDER_ODP_SRV/FactsOfPurchaseOrderItem` | DST-007 `/purchase-orders:batch` | new orders, goods receipts, deletion flags |
| SRC-008 | `so` | `vbap_log` | `ZSD_SALESORDER_ODP_SRV/FactsOfSalesOrderItem` | DST-008 `/sales-orders:batch` | new orders, deliveries, rejections |
| SRC-009 | `fixedasset` | `anlp_log` | `ZFI_FIXEDASSET_ODP_SRV/FactsOfFixedAssetValue` | DST-009 `/fixed-assets:batch` | monthly depreciation, new acquisitions |
| SRC-010 | `bank` | `febep_log` | `ZFI_BANKSTATEMENT_ODP_SRV/FactsOfBankStatementItem` | DST-010 `/bank-transactions:batch` | daily statements whose balances chain |
| SRC-011 | `budget` | `cosp_coss` | `ZCO_BUDGETACTUAL_SRV/FactsOfCOBudgetActual` | DST-011 `/budget-actuals:batch` | plan and actual per period (full extraction, no delta) |
| SRC-012 | `inventory` | `mard_log` | `ZMM_INVENTORY_ODP_SRV/FactsOfMaterialStock` | DST-012 `/inventory-positions:batch` | stock per storage location, goods movements |

The sources are generated independently: an AP invoice in `bsik_bsak_log` has no matching GL lines in
`acdoca_log`. Master data (vendors, customers, materials, assets) is fixed in `source_generators.py`.

### How the 11 domains differ from the GL

- **Unit of a message**: one record, except purchase and sales orders (all items of an order), bank
  statements (all lines of a statement, so DQ-031 can check the balance) and budget (the plan and actual rows
  of one cost centre, cost element and period become one FinSight record).
- **Idempotency-Key** = SHA-256(`S4H|domain|businessKey|contentHash`). The mock sources have no change
  sequence like `ZZ_CHANGE_SEQ`, so the content decides: an unchanged resend is UNCHANGED in FinSight.
- **Reconciliation** compares, per record, a control value computed from the SAP fields (for example DMBTR
  signed by SHKZG, KWBTR signed by EPVOZ) with the stored FinSight value; master data is checked for presence.
- **Simplifications** where the mock source lacks fields: no MSME flag (`NONE`), no credit limit, no invoice
  history for GR/IR, sales order stage from the overall status only, material type from the number prefix.
- **Not built for these domains**: DLQ replay (`sim.cli dlq replay` is GL only) and bad-data injection in
  the generators. Their DQ rules are covered by unit tests in `tests/sim/test_domains.py`.

## Naming

- Python: `snake_case` for functions and variables, `PascalCase` for classes, `UPPER_CASE` for constants.
- SAP field names (`RBUKRS`, `HSL`, `DRCRK`, ...) and FinSight JSON keys (`companyCode`, `amountLC`, ...)
  keep their original spelling because they are external data formats. Variables that hold them use
  English names, for example `company_code = line["RBUKRS"]`.
- Error codes (`ERR-LOAD-015`) and data quality rule IDs (`DQ-022`) appear in logs and reports and
  match the design documents in `docs/`.
