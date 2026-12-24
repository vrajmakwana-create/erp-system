# Quality Assurance Checklist (Day 14)

| Field | Value |
|---|---|
| Document ID | QA-01 |
| Title | Quality Assurance and Cross-Reference Checklist |
| Version | v1.0 |
| Date | Project Day 14 |
| Author | Vinet Kakadea |
| Status | Complete, except items marked OPEN |

Legend: PASS = verified by the check shown. OPEN = the author must do it before submission.

## 1. Deliverable completeness

| # | Check | Evidence | Result |
|---|---|---|---|
| 1.1 | D1 Integration Architecture present (C4 L1-L3, 4 DFDs, 3+ sequence diagrams, risk register with 10+ risks) | `docs/D1_*`, 15 Mermaid diagrams, 17 risks in `docs/D1a_Risk_Register_v1.md` | PASS |
| 1.2 | D2 API Specification: 12 source + 12 destination endpoints in OpenAPI 3.0 | `api/API_SAP_Source.yaml` (SRC-001..012), `api/API_FinSight_Destination.yaml` (DST-001..012) | PASS |
| 1.3 | Postman collection for all endpoints | `api/postman/FDE-9B_Integration.postman_collection.json` (Auth, SRC, DST folders) | PASS |
| 1.4 | D3: 50+ field mappings across 10 domains | 125 mappings across 12 domains in `mappings/MAP_All_Domains_v1.md` and `.xlsx` | PASS |
| 1.5 | D3: currency conversion, fiscal period mapping, hierarchy flattening documented | D3 sections 4, 5, 6 | PASS |
| 1.6 | D4: error taxonomy, backoff formula, circuit breaker, DLQ, notification matrix | D4; 10 error classes, 74 codes | PASS |
| 1.7 | D4 covers every Appendix B FinSight error code (16) and every Appendix J code (20) | D4 sections 3.1-3.6 | PASS |
| 1.8 | D5: 4 reconciliation dimensions, batch/daily/monthly reports, 25+ DQ rules | D5; 43 rules (DQ-001..043) | PASS |
| 1.9 | D6: 12 dashboard panels (Appendix F), logging standard with 12 mandatory fields, 15+ alert rules | D6; 12 panels MON-001..012, 34 alerts ALR-001..034 | PASS |
| 1.10 | D7: 25 test scenarios (10 functional, 5 non-functional, 5 failure injection, 3 security, 2 reconciliation), test data, traceability matrix | D7 + `tests/`; 38 scenarios (25 mandatory + 13 additional) | PASS |
| 1.11 | D8: 15+ item pre-deployment checklist, numbered steps with durations, 10+ post-deployment checks, rollback decision matrix | D8: 24-item checklist, 22 steps, 18 checks, rollback under 15 min | PASS |
| 1.12 | D9: CFO executive summary (1-2 pages), client IT handoff (5-8 pages), platform design review (3-5 pages), communication plan | `stakeholder/D9*` | PASS |
| 1.13 | Presentation deck, 10-15 slides | `presentation/493560B_VinetKakadea_Presentation.pptx` (14 slides) | PASS |
| 1.14 | README.md with project overview; CHANGELOG.md with daily entries | `README.md`, `CHANGELOG.md` | PASS |

## 2. Internal consistency (Day 14 requirement)

| # | Check | Evidence | Result |
|---|---|---|---|
| 2.1 | Every referenced ID (ERR, CLS, DQ, ALR, MON, RB, TST, FR, NFR, RSK, MAP, SRC, DST) is defined in its owning document | `python tools/check_consistency.py` returns `OK: 0 undefined references.` | PASS |
| 2.2 | Architecture matches the API spec (same 12 SRC / 12 DST endpoints, auth, rate limits) | D1 sections 7 and 11 vs D2 catalogue; quota 480 + 60 req/min per tenant everywhere | PASS |
| 2.3 | Every target field in the mapping file exists in the FinSight OpenAPI schema | Cross-check script: 404 of 404 target paths found (`api/LINT_REPORT.md` section 7) | PASS |
| 2.4 | Mappings reference correct SAP source tables (Appendix A) | Manual review; garbled Appendix A field names for ANLP, FEBKO, FEBEP replaced by real SAP names (noted in D1) | PASS |
| 2.5 | Test scenarios cover all error classes and Appendix J codes | D7 section 9.2 traceability matrix | PASS |
| 2.6 | Alert runbook links resolve to D8 anchors `#rb-01`..`#rb-17` | Checker: 17 anchors referenced, 0 missing | PASS |
| 2.7 | SAP session budget is consistent (40 = 28 OData + 12 RFC, under the 50 RFC limit) | D1 section 13.4, D4 section 6 | PASS |

## 3. Diagrams

| # | Check | Evidence | Result |
|---|---|---|---|
| 3.1 | Every Mermaid diagram has a source file and PNG + SVG export | 15 of 15 in `diagrams/mermaid/` with matching files in `diagrams/png/` | PASS |
| 3.2 | C4 L1, L2, L3 available as Draw.io XML + PNG | 7 `.drawio` files (L1, L2, three L3 components, network, deployment), each with a `_drawio.png` export | PASS |
| 3.3 | Draw.io files are well-formed XML and every edge connects existing nodes | XML parse check on all 7 files | PASS |

## 4. Linting and validation

| # | Check | Command | Result |
|---|---|---|---|
| 4.1 | OpenAPI lint, zero errors | `npx -y @stoplight/spectral-cli lint api/API_SAP_Source.yaml api/API_FinSight_Destination.yaml --ruleset api/.spectral.yaml` gives 0 errors, 0 warnings | PASS |
| 4.2 | JSON artefacts parse (Postman collection, environment, Grafana dashboard, log schema) | `ConvertFrom-Json` on all 4 files | PASS |
| 4.3 | YAML artefacts parse (specs, Spectral ruleset, Prometheus rules, Alertmanager routes) | `yaml.safe_load` on all files | PASS |
| 4.4 | Prometheus rules and Alertmanager config valid | `promtool check rules` (48 rules), `amtool check-config` | PASS |
| 4.5 | Transformation unit tests pass | `python -m pytest tests/automation -q` gives 79 passed | PASS |

## 5. Formatting and naming

| # | Check | Evidence | Result |
|---|---|---|---|
| 5.1 | Every document has a header block (Document ID, Version, Date, Author, Status) | Checked all 15 documents in `docs/`, `runbooks/`, `stakeholder/` | PASS |
| 5.2 | File naming follows the brief (`D{n}_..._v{x}.md`, `DGM_...`, `API_...yaml`, `MAP_...`, `TST_...`) | Repository listing | PASS |
| 5.3 | Submission files named `493560B_VinetKakadea_{Deliverable}`; PDFs not password-protected; Excel in .xlsx | `submission/` | PASS (rename after 6.1) |
| 5.4 | Sources and templates cited in README | README "Sources and templates" | PASS |

## 6. Open items before submission (author)

| # | Item | Result |
|---|---|---|
| 6.1 | Author name filled in (Vinet Kakadea) in all files, PDFs and deck. Still to do: replace the `{BatchID}` placeholder, then rebuild the PDFs (`cd tools && npm install && node build_pdf.mjs`) | OPEN |
| 6.2 | Private GitHub repo `FDE-9B-VinetKakadea-{BatchID}` created, `@ZethetaIntern` added as Admin, branch protection on, forking and wikis off | OPEN |
| 6.3 | Commit history: 60+ descriptive commits spread across the project days | OPEN |
| 6.4 | Open the .pptx in PowerPoint and check slides 2, 4, 6, 8, 9 for text fit (no visual render was possible without PowerPoint/LibreOffice) | OPEN |
| 6.5 | Review stated assumptions you must be able to defend: AWS cost estimate, CFO value figures, go-live dates, custom `Z_*` CDS views | OPEN |
| 6.6 | Transfer the repository to `@ZethetaIntern` and send confirmation (Day 15) | OPEN |
