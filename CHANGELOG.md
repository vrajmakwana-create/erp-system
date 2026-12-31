# Changelog

Progress by project day, following the 15-day plan in Part D of the brief.
Add the calendar date to each heading when you commit that day's work.

## Day 1: Discovery, repository setup and requirements
- Added README.md with project overview, deliverable index and repository structure.
- Added `docs/D0_Requirements_v1.md`: business objectives, scope, stakeholder matrix for the 6 personas, 12 source data domains with SAP tables and extraction frequencies, 27 functional and 26 non-functional requirements, constraints, assumptions and KPIs.
- Started the system context diagram (C4 Level 1).

## Day 2: Integration architecture (C4 Levels 1-3)
- Completed C4 L1 system context and L2 container diagrams (Mermaid + Draw.io).
- Added C4 L3 component diagrams for the Extraction Agent, Transformation Engine and Loader.
- Added network architecture (Pune DC, MPLS, Direct Connect, AWS VPC) and deployment architecture diagrams.
- Added `docs/D1b_Technology_Stack_Justification_v1.md` with alternatives considered and rejected, and a cost estimate.

## Day 3: Data flow and sequence diagrams
- Added 4 data flow diagrams: real-time ODP delta, batch extraction, error handling and retry, reconciliation and audit.
- Added 4 sequence diagrams: happy path, error with retry and DLQ, reconciliation mismatch, OAuth token refresh.
- Added `docs/D1a_Risk_Register_v1.md` (17 risks).
- Completed `docs/D1_Integration_Architecture_v1.md` (D1).

## Day 4: API specification, source endpoints (SAP)
- Added `api/API_SAP_Source.yaml` with SRC-001..SRC-012: delta parameters, paging, auth, rate limits, example payloads, error schemas.
- Added Postman collection folder for SAP source endpoints.

## Day 5: API specification, destination endpoints (FinSight)
- Added `api/API_FinSight_Destination.yaml` with DST-001..DST-012, OAuth 2.0 client credentials and scopes, idempotency, rate-limit headers, webhook callbacks and all Appendix B error codes.
- Added Spectral ruleset and `api/LINT_REPORT.md` (0 errors, 0 warnings).
- Completed `docs/D2_API_Specification_v1.md` (D2).

## Day 6: Data mapping, domains 1-5
- Added mapping template and GL, AP, AR, Cost Centre and Profit Centre mappings, with composite keys, ageing buckets, dunning, credit limits and hierarchy flattening.
- Documented currency conversion and fiscal period (V3, April-March) mapping logic.

## Day 7: Data mapping, domains 6-10 and advanced patterns
- Added Material Ledger, Purchase Order, Sales Order, Fixed Asset and Bank Statement mappings, plus Budget and Inventory.
- Completed 125 mappings in `mappings/MAP_All_Domains_v1.md` and `.xlsx`.
- Completed `docs/D3_Data_Transformation_Specification_v1.md` (D3), including the GSTIN quarantine workflow.

## Day 8: Error handling and retry framework
- Added error taxonomy (4 categories, 10 classes) and the error code registry covering Appendix B and Appendix J (74 codes).
- Specified exponential backoff with jitter, retry budget, circuit breaker state machine, bulkheads, timeouts and DLQ with replay.
- Completed `docs/D4_Error_Handling_Retry_Framework_v1.md` (D4).

## Day 9: Reconciliation and data quality
- Specified completeness, accuracy, timeliness and consistency reconciliation with tolerances and control totals.
- Added batch, daily and monthly audit report specifications and 43 data quality rules.
- Completed `docs/D5_Reconciliation_and_Data_Quality_v1.md` (D5).

## Day 10: Monitoring and alerting
- Specified the 12 dashboard panels from Appendix F, metrics catalogue, structured logging standard and tracing.
- Added 34 alert rules with severities P1-P4 and automated actions.
- Added working artefacts in `monitoring/`: Grafana dashboard JSON, Prometheus alert rules, Alertmanager routes, log JSON schema.
- Completed `docs/D6_Monitoring_Alerting_Specification_v1.md` (D6).

## Day 11: Integration testing plan
- Added 38 test scenarios (25 mandatory + 13 additional) in `tests/`, with test data requirements and traceability matrix.
- Added pytest suite for reference transformations (79 tests) and a k6 load test sketch.
- Completed `docs/D7_Integration_Testing_Plan_v1.md` (D7).

## Day 12: Deployment runbook and rollback
- Added pre-deployment checklist (24 items), 22 timed deployment steps with commands, wave plan, historical load, post-deployment checks, rollback decision matrix and incident runbooks RB-01..RB-17.
- Completed `runbooks/D8_Deployment_Runbook_v1.md` (D8).

## Day 13: Stakeholder communication
- Added CFO executive summary, client IT technical handoff, platform engineering design review and stakeholder communication plan (incl. decision memo DM-01).
- Completed D9.

## Day 14: Quality assurance and cross-reference check
- Aligned FinSight API field names with the mapping specification (404/404 target fields match).
- Reconciled error codes, rate quotas, RFC session budget and runbook anchors across documents.
- Added `tools/check_consistency.py` (0 undefined references).
- Re-exported all diagrams as PNG and SVG; added Draw.io sources for L3, network and deployment diagrams.
- Added `docs/QA_Checklist_Day14_v1.md`.

## Day 15: Final submission and presentation
- Added 14-slide presentation deck and defence Q&A preparation.
- Built consolidated submission PDFs and Excel file in `submission/` (`tools/build_pdf.mjs`).
- Repository transfer to `@ZethetaIntern` (to do).

## Runnable local simulation (bonus: working code)
- Added `sim/`: mock SAP Gateway (SRC-001 ODP delta over OData), mock FinSight (DST-001, OAuth 2.0, idempotency, rate limits, all Appendix B error codes) and the four pipeline workers (extraction agent, transformation engine, loader, reconciliation service) for the GL domain.
- Runs without Docker on local PostgreSQL: three databases (`sap_mock`, `finsight_mock`, `integration`); a Postgres queue table with the Kafka topic names stands in for Amazon MSK.
- Implements 20 GL data quality rules (DQ-001..026, DQ-039), MAP-GL mappings validated against the DST-001 Pydantic contract, the D4 retry and circuit breaker policy, DLQ and replay, Appendix D batch reports, D6 metric names and the 12-field JSON log.
- Added `run_all.ps1` / `stop_all.ps1`, `python -m sim.cli` (seed data, inject faults, status, DLQ replay) and `monitoring/prometheus.local.yml`.
- Added `tests/sim/`: 21 end-to-end scenarios mapped to D7 IDs plus unit tests. `tests/automation/transform_reference.py` now re-exports `sim/common/transforms.py`, so tests and pipeline share one implementation.

## Code cleanup
- The simulation now uses new databases `fde_sap`, `fde_finsight`, `fde_integration` (tests: `fde_*_test`). The old databases are left untouched.
- Removed columns that were written but never read: `delta_tokens.domain/last_success_at/updated_at`, `batch_runs.report` (the report is in `reports/recon/`), `load_calls.counts`, `acdoca_log.created_at`, `journal_entries.created_at/updated_at`.
- Moved finance checks the pipeline never calls from `sim/common/transforms.py` to `tests/automation/finance_checks.py`; removed `transform_reference.py` and the unused `OUTPUT_TAX_CODES`.
- Renamed `sim/common/guardrails.py` to `sim/common/time_windows.py`; `today_ist` moved there so the transformer no longer imports from the mock SAP.
- Readability pass over `sim/` and `tests/`: plain-English names and comments, long functions split into named steps, duplicated helpers merged. Behaviour unchanged (all 293 tests pass).
- Added `sim/README.md`, a guide to the code layout.

## Mock SAP: all 12 sources
- Mock SAP now serves SRC-002 to SRC-012 next to the GL: AP and AR items with clearing, cost and profit centres with hierarchy paths, material ledger, purchase and sales orders, fixed asset depreciation, bank statements, budget vs actual and inventory. Paths, entity types, keys and fields follow `api/API_SAP_Source.yaml`.
- One new table per source in `fde_sap` (`bsik_bsak_log`, `bsid_bsad_log`, `csks_log`, `cepc_log`, `ckmlcr_log`, `ekpo_log`, `vbap_log`, `anlp_log`, `febep_log`, `cosp_coss`, `mard_log`). The delta sources use the same append-only change log and delta tokens as `acdoca_log`; SRC-011 is a full extraction without delta tokens.
- Added `POST /admin/sources/generate` and `python -m sim.cli generate-sources`; `/admin/stats` now reports every source. Run `sim.cli init-db` once to create the new tables (existing data is kept).
- Added `tests/sim/test_sources.py`: generated records are checked against the spec schemas, plus business rules and the OData paging, delta, filter and auth behaviour (45 tests). The pipeline workers and mock FinSight still cover GL only.
- `api/postman/FDE-9B_LocalSim.postman_collection.json` (built by `tools/build_postman_local.py`): new folder "2b" with initial load, next page and next changes for each of SRC-002 to SRC-012 (full read and the 400 for a delta token on SRC-011), and a "Generate data for SRC-002..012" request in folder 1. Each source keeps its own `deltaToken_<name>` / `skipToken_<name>` environment variables.

## All 12 destinations and the flow for every domain
- Mock FinSight now serves DST-002 to DST-012 (`sim/mock_finsight/domain_api.py`): the 11 batch endpoints and the cost/profit centre PUTs, with the same OAuth scopes, tenant lock, rate limit, faults, Idempotency-Key replay and cross-tenant guard as DST-001. Contracts are Pydantic models in `sim/domain_contracts.py`. New tables `domain_records` and `domain_record_keys`; `record_results.business_key` widened to 80 characters (`sim.cli init-db` applies it).
- New package `sim/domains`: extract, transform, load and reconcile for SRC-002..SRC-012, using the GL's SAP client, FinSight client, queue, delta-token and batch tables. Mappings and DQ checks follow `MAP_All_Domains_v1.md` (GSTIN check digit, ageing buckets, hierarchy flattening, DQ-031 bank balance, DQ-038 asset values, DQ-018 budget cost centres). `python -m sim.domains` runs it in a loop (metrics on 9105, started by `run_all.ps1`); `python -m sim.cli run-domains` runs one cycle. `status` lists every delta token.
- Mock SAP supplier and customer GSTINs now have valid check characters, except one supplier (Sabarmati Power Services) that is wrong on purpose and arrives as `INVALID_QUARANTINED`. FX rates and asset lives moved to `reference_data.py`.
- The GL reconciler now only picks GL batches. `FinSightClient` takes the OAuth scopes and the target resource as parameters (defaults unchanged).
- Added `tests/sim/test_domains.py` (18 tests): mapping rules, all 11 domains end to end, deltas and idempotent resends, a reconciliation break, a FinSight 500 that ends in the DLQ, contract checks and the PUT. 356 tests pass.
- Postman: folder "4b" with one request per destination DST-002..DST-012 and the cost centre PUT; the folder 3 token now asks for every scope.

## One command for all 12 sources
- `sim.cli generate` now creates data for all 12 sources: `--docs` GL documents and `--docs` business events per other source (`--count` overrides the second). `--sources gl,ap,SRC-010` picks sources; the GL-only options (`--bad-count`, `--reversal-ratio`, ...) apply to the GL.
- `sim.cli run-once` now runs the cycle for all 12 sources and takes the same `--sources`. `generate-sources` and `run-domains` remain as shortcuts for the 11 non-GL sources.

## One FinSight table for all 12 destinations
- Journal entry lines (DST-001) are now stored in `domain_records` with `domain = 'gl'` and `business_key` = lineItemId, like the other 11 destinations. Their idempotency keys moved to `domain_record_keys`. The tables `journal_entries` and `record_keys` are gone; `sim.cli init-db` moves existing rows across and then drops them. The DST-001 API, control totals, tamper and delete-document behave as before.

## Tier-based extraction schedule (section 7.4)
- Each source has a `Schedule` (`sim/common/time_windows.py`) taken from `api/API_SAP_Source.yaml`: Tier 1 and 2 run every 30 minutes at their own minute offset (GL :00, AP :03, AR :06, bank :09, ML :12, PO :15, SO :18, inventory :21, and 30 minutes later), so they do not all call SAP at once. Tier 3 (profit centres, cost centres, fixed assets, budget) runs once a day from 05:00 IST in that order; each step waits (`waiting_for_<source>`) until the one before it ran that day and its batch is settled. A source runs once per slot (`waiting_for_slot`); the 30-minute ODP interval still applies.
- `--ignore-interval` is now an on-demand run that skips the slots too. `EXTRACT_SCHEDULE=false` turns the slots off (the tests do this). `sim.cli status` shows the schedule and next run of every source. Profit centres now come before cost centres in the domain order.
- Added `tests/sim/test_schedule.py` (11 tests): spec offsets, slot maths, the 10:00/10:03/10:06/10:09 example, once per slot, the 05:00 daily run and the Tier 3 order. 367 tests pass.

## Tier priority
- The domain pipeline processes domains in tier order (Tier 1 AP, AR, bank; then Tier 2; then Tier 3 in dependency order) and drains each one before the next, so after a pause Tier 1 data reaches FinSight first (D4 "Drain"). The GL has its own workers and runs in parallel.
- Drain ramp: in the 15 minutes after FinSight maintenance (first Sunday 06:00-06:15 IST) both loaders work at half rate: half the messages per pass and half the records per call.
- Catch-up extraction starts at 04:45 IST (D0 CON-01, D2): 04:30-04:45 is the `catchup_grace` pause, reported by `integration_domain_paused`.
- Metrics: `integration_freshness_sla_seconds{domain, tier}` for all 12 domains (2700 / 3600 / 86400 s, D6), `integration_odp_last_successful_delta_timestamp_seconds{domain, provider}` from both extractors, and `integration_last_successful_load_timestamp_seconds` now also from the domain loader. `sim.cli status` shows each domain's age against its tier SLA (OK / LATE).
- 12 more tests in `tests/sim/test_schedule.py`, including Tier 1 loading first at half rate after FinSight maintenance. 379 tests pass.

## One terminal window
- `run_all.ps1` opens all 7 services as tabs of one Windows Terminal window (`wt.exe`) instead of 7 PowerShell windows. `-Windows` keeps the old behaviour and is used automatically when `wt.exe` is missing; `-DryRun` prints what would start. Each tab writes its process id to `.run\<name>.pid`, which `stop_all.ps1` uses (it still understands the old `.pids` file).
- The single-stage commands `sim.cli extract`, `transform`, `load` and `reconcile` now cover all 12 sources (they were GL only) and take `--sources`. A source that is skipped by its schedule now logs why and when it runs next (`extract.run.waiting`).
