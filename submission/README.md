# Final submission files (project 493560B)

| File | Contents |
|---|---|
| `493560B_VinetKakadea_MainReport.pdf` | Title page, table of contents, then README, D0, D1, D1a, D1b, D2, D3, field mappings, D4, D5, D6, D7, the six `tests/TST_*.md` scenario sets, D8, D9, D9a, D9b, D9c and the presentation outline. Each part starts on a new page with a day and topic label (for example "Days 1-3 \| D1 Integration Architecture"), and the same label is repeated in the page header. Mermaid diagrams are embedded as vector graphics. Very wide diagrams and tables are placed on landscape pages. |
| `493560B_VinetKakadea_Appendix_APISpecs.pdf` | Appendix A: SAP source API reference, rendered from `api/API_SAP_Source.yaml`. Appendix B: FinSight destination API reference, rendered from `api/API_FinSight_Destination.yaml`. Both references cover endpoints, parameters, request and response bodies, examples, vendor extensions and component schemas. Appendix C: the Spectral lint report and `.spectral.yaml`. Appendix D: the monitoring configuration files (README, Prometheus rules, Alertmanager routes, logging schema, Grafana dashboard JSON). |
| `493560B_VinetKakadea_FieldMappings.xlsx` | A copy of `mappings/MAP_All_Domains_v1.xlsx`. |

## Rebuild

```powershell
cd tools
npm install
node build_pdf.mjs
```

The script reads the Markdown, YAML and JSON sources from the repository and changes none of them. It renders the Mermaid blocks with mermaid-cli (cached in `build/mermaid/`) and prints the PDFs with Puppeteer (headless Chrome). It also refreshes the `.xlsx` copy. `build/` and `node_modules/` are git-ignored.

To put a real name and batch ID on the title page and in the file names, set these variables before running the script: `SUBMITTER_NAME` (file names), `AUTHOR_NAME` (title page, header and footer) and `BATCH_ID`. In PowerShell:

```powershell
$env:SUBMITTER_NAME='JaneDoe'; $env:AUTHOR_NAME='Jane Doe'; $env:BATCH_ID='B07'; node build_pdf.mjs
```

If Puppeteer reports that no Chrome is installed, run `npx puppeteer browsers install chrome` once.

The diagram images in `diagrams/png/` (PNG and SVG) are rendered separately from `diagrams/mermaid/*.md` with `npx -y @mermaid-js/mermaid-cli -i <file>.mmd -o diagrams/png/<name>.png -b white -s 2`.
