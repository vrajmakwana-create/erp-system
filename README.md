# FDE-9B: Custom API Integration between SAP S/4HANA and Zetheta FinSight

| | |
|---|---|
| Project code | 493560B |
| Repository | `FDE-9B-VinetKakadea-{BatchID}` |
| Author | Vinet Kakadea, Forward Deployed Engineer (simulation) |
| Client (simulated) | Meridian Manufacturing Ltd. (7 plants, company codes MC01, MC02, MC03) |
| Source system | SAP S/4HANA 2023 FPS02 (on-premise, Pune data centre) |
| Target system | Zetheta FinSight 4.2 (AWS ap-south-1, Mumbai) |

## Problem

Meridian's CFO sees financial data with a 24-hour delay because SAP runs in nightly batch mode. This repository contains the design for an integration that moves SAP financial data into FinSight within 45 minutes (P95) for GL, AP, AR and bank statements. The design stays within the client's constraints: the SAP batch window, a 50-connection RFC limit, a 30-minute ODP delta limit, 25% of network bandwidth, and RBI data localisation.

## Solution in one paragraph

An extraction agent in the Pune data centre pulls ODP deltas from SAP OData services every 30 minutes per provider and sends them over MPLS and AWS Direct Connect to Amazon MSK (Kafka) in Mumbai. A transformation engine on EKS validates, enriches and maps the records (125 field mappings across 12 domains). A loader then posts them to FinSight with OAuth 2.0, idempotency keys and rate limiting. Failed records go to a dead letter queue with replay. A reconciliation service proves completeness and accuracy every batch, day and month. Prometheus, Grafana, OpenSearch and PagerDuty provide monitoring and alerting. All components run in India.

## Deliverables

| # | Deliverable | File(s) |
|---|---|---|
| D0 | Requirements | [docs/D0_Requirements_v1.md](docs/D0_Requirements_v1.md) |
| D1 | Integration Architecture | [docs/D1_Integration_Architecture_v1.md](docs/D1_Integration_Architecture_v1.md), [risk register](docs/D1a_Risk_Register_v1.md), [technology stack](docs/D1b_Technology_Stack_Justification_v1.md), [diagrams/](diagrams/) |
| D2 | API Specification | [docs/D2_API_Specification_v1.md](docs/D2_API_Specification_v1.md), [api/API_SAP_Source.yaml](api/API_SAP_Source.yaml), [api/API_FinSight_Destination.yaml](api/API_FinSight_Destination.yaml), [Postman collection](api/postman/), [lint report](api/LINT_REPORT.md) |
| D3 | Data Transformation Specification | [docs/D3_Data_Transformation_Specification_v1.md](docs/D3_Data_Transformation_Specification_v1.md), [mappings/MAP_All_Domains_v1.md](mappings/MAP_All_Domains_v1.md) (+ .xlsx) |
| D4 | Error Handling & Retry Framework | [docs/D4_Error_Handling_Retry_Framework_v1.md](docs/D4_Error_Handling_Retry_Framework_v1.md) |
| D5 | Reconciliation & Data Quality | [docs/D5_Reconciliation_and_Data_Quality_v1.md](docs/D5_Reconciliation_and_Data_Quality_v1.md) |
| D6 | Monitoring & Alerting | [docs/D6_Monitoring_Alerting_Specification_v1.md](docs/D6_Monitoring_Alerting_Specification_v1.md), [monitoring/](monitoring/) |
| D7 | Integration Testing Plan | [docs/D7_Integration_Testing_Plan_v1.md](docs/D7_Integration_Testing_Plan_v1.md), [tests/](tests/) |
| D8 | Deployment Runbook | [runbooks/D8_Deployment_Runbook_v1.md](runbooks/D8_Deployment_Runbook_v1.md) |
| D9 | Stakeholder Communication | [plan](stakeholder/D9_Stakeholder_Communication_Plan_v1.md), [CFO summary](stakeholder/D9a_Executive_Summary_CFO_v1.md), [IT handoff](stakeholder/D9b_Technical_Handoff_Client_IT_v1.md), [platform design review](stakeholder/D9c_Technical_Design_Review_Platform_Engineering_v1.md) |
| - | QA checklist (Day 14) | [docs/QA_Checklist_Day14_v1.md](docs/QA_Checklist_Day14_v1.md) |
| - | Oral defence (Day 15) | [presentation deck (.pptx)](presentation/493560B_VinetKakadea_Presentation.pptx), [outline](presentation/Presentation_Outline.md), [Q&A prep](presentation/Defence_QA_Prep.md) |

## Key numbers

| Item | Value |
|---|---|
| Source endpoints / destination endpoints | 12 (SRC-001..012) / 12 (DST-001..012) |
| Field mappings | 125 across 12 domains |
| Data quality rules | 43 (DQ-001..043) |
| Error codes / error classes | 74 / 10 |
| Dashboard panels / alert rules | 12 / 34 |
| Test scenarios | 38 (25 mandatory + 13 additional) |
| Freshness SLA (P95) | Tier 1 <= 45 min, Tier 2 <= 60 min, Tier 3 by 07:00 IST |

## Working artefacts (bonus)

| Artefact | How to check |
|---|---|
| OpenAPI 3.0.3 specs | `npx -y @stoplight/spectral-cli lint api/API_SAP_Source.yaml api/API_FinSight_Destination.yaml --ruleset api/.spectral.yaml` gives 0 errors, 0 warnings |
| Postman collection | Import `api/postman/*.json` into Postman |
| Grafana dashboard | Import `monitoring/grafana_dashboard_integration_overview.json` |
| Prometheus alerts / Alertmanager | `promtool check rules monitoring/prometheus_alert_rules.yaml`, `amtool check-config monitoring/alertmanager_routes.yaml` |
| Transformation unit tests | `python -m pip install -r tests/automation/requirements.txt` then `python -m pytest tests/automation -q` |
| Load test sketch | `k6 run tests/automation/k6_load_test.js` (needs a FinSight sandbox) |
| Cross-reference checker | `python tools/check_consistency.py` reports any undefined ERR/DQ/ALR/TST/... IDs |

## Run the simulation locally (no Docker)

The `sim/` package ([guide](sim/README.md)) is a working version of the integration for all 12 domains (SRC-001..SRC-012 to DST-001..DST-012) that runs on a laptop with local PostgreSQL. Mock SAP and mock FinSight follow the OpenAPI specs in `api/`; the pipeline in between applies the D3 mappings, D4 retries, D5 rules and reconciliation, and exports D6 metrics. The GL has four separate workers; the other 11 domains run in one process (`sim/domains`) with the same stages.

```
mock SAP (:8001) -> extractor -> sap.raw.gl.v1 -> transformer -> finsight.ready.gl.v1 -> loader -> mock FinSight (:8002)
                                                      |-> beq.gl.v1 (quarantine)          |-> dlq.gl.v1
                     reconciler: SAP control totals vs FinSight control totals -> commits the delta token

the same for ap, ar, costcentre, profitcentre, matledger, po, so, fixedasset, bank, budget, inventory:
mock SAP -> sap.raw.<domain>.v1 -> finsight.ready.<domain>.v1 -> DST-002..DST-012   (python -m sim.domains)
```

| Production design | Local simulation |
|---|---|
| SAP S/4HANA Gateway, ODP | `sim/mock_sap` (FastAPI + database `fde_sap`, append-only change log as ODQ) |
| Zetheta FinSight | `sim/mock_finsight` (FastAPI + database `fde_finsight`) |
| Amazon MSK (Kafka) topics | `message_queue` table in database `fde_integration`, same topic names, `FOR UPDATE SKIP LOCKED` consumers |
| `integration_control` (delta tokens, batch registry) | tables `delta_tokens`, `batch_runs`, `load_calls` in database `fde_integration` |
| Airflow schedule, blackout calendar | worker loops + `sim/common/time_windows.py` (01:00-04:30 IST, SAP and FinSight maintenance, 30 min ODP interval) |

### One-time setup

```powershell
python -m venv venv
.\venv\Scripts\pip install -r requirements.txt
copy .env.example .env          # then set the PostgreSQL password in the three *_DB_URL lines
psql -U postgres -c "CREATE DATABASE fde_sap;" -c "CREATE DATABASE fde_finsight;" -c "CREATE DATABASE fde_integration;"
.\venv\Scripts\python.exe -m sim.cli init-db
```

### Run

```powershell
.\run_all.ps1                                   # one Windows Terminal window, 7 tabs: 2 mocks + 4 GL workers + domains
.\venv\Scripts\python.exe -m sim.cli generate --docs 200 --bad-ratio 0.05   # data for all 12 SAP sources
.\venv\Scripts\python.exe -m sim.cli status     # delta tokens, queue depth, batches, mock stats
.\stop_all.ps1
```

The extractor follows the tier schedule of `api/API_SAP_Source.yaml`: Tier 1 and 2 sources run every 30 minutes, each at its own minute offset so they never all call SAP at once (GL HH:00/30, AP :03/33, AR :06/36, bank :09/39, material ledger :12/42, PO :15/45, SO :18/48, inventory :21/51). Tier 3 sources run once a day from 05:00 IST in the order profit centres → cost centres → fixed assets → budget; each step waits until the one before it has reconciled. Catch-up after the SAP batch window starts at 04:45. When several domains are waiting, the domain pipeline handles them in tier order (Tier 1 first), and in the 15 minutes after FinSight maintenance the loaders drain at half rate. `sim.cli status` shows each source's schedule, next run and freshness against its tier SLA (45 min, 60 min, 1 day). On top of that, a source is pulled at most once per `EXTRACT_INTERVAL_MINUTES` (30 in `.env.example`, the client limit); `EXTRACT_SCHEDULE=false` turns the slots off. Batch reports in the Appendix D layout are written to `reports/recon/`. Without the worker windows, `python -m sim.cli run-once --ignore-interval` runs one extract-transform-load-reconcile cycle for all 12 sources in a single process (the mocks must be running); `--ignore-interval` makes it an on-demand run that skips the slots and the interval. Both `generate` and `run-once` take `--sources gl,ap,...` to work on some sources only; GL-only options such as `--bad-count` apply to the GL.

### Inject failures (D7 scenarios)

| Scenario | Command | Expected result |
|---|---|---|
| Malformed records (TST-FIN-004) | `sim.cli generate --docs 100 --bad-count 10` | 10 documents in `beq.gl.v1`, 90 loaded, `RECONCILED_WITH_EXCEPTIONS` |
| FinSight 429 (TST-FIN-002) | `sim.cli fs-fault 429 --count 3` | loader honours `Retry-After`, everything loads once |
| FinSight 500 then DLQ replay (TST-FUN-012) | `sim.cli fs-fault 500 --count 3 --tenant TNT-MER-MC01-SBX`, later `sim.cli dlq replay` | MC01 documents go to `dlq.gl.v1` (ERR-LOAD-015), replay loads them, batch becomes `RECONCILED` |
| FinSight 503 / tenant locked (TST-FIN-007) | `sim.cli fs-fault 503 --count 5` or `sim.cli tenant lock TNT-MER-MC02-SBX` | circuit opens, messages wait in the queue, nothing is lost |
| Token expiry (TST-SEC-001) | `sim.cli tokens expire` | loader refreshes the token and retries |
| SAP outage mid-batch (TST-FIN-001) | `sim.cli sap-fault 503 --count 5 --skip 1` | run fails, nothing published, delta token unchanged |
| INR 1.50 break (TST-REC-001) | `sim.cli tamper --tenant TNT-MER-MC01-SBX --line <lineItemId> --delta 1.50` with the reconciler window closed, then start it again | `BREAK` with ERR-RECON-002, delta token not committed |

### Tests

```powershell
.\venv\Scripts\python.exe -m pytest           # unit tests + 21 end-to-end scenarios
```

The end-to-end tests create their own databases (`fde_sap_test`, `fde_finsight_test`, `fde_integration_test`) on the same PostgreSQL server and start the mocks in-process on ports 18001/18002.

### Monitoring (optional)

Download Prometheus and Grafana for Windows (zip files, no installer needed), then run `prometheus.exe --config.file=monitoring\prometheus.local.yml`, add `http://localhost:9090` as a data source in Grafana and import `monitoring/grafana_dashboard_integration_overview.json`. The workers expose `/metrics` on ports 9101-9104 (GL) and 9105 (the other 11 domains) with the D6 metric names.

### Simulation scope

Mock SAP serves all 12 sources (SRC-001 to SRC-012) and mock FinSight all 12 destinations (DST-001 to DST-012), following the OpenAPI specs in `api/`. Every source flows to its destination: the GL through its four workers, the other 11 domains through `sim/domains` (one process, same stages and retry rules; differences are listed in the [sim guide](sim/README.md#how-the-11-domains-differ-from-the-gl)). FinSight processes batches synchronously (status is final when the 202 returns), so the loader polls SUP-02/SUP-03 instead of waiting for webhooks. The mocks' `/admin/*` endpoints are simulation controls and are not part of either API.

## Repository structure

```
api/            OpenAPI specs, Spectral ruleset, lint report, Postman collection
diagrams/       mermaid/ (source), drawio/ (source), png/ (exports)
docs/           D0-D7 documents
mappings/       Field mapping specification (.md and .xlsx)
monitoring/     Grafana dashboard JSON, Prometheus rules, Alertmanager routes, log schema
runbooks/       D8 deployment runbook and incident runbooks RB-01..RB-17
sim/            runnable simulation: mock SAP, mock FinSight, extractor, transformer, loader, reconciler, CLI
                (start with sim/README.md)
stakeholder/    D9 communication plan and three audience documents
tests/          Test scenarios by category, automation examples, sim/ end-to-end tests
tools/          Consistency checker
presentation/   Slide outline and defence Q&A
```

## Conventions

- File names follow the brief: `D{n}_{Name}_v{x}.md`, `DGM_{Type}_{Name}`, `API_{System}_{Domain}.yaml`, `MAP_{Domain}_v{x}`, `TST_{Category}`.
- Shared IDs: SRC/DST (endpoints), MAP (mappings), DQ (data quality rules), CLS/ERR (error classes and codes), ALR (alerts), MON (panels), RB (runbooks), TST (tests), FR/NFR (requirements), RSK (risks).

## Sources and templates

- Project brief 493560B (Zetheta Algorithms Pvt. Ltd.), including Appendices A-J.
- G. Hohpe and B. Woolf, *Enterprise Integration Patterns*.
- SAP Help Portal (ODP, CDS views, India localisation) and SAP Business Accelerator Hub (api.sap.com).
- OpenAPI Specification 3.0.3; Google API Design Guide; Microsoft REST API Guidelines.
- Google SRE Book (SLOs, alerting); C4 model (c4model.com) for diagram structure.
- AI tools were used for drafting and scaffolding, as Part E5 of the brief allows. The author reviewed the design decisions and can defend them.
