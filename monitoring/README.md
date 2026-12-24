# Monitoring artefacts

These are working configuration files for D6 (`docs/D6_Monitoring_Alerting_Specification_v1.md`). Error codes and classes are defined in D4 (`docs/D4_Error_Handling_Retry_Framework_v1.md`).

| File | What it is | Validated with |
|---|---|---|
| `grafana_dashboard_integration_overview.json` | Grafana dashboard JSON model (schemaVersion 39), the 12 Appendix F panels MON-001..MON-012, variables `$datasource`, `$domain`, `$company_code` | JSON parse; 12 panels |
| `prometheus_alert_rules.yaml` | Prometheus rule file: 14 recording rules and 34 alert rules ALR-001..ALR-034 (labels `severity`, `alert_id`, `team`, `scope`; annotations `summary`, `description`, `automated_action`, `runbook_url`) | `promtool check rules` (Prometheus 3.17): SUCCESS, 48 rules; `promtool test rules` unit test passed |
| `alertmanager_routes.yaml` | Alertmanager config: P1 -> PagerDuty 24x7; P2 -> PagerDuty in business hours + Teams/email; P3 -> ITSM ticket + Teams; P4 -> weekly email; maintenance mute windows; inhibitions; Nagios NRDP webhook | `amtool check-config` (Alertmanager 0.35): SUCCESS |
| `logging_schema.json` | JSON Schema draft 2020-12 for the structured log record (12 mandatory fields + optional) | `jsonschema` `Draft202012Validator.check_schema`; D6 example log lines validate |

## How to import

### Grafana dashboard
1. In Grafana (Amazon Managed Grafana or the client's Grafana >= 10.4), add a Prometheus data source pointing at the AMP workspace query URL, with SigV4 auth in region `ap-south-1`.
2. Go to **Dashboards -> New -> Import -> Upload JSON file** and select `grafana_dashboard_integration_overview.json`.
3. Pick the AMP data source in the `Prometheus` variable. The uid is `mer-int-overview`.
4. For GitOps, provision it with the Grafana dashboard provider, or with the `grafana_dashboard` Terraform resource (`config_json = file("monitoring/grafana_dashboard_integration_overview.json")`).

### Prometheus rules
- Run `promtool check rules monitoring/prometheus_alert_rules.yaml`.
- With kube-prometheus-stack, wrap the `groups:` block in a `PrometheusRule` CRD (`apiVersion: monitoring.coreos.com/v1`, `kind: PrometheusRule`, label `release: kube-prometheus-stack`). Apply it via Argo CD.
- With plain Prometheus, add the file to `rule_files:` in `prometheus.yml` and reload (`POST /-/reload`).
- The rules expect the metrics listed in D6 section 3. The state gauges `integration_domain_paused`, `integration_domain_halted` and `integration_last_run_status` must be exported for every domain, with value 0 when not applicable.

### Alertmanager
- Run `amtool check-config monitoring/alertmanager_routes.yaml`. On Windows, set `ZONEINFO` to a Go `zoneinfo.zip` so that `Asia/Kolkata` resolves.
- Mount these secrets as files under `/etc/alertmanager/secrets/`, from AWS Secrets Manager via the Secrets Store CSI driver:
  - `pagerduty-mer-int-p1`
  - `pagerduty-mer-int-p2`
  - `teams-int-ops-webhook`
  - `ses-smtp-password`
- Replace `{SES_SMTP_USERNAME}`.
- With kube-prometheus-stack, set `alertmanager.config` to this file's content, or store it as Secret `alertmanager-<name>`.
- Test routing, for example: `amtool config routes test --config.file=monitoring/alertmanager_routes.yaml severity=P2 scope=platform`. This should return `pagerduty-p2,teams-email-p2`.

### Logging schema
- Services validate log records against `logging_schema.json` in unit tests (Python `jsonschema.Draft202012Validator`).
- Fluent Bit and the OpenSearch index template `int-logs-*` use the same field names and types.

## Placeholders
`Vinet Kakadea` and `{BatchID}` in `runbook_url` and in the dashboard links are the repository placeholders (`FDE-9B-VinetKakadea-{BatchID}`). Runbook anchors `#rb-01`..`#rb-17` refer to `runbooks/D8_Deployment_Runbook_v1.md`, which carries an explicit `<a id="rb-NN"></a>` before each RB heading.
