| Field | Value |
|---|---|
| Document ID | D8 |
| Title | Deployment Runbook and Rollback Procedure - SAP S/4HANA to Zetheta FinSight Integration |
| Version | v1.0 |
| Date | Project Day 12 |
| Author | `Vinet Kakadea` (Forward Deployed Engineer, Zetheta) |
| Status | Draft for CAB review |
| Project | 493560B - Meridian Manufacturing Ltd. |

## 1. Purpose and scope

This runbook tells the deployment team exactly how to put the integration designed in D1 (`docs/D1_Integration_Architecture_v1.md`) into production, how to verify it, how to roll it back in under 15 minutes, and how to operate it during hypercare. It covers the PRD environment (SAP S4P client 500, AWS account `mer-int-prod`, ap-south-1, FinSight tenants `TNT-MER-MC01..03`). The same steps are rehearsed in QAS (S4Q client 300, `mer-int-qa`, `-SBX` tenants) as test TST-NFR-008 (D7).

Related: D0 requirements, D2 API specs (`api/`), D3 mappings (`mappings/`), D4 error codes, D5 reconciliation, D6 alerts (ALR-001..ALR-034, which link to the runbooks RB-01..RB-17 in section 13), D7 test plan, D9 stakeholder communication.

Conventions:
- Commands are bash on the Zetheta ops jump host `ops-jump-prd` (inside the Integration VPC, AWS SSO profile `mer-int-prod-deployer`) unless marked **[SAP]** (SAP GUI transaction) or **[AGENT]** (Pune agent VMs).
- `<placeholders>` must be replaced; nothing else needs editing.
- Every step records start/end time and result in the change ticket `CHG-MER-<nnnn>`.

Environment variables used in commands:

```bash
export AWS_PROFILE=mer-int-prod-deployer AWS_REGION=ap-south-1
export ENV=prd REL=v1.0.0                       # release tag (Wave 1)
export EKS=mer-int-prd NS=integration
export MSK_ARN=$(aws kafka list-clusters-v2 --cluster-name-filter mer-int-prd-msk --query 'ClusterInfoList[0].ClusterArn' --output text)
export MSK_BOOTSTRAP=$(aws kafka get-bootstrap-brokers --cluster-arn "$MSK_ARN" --query BootstrapBrokerStringSaslIam --output text)
export KCFG=/opt/kafka/config/client-iam.properties   # SASL_SSL + AWS_MSK_IAM
export PGCTL="host=mer-int-prd-control.<id>.ap-south-1.rds.amazonaws.com port=5432 dbname=integration_control user=deployer sslmode=verify-full"
export PGRECON="host=mer-int-prd-recon.<id>.ap-south-1.rds.amazonaws.com port=5432 dbname=recon_db user=deployer sslmode=verify-full"
aws eks update-kubeconfig --name $EKS --alias $EKS
argocd login argocd.mer-int.internal --sso
```

## 2. Release summary

| Component (D1 #) | Artefact | Deployment method | Rollout strategy |
|---|---|---|---|
| SAP objects (2) | Transports `S4DK9A0101`..`S4DK9A0106` (section 6, PRE-04) | STMS import DEV -> QAS -> PRD by SAP Basis | Import in SAP change window; services inactive until activated |
| SAP Extraction Agent (1) | Image `extraction-agent:1.0.0` (ECR, signed) | Ansible playbook `agent_deploy.yml` on VM B then VM A | Passive VM first, then controlled failover (rolling, 1 of 2) |
| Ingestion Gateway (4) | Image `ingestion-gateway:1.0.0`, task definition `ingestion-gateway:<rev>` | `aws ecs update-service` | Rolling, minimumHealthyPercent 100, maximumPercent 200 |
| Kafka topics and schemas (5) | `kafka/topics-prd.yaml`, `schemas/*.avsc` | `kafka-topics.sh`, `aws glue create-schema` | Create-only (no destructive change) |
| Transformation Engine (6) | Helm chart `mer-int-transform` 1.0.0, 12 Argo CD apps `mer-int-transform-<slug>` | Argo CD sync | Blue-green (consumer groups `-blue`/`-green`), 5% canary per domain |
| FinSight Loader (7) | Helm chart `mer-int-loader` 1.0.0, 12 apps `mer-int-loader-<slug>` | Argo CD sync | Blue-green, 5% canary per domain |
| Scheduler (8) | DAG bundle `dags-1.0.0.zip` | `aws s3 sync` to MWAA bucket | DAGs deployed paused, unpaused per wave |
| Reconciliation Service (9) | Helm chart `mer-int-reconciliation` 1.0.0 | Argo CD sync | Rolling (2 replicas) |
| Control store / recon DB (10) | Alembic migrations `0001..0007` | Kubernetes Job `db-migrate` | Expand-contract; expand only in this release |
| Monitoring (12) | `monitoring/prometheus_alert_rules.yaml`, `alertmanager_routes.yaml`, Grafana JSON | Argo CD app `mer-int-monitoring` | Rules live before any data flows |
| Feature flags | `integration_control.feature_flags` rows | SQL via `flagctl` CLI | All domains `false` at deploy; enabled per wave |

All images are pulled from ECR `<acct>.dkr.ecr.ap-south-1.amazonaws.com/mer-int/*` and verified with cosign before sync (Argo CD image policy).

## 3. Roles and escalation contacts

| Role | Name / team | Responsibility during deployment | Phone | Email |
|---|---|---|---|---|
| Deployment Lead | FDE, Zetheta (`Vinet Kakadea`) | Runs this runbook, records evidence, calls go/no-go checkpoints | +91-XXXXX-00001 | fde.oncall@zetheta.example |
| Go/No-Go and rollback authority (technical) | Zetheta Integration Lead | Decides rollback for technical triggers | +91-XXXXX-00002 | integration.lead@zetheta.example |
| Client change owner | Rajesh Venkataraman, VP IT Infrastructure | CAB owner, network and on-prem VMs, client-side rollback authority | +91-XXXXX-00003 | rajesh.v@meridian.example |
| SAP Basis | Priya Deshmukh | Transports, service activation, ODP, SAP monitoring (SM66, ST03N, ODQMON) | +91-XXXXX-00004 | priya.d@meridian.example |
| FinSight platform | Marcus Wei, Zetheta Platform Engineer | Tenants, OAuth clients and scopes, rate limits, FinSight-side incidents | +65-XXXX-0005 | marcus.wei@zetheta.example |
| Finance validation | GL/AP/AR leads nominated by CFO Ananya Krishnan | Business sign-off of sample figures | +91-XXXXX-00006 | fin.validation@meridian.example |
| Audit observer | Dr. Sanjay Kulkarni or delegate | Witnesses recon evidence, receives post-deployment recon report | +91-XXXXX-00007 | internal.audit@meridian.example |
| Network on-call | Meridian network team (reports to Rajesh) | MPLS, firewall FW-01..FW-13, Direct Connect | +91-XXXXX-00008 | noc@meridian.example |
| PagerDuty | Services `MER-INT-P1`, `MER-INT-P2`; schedule `MER-INT-FDE` | Paging | - | - |

Escalation path (D6 section 10): FDE on-call (L1, ack 5 min P1) -> Zetheta Integration Lead (L2, if P1 not acked in 10 min or not mitigated in 30 min) -> Marcus Wei (platform) or Rajesh Venkataraman / Priya Deshmukh (client) (L3). CFO and Head of Internal Audit are informed when Tier 1 data is stale > 4 h or a recon break is unexplained at 09:00 IST.

## 4. Maintenance and change windows

| Window | When (IST) | Use |
|---|---|---|
| SAP batch window | Daily 01:00-04:30 | No SAP extraction; no SAP-touching deployment steps |
| SAP maintenance | 2nd and 4th Saturday 22:00 - Sunday 06:00 | No deployment; SAP may be down |
| FinSight maintenance | 1st Sunday of the month 02:00-06:00 | No deployment; Loader paused automatically |
| Month-end close freeze | Working day -3 to working day +3 of each month | No production change except emergency |
| **Go-live window (waves)** | Sunday 08:00-13:00, not the 1st Sunday and not the Sunday after a 2nd/4th Saturday maintenance overrun | Wave go-lives: low posting volume, SAP and FinSight available, finance validators on call |
| Standard release window | Tuesday-Thursday 19:30-22:30 | Upgrades after go-live (blue-green, no downtime) |
| Emergency change | Any time outside the batch window, ECAB approval by Rajesh Venkataraman + Integration Lead | Fixes for P1 incidents |
| Historical load window | Friday 19:00 - Saturday 01:00 and Saturday 04:45 - 09:00 (outside SAP maintenance weekends) | Initial load, 300 Mbps cap (section 9) |

## 5. Wave plan

| Wave | Scope | Go-live (planned) | Entry criteria | Exit (to next wave) |
|---|---|---|---|---|
| Wave 0 (dark launch) | All components deployed, all `domain.*.enabled=false`; master data SRC-004/005 for MC01-03 loaded (reference data needed for FR-13); historical load of MC01 GL/AP/AR | G-7 (previous Sunday) | CAB approval; D7 L4-L8 exit for Wave 1 domains | Historical MC01 totals reconcile (INR 0.00) |
| Wave 1 | MC01 (PL01-03): GL (SRC-001), AP (SRC-002), AR (SRC-003) | G (Sunday 08:00) | Wave 0 exit; finance validators booked | 10 business days with: Tier 1 P95 <= 45 min, 0 unexplained breaks, 0 P1, DLQ age < 24 h |
| Wave 2 | All Tier 1 for MC02 (PL04-05) and MC03 (PL06-07): GL, AP, AR, Bank; plus Bank (SRC-010) for MC01 | G+14 or the next allowed Sunday (section 4) | Wave 1 exit; MC02/MC03 historical load reconciled | 10 business days as above for all tenants |
| Wave 3 | Tier 2 (SRC-006, 007, 008, 012) and Tier 3 dashboards (SRC-004, 005, 009, 011) for MC01-03 | G+28 or the next allowed Sunday | Wave 2 exit; Fatima Al-Hassan's team sign-off on variance samples in QAS | Hypercare exit (section 12) |

Each wave uses the same procedure (sections 6-10); only the flag list and historical scope change.

## 6. Pre-deployment checklist

Complete and evidence every item before the go/no-go call at T-1 (Saturday 17:00 IST). Any "No" on a **bold** item is a no-go.

| # | Item | How to verify (command / evidence) | Owner | Due |
|---|---|---|---|---|
| **PRE-01** | CAB approval with risk assessment, rollback plan (this document) and test evidence (D7 exit report) | `CHG-MER-<nnnn>` status Approved | Rajesh Venkataraman | T-5 |
| **PRE-02** | D7 exit criteria met for the wave's domains; no open S1/S2 defects | D7 test summary report; Jira filter `MERINT S1,S2 open = 0` | FDE | T-5 |
| **PRE-03** | Rollback rehearsed in QAS within the last 14 days, < 15 min (TST-NFR-008) | Rehearsal log with timestamps | FDE | T-3 |
| **PRE-04** | SAP transports imported into PRD in order: `S4DK9A0101` custom CDS views (`Z_C_*`), `S4DK9A0102` ODP-enabled OData services (SEGW projects), `S4DK9A0103` role `Z_INT_FINSIGHT_READ`, `S4DK9A0104` DCL access controls, `S4DK9A0105` ICM/Web Dispatcher config docs, `S4DK9A0106` support-pack checklist entry | [SAP] STMS import history S4P, RC = 0 or 4 | Priya Deshmukh | T-3 |
| **PRE-05** | 12 OData services registered and active in PRD (`ZFI_GL_JOURNALENTRY_ODP_SRV`, `ZFI_AP_OPENITEM_ODP_SRV`, `ZFI_AR_OPENITEM_ODP_SRV`, `ZCO_COSTCENTER_ODP_SRV`, `ZCO_PROFITCENTER_ODP_SRV`, `ZCO_MATLEDGER_ODP_SRV`, `ZMM_PURCHASEORDER_ODP_SRV`, `ZSD_SALESORDER_ODP_SRV`, `ZFI_FIXEDASSET_ODP_SRV`, `ZFI_BANKSTATEMENT_ODP_SRV`, `ZCO_BUDGETACTUAL_SRV`, `ZMM_INVENTORY_ODP_SRV`) | [SAP] `/IWFND/MAINT_SERVICE` status green, system alias `LOCAL`; `/IWFND/GW_CLIENT` GET `$metadata` = HTTP 200 for each | Priya Deshmukh | T-3 |
| **PRE-06** | Technical user `INT_FINSIGHT` (type System) with role `Z_INT_FINSIGHT_READ` only; X.509 certificate mapped (CERTRULE); SNC for RFC active | [SAP] SU01, SUIM "users by role", STRUST, CERTRULE; STAUTHTRACE run from QAS attached | Priya Deshmukh | T-3 |
| **PRE-07** | ODP subscriptions not yet initialised in PRD (init happens in Wave 0 step) and ODQ retention for unconfirmed requests set to 7 days (>= 72 h, RSK-14) | [SAP] ODQMON: no subscriptions for `INT_FINSIGHT`; ODQ cleanup job settings | Priya Deshmukh | T-2 |
| **PRE-08** | Network: firewall rules FW-01..FW-13 implemented; Direct Connect both links up, BGP established; IPsec backup tested | `aws directconnect describe-virtual-interfaces --query 'virtualInterfaces[].{id:virtualInterfaceId,state:virtualInterfaceState,bgp:bgpPeers[0].bgpStatus}'`; from agent VM: `curl -sv https://ingest.mer-int.internal/healthz --cert agent.pem --key agent.key` | Rajesh Venkataraman (network) | T-2 |
| **PRE-09** | MPLS QoS class "integration" and agent shaper set: 100 Mbps 09:00-19:00 Mon-Sat, 300 Mbps otherwise | [AGENT] `sudo tc -s class show dev ens192`; shaper config in agent `application-prd.yaml` | Rajesh Venkataraman | T-2 |
| **PRE-10** | Certificates valid >= 60 days: agent client cert, ALB server cert, SAP `INT_FINSIGHT` cert, webhook TLS | `openssl x509 -enddate -noout -in agent.pem`; `aws acm describe-certificate --certificate-arn <arn> --query Certificate.NotAfter` | FDE | T-2 |
| **PRE-11** | Secrets present and readable by the right roles only: `mer-int/prd/finsight/TNT-MER-MC0{1,2,3}`, `mer-int/prd/sap/int_finsight_cert`, `mer-int/prd/webhook/hmac` | `aws secretsmanager describe-secret --secret-id mer-int/prd/finsight/TNT-MER-MC01 --query '{rot:RotationEnabled,last:LastRotatedDate}'`; `kubectl -n $NS get externalsecret` all `SecretSynced` | FDE | T-2 |
| **PRE-12** | FinSight tenants `TNT-MER-MC01..03` active (not locked); OAuth clients per tenant with scopes for the wave (`finsight.gl.write`, `finsight.ap.write`, `finsight.ar.write`, `finsight.masterdata.write`, `finsight.batches.read` for Wave 1); webhook URL registered | Token request (section 7, step 15) shows granted scopes; written confirmation from Marcus Wei | Marcus Wei | T-2 |
| **PRE-13** | Kafka topics exist with correct partitions, RF 3, `min.insync.replicas=2`, retention (raw/ready 7 d, DLQ 30 d) | Step 6 output; `kafka-topics.sh --describe` | FDE | T-1 |
| **PRE-14** | Glue Schema Registry `mer-int-schemas` has all `*.v1` schemas with compatibility BACKWARD | `aws glue list-schemas --registry-id RegistryName=mer-int-schemas` | FDE | T-1 |
| **PRE-15** | DB migrations are expand-only for this release (new tables/columns nullable; no drops/renames); dry run in QAS passed | Migration review sign-off in PR; `alembic upgrade --sql` diff attached | FDE + Integration Lead | T-2 |
| **PRE-16** | Backups: RDS snapshots of `integration_control` and `recon_db` taken; S3 versioning on raw/claimcheck, Object Lock on audit verified; consumer-group offsets exported | Step 3 commands; snapshot status `available` | FDE | T-0 |
| **PRE-17** | Monitoring live before data: Prometheus rules loaded (ALR-001..034), Alertmanager routes to PagerDuty/Teams/email tested with a synthetic alert; Grafana dashboard with 12 panels (MON-001..012) visible via Azure AD SSO; Nagios passive check receiving | `amtool alert add test_alert severity=P3`; Teams post received; Grafana snapshot | FDE | T-1 |
| **PRE-18** | Blackout and maintenance calendar loaded for the next 90 days (batch window, 2nd/4th Saturdays, 1st Sundays, month-end freeze) | `psql "$PGCTL" -c "select kind,count(*) from calendar where starts_at < now()+interval '90 days' group by kind"` | FDE | T-1 |
| **PRE-19** | Feature flags present and all `false` for PRD | `psql "$PGCTL" -c "select flag_key,scope,value from feature_flags order by 1,2"` | FDE | T-1 |
| **PRE-20** | Agent VMs patched, Docker 24+, encrypted spool (LUKS2, 200 GB) mounted, time synced (chrony offset < 100 ms), keepalived configured | [AGENT] `cryptsetup status spool`, `chronyc tracking`, `systemctl status keepalived` | Rajesh Venkataraman | T-2 |
| **PRE-21** | Stakeholder notification sent (D9 communication plan): CFO office, finance users, SAP Basis, Internal Audit, Zetheta platform; message states window, expected impact (none on SAP users), contacts | Email + Teams post timestamp | FDE | T-3 |
| **PRE-22** | Go/no-go meeting held; attendees: Integration Lead, Rajesh, Priya, Marcus, finance validation lead | Minutes in change ticket | Integration Lead | T-1 17:00 |
| PRE-23 | Hypercare rota published (section 12) and PagerDuty schedule `MER-INT-FDE` covers 2 weeks | PagerDuty schedule export | Integration Lead | T-1 |
| PRE-24 | Runbooks RB-01..RB-17 links resolve from alert annotations (`runbook_url`) | `promtool check rules` + manual click-through of 5 alerts | FDE | T-1 |

## 7. Deployment procedure (Wave 0 + Wave 1 example)

Total planned duration on go-live day: about 4 h 10 min of active work, inside the 08:00-13:00 window. T = 08:00 IST Sunday. Steps 1-14 can run on the Saturday evening (dark launch) if the go/no-go allows; data flow starts only at step 18.

| Step | Action | Est. duration | Owner | Checkpoint |
|---|---|---|---|---|
| 1 | Open bridge (Teams), confirm attendance, confirm no P1/P2 open, confirm SAP and FinSight status | 10 min | Deployment Lead | GO-1 |
| 2 | Freeze: suspend non-essential Argo CD auto-sync; announce start | 5 min | Deployment Lead | |
| 3 | Backups and offset export | 15 min | Deployment Lead | |
| 4 | Database migrations (expand) | 10 min | Deployment Lead | |
| 5 | Monitoring stack sync and synthetic alert test | 10 min | Deployment Lead | |
| 6 | Kafka topics create/verify | 10 min | Deployment Lead | |
| 7 | Schema Registry schemas register/verify | 10 min | Deployment Lead | |
| 8 | Feature flags seed (all false) | 5 min | Deployment Lead | |
| 9 | Ingestion Gateway deploy (ECS rolling) | 15 min | Deployment Lead | |
| 10 | Transformation + Loader + Reconciliation deploy (Argo CD, green colour, flags off) | 25 min | Deployment Lead | |
| 11 | MWAA DAG bundle upload (DAGs paused) | 10 min | Deployment Lead | |
| 12 | Extraction Agent deploy on VM B (passive) then VM A | 20 min | Deployment Lead + Meridian VM admin | |
| 13 | SAP connectivity check from agent (no data read) | 10 min | Priya Deshmukh | |
| 14 | Smoke tests (no data) | 5 min | Deployment Lead | GO-2 |
| 15 | FinSight token and scope check per tenant | 5 min | Deployment Lead | |
| 16 | ODP subscription initialisation for wave providers (init without data transfer for delta; historical load done in Wave 0) | 15 min | Priya Deshmukh + Deployment Lead | |
| 17 | Unpause DAGs for the wave | 5 min | Deployment Lead | |
| 18 | Enable canary 5% for MC01 GL, AP, AR | 5 min | Deployment Lead | GO-3 |
| 19 | Observe canary for two 30-min ODP cycles; batch recon; finance spot check | 60 min | Deployment Lead + finance validation | GO-4 |
| 20 | Promote to 100% | 5 min | Deployment Lead | |
| 21 | Post-deployment verification (section 10) | 30 min | Deployment Lead | GO-5 |
| 22 | Close: re-enable Argo CD auto-sync, hand over to hypercare, send completion notice | 10 min | Deployment Lead | |

### Step 3 - Backups and offset export

```bash
TS=$(date +%Y%m%d%H%M)
aws rds create-db-snapshot --db-instance-identifier mer-int-prd-control --db-snapshot-identifier pre-$REL-control-$TS
aws rds create-db-snapshot --db-instance-identifier mer-int-prd-recon   --db-snapshot-identifier pre-$REL-recon-$TS
aws rds wait db-snapshot-available --db-snapshot-identifier pre-$REL-control-$TS
aws rds wait db-snapshot-available --db-snapshot-identifier pre-$REL-recon-$TS
kafka-consumer-groups.sh --bootstrap-server "$MSK_BOOTSTRAP" --command-config $KCFG --describe --all-groups > offsets-pre-$REL-$TS.txt
aws s3api get-bucket-versioning --bucket mer-int-raw-aps1          # expect "Status": "Enabled"
aws s3api get-object-lock-configuration --bucket mer-int-audit-aps1 # expect COMPLIANCE, 8 years
helm list -n $NS -o yaml > helm-releases-pre-$REL-$TS.yaml
argocd app list -o wide > argocd-apps-pre-$REL-$TS.txt
```

### Step 4 - Database migrations (expand-contract)

Rule: a release may only **expand** (add tables, add nullable columns, add indexes `CONCURRENTLY`, add new views). **Contract** steps (drop/rename) ship in a later release, after every running version stops using the old structure. This keeps rollback free of schema reverts.

```bash
kubectl -n $NS apply -f deploy/jobs/db-migrate-$REL.yaml     # runs: alembic -x db=integration_control upgrade head ; alembic -x db=recon_db upgrade head
kubectl -n $NS wait --for=condition=complete job/db-migrate-$REL --timeout=600s
kubectl -n $NS logs job/db-migrate-$REL | tail -20
psql "$PGCTL"   -c "select version_num from alembic_version;"   # expect 0007
psql "$PGRECON" -c "select version_num from alembic_version;"   # expect 0004
```

### Step 5 - Monitoring

```bash
argocd app sync mer-int-monitoring --revision $REL && argocd app wait mer-int-monitoring --health --timeout 300
kubectl -n monitoring exec deploy/kube-prometheus-stack-operator -- true   # operator reachable
curl -s http://prometheus.monitoring.svc:9090/api/v1/rules | jq '[.data.groups[].rules[] | select(.name|startswith("ALR"))] | length'  # expect 34 (alert names carry ALR id label)
amtool --alertmanager.url=http://alertmanager.monitoring.svc:9093 alert add DeploymentSyntheticTest severity=P3 alert_id=ALR-000 --annotation=summary="CHG-MER-<nnnn> synthetic"
```
Verify the Teams post in `#int-ops` within 2 minutes, then expire the alert.

### Step 6 - Kafka topics

```bash
mk() { kafka-topics.sh --bootstrap-server "$MSK_BOOTSTRAP" --command-config $KCFG --create --if-not-exists \
       --topic "$1" --partitions "$2" --replication-factor 3 \
       --config min.insync.replicas=2 --config retention.ms="$3" --config compression.type=zstd; }
D7=604800000; D30=2592000000
for s in gl; do mk sap.raw.$s.v1 24 $D7; mk finsight.ready.$s.v1 24 $D7; done
for s in ap ar; do mk sap.raw.$s.v1 12 $D7; mk finsight.ready.$s.v1 12 $D7; done
for s in costcentre profitcentre matledger po so fixedasset bank budget inventory; do mk sap.raw.$s.v1 6 $D7; mk finsight.ready.$s.v1 6 $D7; done
for s in gl ap ar costcentre profitcentre matledger po so fixedasset bank budget inventory; do mk dlq.$s.v1 3 $D30; done
mk integration.audit.v1 12 $D7; mk integration.recon.v1 6 $D7
kafka-topics.sh --bootstrap-server "$MSK_BOOTSTRAP" --command-config $KCFG --describe --topic sap.raw.gl.v1 | head -3
kafka-topics.sh --bootstrap-server "$MSK_BOOTSTRAP" --command-config $KCFG --list | grep -c '\.v1$'   # expect 38
```

### Step 7 - Schema Registry

```bash
aws glue get-registry --registry-id RegistryName=mer-int-schemas >/dev/null || aws glue create-registry --registry-name mer-int-schemas
for f in schemas/*.avsc; do n=$(basename "$f" .avsc)
  aws glue get-schema --schema-id RegistryName=mer-int-schemas,SchemaName=$n >/dev/null 2>&1 \
  || aws glue create-schema --registry-id RegistryName=mer-int-schemas --schema-name "$n" \
       --data-format AVRO --compatibility BACKWARD --schema-definition "file://$f"
done
aws glue list-schemas --registry-id RegistryName=mer-int-schemas --query 'length(Schemas)'   # expect 26 (12 raw + 12 ready + audit + recon)
```

### Step 8 - Feature flags (all off)

```bash
flagctl --dsn "$PGCTL" seed --file deploy/flags/prd-$REL.yaml     # inserts domain.<slug>.enabled=false, rollout.<slug>.canaryPercent=0 per tenant
flagctl --dsn "$PGCTL" list --env prd                              # all false / 0
```

### Step 9 - Ingestion Gateway (ECS Fargate, rolling)

```bash
TD=$(aws ecs register-task-definition --cli-input-json file://deploy/ecs/ingestion-gateway-$REL.json --query 'taskDefinition.taskDefinitionArn' --output text)
aws ecs update-service --cluster mer-int-prd-ecs --service ingestion-gateway --task-definition "$TD" \
  --deployment-configuration "minimumHealthyPercent=100,maximumPercent=200,deploymentCircuitBreaker={enable=true,rollback=true}"
aws ecs wait services-stable --cluster mer-int-prd-ecs --services ingestion-gateway
curl -s https://ingest.mer-int.internal/healthz --cert ~/certs/ops-client.pem --key ~/certs/ops-client.key | jq .   # {"status":"ok","kafka":"ok","s3":"ok","db":"ok"}
```

### Step 10 - EKS services (Argo CD)

```bash
for s in gl ap ar costcentre profitcentre matledger po so fixedasset bank budget inventory; do
  argocd app set  mer-int-transform-$s --revision $REL -p image.tag=1.0.0 -p rollout.activeColour=green
  argocd app set  mer-int-loader-$s    --revision $REL -p image.tag=1.0.0 -p rollout.activeColour=green
done
argocd app sync -l app.kubernetes.io/part-of=mer-int --prune=false --timeout 900
argocd app wait -l app.kubernetes.io/part-of=mer-int --health --timeout 900
argocd app sync mer-int-reconciliation --revision $REL && argocd app wait mer-int-reconciliation --health
kubectl -n $NS get deploy -o wide | grep -E 'transformation|loader|reconciliation'
kubectl -n $NS get scaledobject                   # KEDA objects READY=True
```
For the first install there is no blue colour yet; green is deployed directly with flags off. For later releases see section 8.

### Step 11 - Scheduler DAGs

```bash
aws s3 sync dags/ s3://mer-int-prd-mwaa-dags/dags/ --delete --exact-timestamps
aws mwaa create-cli-token --name mer-int-prd-mwaa   # then via CLI endpoint:
#   airflow dags list | grep -E 'odp_delta_|md_|recon_|hist_load'    (all is_paused = True)
```

### Step 12 - Extraction Agent [AGENT]

```bash
ansible-playbook -i inventories/prd agent_deploy.yml -e agent_version=1.0.0 --limit agent-vm-b    # passive first
ansible -i inventories/prd agent-vm-b -m shell -a "docker ps --format '{{.Names}} {{.Status}}' && curl -sk https://localhost:8443/healthz"
ansible-playbook -i inventories/prd agent_failover.yml -e target=agent-vm-b                       # lease moves to B (< 2 min)
ansible-playbook -i inventories/prd agent_deploy.yml -e agent_version=1.0.0 --limit agent-vm-a
ansible-playbook -i inventories/prd agent_failover.yml -e target=agent-vm-a                       # A active again
```

### Step 13 - SAP connectivity (no data) [SAP + AGENT]

```bash
ansible -i inventories/prd agent-vm-a -m shell -a "/opt/mer-int/agent/bin/agentctl check sap --services all --metadata-only"
# expect 12 x "HTTP 200 $metadata fingerprint=<sha256> registered=match"; RFC_PING via logon group = OK
```
Priya checks SM04/SM66: one `INT_FINSIGHT` session at a time, no dumps in ST22.

### Step 14 - Smoke tests (must finish < 5 min)

```bash
kubectl -n $NS create job smoke-$REL --from=cronjob/smoke-tests
kubectl -n $NS wait --for=condition=complete job/smoke-$REL --timeout=300s && kubectl -n $NS logs job/smoke-$REL | tail -15
```
The 12 smoke checks are POST-01..POST-06 and POST-09..POST-14 run in "no data" mode.

### Step 15 - FinSight token and scopes

```bash
CID=$(aws secretsmanager get-secret-value --secret-id mer-int/prd/finsight/TNT-MER-MC01 --query SecretString --output text | jq -r .client_id)
CSEC=$(aws secretsmanager get-secret-value --secret-id mer-int/prd/finsight/TNT-MER-MC01 --query SecretString --output text | jq -r .client_secret)
curl -s -u "$CID:$CSEC" -d 'grant_type=client_credentials&scope=finsight.gl.write finsight.ap.write finsight.ar.write finsight.masterdata.write finsight.batches.read' \
  https://auth.finsight.zetheta.com/oauth2/token | jq '{expires_in, scope}'     # all scopes granted; expires_in 900 (Wave 1 under DM-01, D9 s.6) else 3600
unset CSEC
```

### Step 16 - ODP subscriptions [SAP + AGENT]

```bash
ansible -i inventories/prd agent-vm-a -m shell -a "/opt/mer-int/agent/bin/agentctl odp init --sources SRC-001,SRC-002,SRC-003 --company-codes MC01 --mode delta-init-no-data"
```
Priya verifies in ODQMON that subscriber `INT_FINSIGHT` has three subscriptions with an initial pointer. Delta tokens are stored by the Ingestion Gateway (`integration_control.delta_tokens`).

### Steps 17-20 - Unpause, canary, promote

```bash
# 17 unpause (MWAA CLI): airflow dags unpause odp_delta_gl ; odp_delta_ap ; odp_delta_ar ; recon_batch ; recon_daily
# 18 canary 5%
flagctl --dsn "$PGCTL" set domain.gl.enabled=true domain.ap.enabled=true domain.ar.enabled=true --tenant TNT-MER-MC01 --ticket CHG-MER-<nnnn>
flagctl --dsn "$PGCTL" set rollout.gl.canaryPercent=5 rollout.ap.canaryPercent=5 rollout.ar.canaryPercent=5 --tenant TNT-MER-MC01
# 19 observe two cycles: POST-07, POST-08, POST-10 must pass; finance lead checks 10 documents in FinSight vs FB03/FBL1N/FBL5N
# 20 promote
flagctl --dsn "$PGCTL" set rollout.gl.canaryPercent=100 rollout.ap.canaryPercent=100 rollout.ar.canaryPercent=100 --tenant TNT-MER-MC01
```

Canary rule (first enablement): with `canaryPercent=5` the Transformation Engine forwards only documents where `sha256(documentKey) mod 100 < 5`; the rest stay in `sap.raw.<slug>.v1` and are processed when the percentage rises (offsets are not committed past held documents; ordering per document is kept). Kafka retention (7 days) covers any hold. Promotion therefore needs no re-extraction.

## 8. Blue-green switch and canary for upgrades (release N -> N+1)

Used for every change to Transformation or Loader after go-live (D1 section 11.7: consumer groups `-blue`/`-green`, cut-over at a committed offset).

1. Deploy the inactive colour with the new version, consuming nothing: `argocd app set mer-int-transform-gl -p green.image.tag=1.1.0 -p green.replicas=2 -p green.consume=false && argocd app sync mer-int-transform-gl` (5 min).
2. Readiness: green pods `Running`, `/readyz` OK, schema registry lookups OK (2 min).
3. Canary 5%: `flagctl set rollout.gl.canaryPercent=5 rollout.gl.canaryColour=green --tenant ALL`. Green processes documents with `sha256(documentKey) mod 100 < 5`, blue skips them; both commit offsets on their own groups (`cg-transform-gl-blue`, `cg-transform-gl-green`). (1 min)
4. Watch for 2 ODP cycles (60 min): error rate (MON-004) for green <= blue + 0.5 pp; DLQ rate unchanged; batch recon `RECONCILED`; P95 latency within +10%. Automatic abort if green error rate > 2% for 10 min.
5. Switch: `flagctl set rollout.gl.canaryPercent=100 rollout.gl.activeColour=green`; blue stops at its next committed offset; green continues from that offset (no gap, idempotency covers overlap) (1 min).
6. Keep blue scaled to 1 pod, not consuming, for 72 h as instant rollback target; then scale to 0.

Domain order for upgrades: Tier 3 -> Tier 2 -> Tier 1 (lowest business impact first), GL last.

## 9. Initial historical load procedure

Scope (D0 section 6.3): FY2024-25 (GJAHR 2024, periods 001-016) and FY2025-26 year to date for Tier 1 and Tier 2 domains, all open AP/AR items regardless of age, current master data. Volume estimate (D1 section 11.2): ~126M records over 24 months, ~42 GB compressed; SAP extraction is the limit at ~3,300 rows/s, about 10.5 h in total, spread over 2-3 weekend windows.

| Step | Action | Duration | Owner |
|---|---|---|---|
| H1 | Load master data first: SRC-004, SRC-005 full for MCCA; verify DST-004/005 counts = CSKS/CEPC counts | 30 min | FDE |
| H2 | Basis confirms SAP load is acceptable for the window; DB and work-process monitoring on (ST03N, SM66, DBACOCKPIT) | 10 min | Priya Deshmukh |
| H3 | Start `airflow dags trigger hist_load --conf '{"fromFY":2024,"toFY":2025,"domains":["gl","ap","ar"],"companyCodes":["MC01"],"bandwidthMbps":300,"maxParallel":4,"rfcQuota":8}'` (Wave 0 scope) | 1 min | FDE |
| H4 | Throttle: agent shaper 300 Mbps off-hours, 4 parallel requests per provider, 50,000-row packages; Loader historical traffic uses at most 50% of the tenant's 480 req/min normal-load quota (240 req/min; the 60 req/min retry budget is unchanged), tagged `X-Batch-ID: BATCH-<DOMAIN>-<ts>-H<nnn>` | - | Automatic |
| H5 | Automatic pause at window end (Saturday 01:00 and 09:00); resume next window from the last confirmed package | - | Automatic |
| H6 | Per period reconciliation: `airflow dags trigger recon_period_totals --conf '{"fy":2024,"companyCode":"MC01"}'` compares FinSight totals with custom CDS `Z_C_GLTRIALBALANCE` by company code x GL account x period (13-16 separate) | 20 min per FY | FDE |
| H7 | Sign-off: variance INR 0.00 per cell; report to Finance and Internal Audit (D5 report format) | 15 min | Integration Lead |
| H8 | After historical load, initialise the delta (step 16) so delta starts at the init pointer; overlap documents are deduplicated by idempotency key | 15 min | Priya + FDE |

Stop conditions: SAP dialog response time +20% for 10 min, ST22 dumps by `INT_FINSIGHT`, any recon variance -> pause DAG (`airflow dags pause hist_load`), investigate, resume from checkpoint.

## 10. Post-deployment verification

Run after step 14 (no-data subset) and after step 20 (full). Record pass/fail and evidence.

| # | Check | Command / method | Pass criterion |
|---|---|---|---|
| POST-01 | All pods healthy | `kubectl -n $NS get pods --field-selector=status.phase!=Running` | No rows; restarts = 0 in 30 min |
| POST-02 | Argo CD apps synced and healthy | `argocd app list -l app.kubernetes.io/part-of=mer-int -o name \| xargs -n1 argocd app get -o json \| jq -r '.status.sync.status+" "+.status.health.status' \| sort \| uniq -c` | All `Synced Healthy` |
| POST-03 | Ingestion Gateway health | `curl -s https://ingest.mer-int.internal/healthz --cert ... \| jq .status` | `ok`; ECS desired = running |
| POST-04 | Agent health and leader | [AGENT] `curl -sk https://10.20.50.11:8443/healthz`; `agentctl lease show` | Active = VM A, passive = VM B, spool < 1% |
| POST-05 | Kafka cluster and topics | `kafka-topics.sh ... --describe --under-replicated-partitions` | Empty output |
| POST-06 | DB connectivity and migration level | `psql "$PGCTL" -c "select version_num from alembic_version"` | Expected version |
| POST-07 | Data flowing for enabled domains | Grafana MON-002 throughput by domain; `kafka-consumer-groups.sh --describe --group cg-loader-gl-mc01` | Records > 0 after first cycle; lag < 5,000 |
| POST-08 | Batch reconciliation | `psql "$PGRECON" -c "select domain,status,count(*) from recon_result where created_at > now()-interval '2 hours' group by 1,2"` | All `RECONCILED` |
| POST-09 | Freshness | MON-009 / `integration_last_successful_load_timestamp_seconds` | Tier 1 enabled domains < 45 min after first full cycle |
| POST-10 | Errors and DLQ | MON-004, MON-005 | Error rate < 1%; DLQ items all explained (DQ) |
| POST-11 | SAP impact | [SAP] SM04/SM66 sessions for `INT_FINSIGHT` <= 40; ST03N dialog response vs last Sunday; ST22 dumps = 0 | Within limits |
| POST-12 | FinSight API health | MON-008 rate-limit headroom, token expiry > 600 s | Headroom > 20% |
| POST-13 | Circuit breakers | MON-012 `circuit_breaker_state` | All 0 (Closed) |
| POST-14 | Alert path | Synthetic alert (step 5) reached PagerDuty test service and Teams | Received |
| POST-15 | Dashboards | Grafana overview: 12 panels render with data via Azure AD SSO; client Grafana and Nagios show integration checks | All panels populated |
| POST-16 | Lineage | Pick 3 loaded lines, trace in Ops Console SAP doc -> FinSight record | 3/3 complete |
| POST-17 | Finance spot check | Finance lead compares 10 documents and AP/AR totals for MC01 with FB03, FBL1N, FBL5N | Match |
| POST-18 | Blackout guard armed | `psql "$PGCTL" -c "select * from calendar where kind='SAP_BATCH_WINDOW' and starts_at::date=current_date+1"` | Row for 01:00-04:30 |

## 11. Rollback procedure

### 11.1 Principles
- Every step in section 7 has a tested reverse action; maximum rollback time is **15 minutes** from decision to stable state (rehearsed in TST-NFR-008).
- The fastest and default rollback is **disable the domain flag** (stops new data in < 1 min, no redeploy). Version rollback follows if the code is at fault.
- Data already loaded to FinSight is never deleted by rollback. Wrong records are corrected by replaying from `mer-int-raw-aps1` with the fixed `transformVersion` (same business keys, higher `changeSeq`, upsert) and verified by recon.
- Schema: migrations are expand-only, so the previous version runs on the current schema; no database restore is needed except for corruption (last resort, restore snapshot from step 3).
- SAP: no SAP rollback is needed to stop the integration; deactivating services in `/IWFND/MAINT_SERVICE` or locking `INT_FINSIGHT` (SU01) are emergency stops owned by Priya Deshmukh.

### 11.2 Decision matrix

| # | Trigger (measured) | Action | Decision authority | Max decision time | Rollback time |
|---|---|---|---|---|---|
| RB-T1 | SAP impact: dialog response time +20% for 10 min, work processes exhausted, or `INT_FINSIGHT` sessions > 40 | Immediate emergency stop: all `domain.*.enabled=false`, agent `agentctl pause --all`; Basis may lock user | Priya Deshmukh (SAP Basis) or Deployment Lead, no discussion needed | 2 min | 2 min |
| RB-T2 | Wrong financial figures in FinSight (finance spot check fails, recon break not explained within 30 min) | Disable affected domain(s) for affected tenant; version rollback if transform defect; corrective replay after fix | Zetheta Integration Lead with finance validation lead | 15 min | 5 min (flag) / 15 min (version) |
| RB-T3 | Canary green error rate > 2% for 10 min, or DLQ rate > 5x baseline | Automatic canary abort (`canaryPercent=0`); keep blue | Automatic; Deployment Lead confirms | 0 min (auto) | 1 min |
| RB-T4 | P1 alert caused by the release not mitigated in 30 min (ALR-001, -002, -003, -017, -028) | Version rollback of the faulty component | Zetheta Integration Lead | 10 min | 15 min |
| RB-T5 | Security issue: token leakage, wrong tenant data (cross-tenant), auth failures to SAP or FinSight caused by the release | Disable all domains for affected tenant; rotate secrets; version rollback | Integration Lead + Rajesh Venkataraman (client security) | 10 min | 10 min |
| RB-T6 | Ingestion Gateway health failing after deploy | ECS deployment circuit breaker auto-rollback, or manual previous task definition | Automatic / Deployment Lead | 5 min | 10 min |
| RB-T7 | FinSight platform fault (5xx, tenant locked) | No rollback; Loader pauses (breaker), Kafka buffers; escalate to Marcus Wei | Marcus Wei / Integration Lead | 30 min | n/a |
| RB-T8 | Go-live window runs past 13:00 with GO-4 not passed | Stop at current state, flags off, reschedule wave | Rajesh Venkataraman (change owner) | 10 min | 5 min |

### 11.3 Rollback commands

```bash
# R1 stop data flow for a domain/tenant (< 1 min)
flagctl --dsn "$PGCTL" set domain.gl.enabled=false --tenant TNT-MER-MC01 --ticket CHG-MER-<nnnn>
# R1-all emergency stop
flagctl --dsn "$PGCTL" set 'domain.*.enabled=false' --tenant ALL --ticket CHG-MER-<nnnn>
ansible -i inventories/prd agent-vm-a -m shell -a "/opt/mer-int/agent/bin/agentctl pause --all --reason CHG-MER-<nnnn>"

# R2 canary abort / switch back to blue (upgrades)
flagctl --dsn "$PGCTL" set rollout.gl.canaryPercent=0 rollout.gl.activeColour=blue --tenant ALL

# R3 version rollback of an EKS app (Argo CD history)
argocd app history mer-int-transform-gl            # note previous ID
argocd app rollback mer-int-transform-gl <ID> && argocd app wait mer-int-transform-gl --health --timeout 300
argocd app rollback mer-int-loader-gl <ID>    && argocd app wait mer-int-loader-gl --health --timeout 300

# R4 Ingestion Gateway previous task definition
aws ecs update-service --cluster mer-int-prd-ecs --service ingestion-gateway --task-definition ingestion-gateway:<previous-rev>
aws ecs wait services-stable --cluster mer-int-prd-ecs --services ingestion-gateway

# R5 agent previous version
ansible-playbook -i inventories/prd agent_deploy.yml -e agent_version=<previous> --limit agent-vm-b
ansible-playbook -i inventories/prd agent_failover.yml -e target=agent-vm-b

# R6 DAGs back to previous bundle and pause
aws s3 sync s3://mer-int-prd-mwaa-dags/releases/<previous>/dags/ s3://mer-int-prd-mwaa-dags/dags/ --delete
#   airflow dags pause odp_delta_gl  (repeat per DAG)

# R7 last resort: restore control store snapshot to a new instance (data corruption only; 30-45 min, outside the 15-min target)
aws rds restore-db-instance-from-db-snapshot --db-instance-identifier mer-int-prd-control-restore --db-snapshot-identifier pre-$REL-control-<TS>
```

After any rollback: confirm POST-01..POST-13, check recon for affected batches, record timings, and notify stakeholders (D9 template "service change / rollback notice").

### 11.4 Re-processing after rollback
1. Identify affected batches: `psql "$PGCTL" -c "select batch_id from batch_registry where transform_version='<bad>'"`.
2. Fix and redeploy (section 8).
3. Replay from raw: Ops Console "Replay by batch" (D4 section 8.6) with the fixed version; idempotency keys and higher `changeSeq` make the correction an upsert.
4. Run `recon_batch` for the batches and the daily recon; attach the report to the change ticket.

### 11.5 DR region failover drill (ap-south-2)
Run once before Wave 3 and then every 6 months (NFR-10: RTO 4 h, RPO 15 min). Steps: build EKS/MSK in ap-south-2 from Terraform (`terraform -chdir=infra/dr apply -var env=prd-dr`), restore RDS from the latest cross-region snapshot copy, point agent to the DR ALB (DNS `ingest.mer-int.internal` weighted record), replay from the replicated raw bucket, run recon. Data stays in India throughout. Evidence goes to Internal Audit.

## 12. Hypercare plan (2 weeks per wave)

| Item | Week 1 | Week 2 |
|---|---|---|
| Coverage | FDE on-site/remote 07:00-21:00 IST Mon-Sat, PagerDuty 24x7 for P1; Integration Lead on standby | FDE business hours + PagerDuty |
| Daily checks | 07:30: Tier 3 load done by 07:00 (POST-09); 08:30: daily recon (D5) - zero unexplained breaks before 09:00; 12:00 and 17:00: MON-001..012 review; DLQ and BEQ ageing | 08:30 recon review and 17:00 dashboard review |
| Daily stand-up | 09:15, 15 min: FDE, Integration Lead, Priya, finance validation lead; Marcus on request | 09:15, 3 times a week |
| Reporting | Daily status email to Rajesh, Priya, Marcus, finance; daily recon report to Dr. Kulkarni | Weekly report; CFO one-page update at end of hypercare |
| SAP impact review | Daily ST03N/SM66 comparison by Priya | Twice a week |
| Exit criteria | - | 10 consecutive business days: Tier 1 P95 <= 45 min, availability >= 99.5%, 0 unexplained breaks, 0 P1, DLQ items older than 24 h = 0, BEQ acknowledged within 1 business day, runbooks used at least once by client L1 |
| Handover | - | Knowledge transfer sessions (D9b), RACI handover signed, PagerDuty schedule moves to BAU rota |

## 13. Operational runbooks (RB-01 .. RB-17)

Alert IDs and thresholds are defined in D6 (`docs/D6_Monitoring_Alerting_Specification_v1.md`, `monitoring/prometheus_alert_rules.yaml`); error codes in D4. Each runbook: symptoms, first 5 minutes, diagnosis, fix, close.

<a id="rb-03"></a>
### RB-03 DLQ growing (ALR-003 DlqDepthCritical > 500, ALR-023 DlqMessageAged)
1. **First 5 min:** Grafana MON-005 by domain and error code; check MON-004 for a matching error spike. If one error code dominates and is CLS-PRM/SYS (e.g. ERR-LOAD-009, ERR-MAP-014, ERR-LOAD-015), it is a systemic fault, not bad data.
2. **Diagnose:** `psql "$PGCTL" -c "select domain,error_code,error_class,count(*),min(created_at) from dlq_index where status='OPEN' group by 1,2,3 order by 4 desc limit 10"`. Open one record in the Ops Console (payload, trace link).
3. **Systemic (one code, many records):** if caused by a new release -> section 11 (RB-T3/RB-T4). If FinSight contract change (ERR-LOAD-009) -> contact Marcus Wei, pause domain (`domain.<slug>.enabled=false`). If poison messages (ERR-MAP-014) -> check `integration_control.inflight`.
4. **Data quality (CLS-DQ-01/02):** confirm routed to BEQ owners (RB-14); no technical action.
5. **Fix and replay:** after the root cause is fixed, dry-run then replay by filter (domain + error code + time range) in the Ops Console; > 1,000 messages needs `INT-OPS-APPROVER`.
6. **Close:** depth < 500 and falling, oldest OPS item < 24 h, recon re-run for affected dates.

<a id="rb-05"></a>
### RB-05 SAP RFC pool exhaustion / SAP authorisation (ALR-005 SapRfcPoolHigh > 35, ALR-025 SapAuthFailure; ERR-EXT-002, ERR-EXT-007)
1. **First 5 min:** MON-007 session utilisation by domain (OData + RFC sessions against the budget of 40 = 28 OData + 12 RFC); agent automatically stops admitting new SAP sessions until < 30. Call Priya Deshmukh if > 38 or if dialog users report slowness.
2. **Diagnose:** [AGENT] `agentctl pool show` (sessions per domain vs quota); [SAP] SM04/SM66 filter user `INT_FINSIGHT`, look for long-running sessions; ST22 dumps.
3. **Fix:** kill stuck sessions (Basis, SM04), `agentctl pool drain --domain <slug>` for a looping domain; never raise the pool above 40. If Tier 3 or backfill runs during business hours, pause it (`airflow dags pause md_*` / `hist_load`).
4. **Auth failure (ERR-EXT-007):** check certificate expiry (STRUST), user lock (SU01), role changes (SUIM change documents); Basis fixes; agent resumes on next cycle.
5. **Close:** pool < 30 for 15 min, no ERR-EXT-002 in 30 min, SAP response time normal.

<a id="rb-06"></a>
### RB-06 ODP delta failure (ALR-006 OdpDeltaMissed; ERR-EXT-004, ERR-EXT-008, ERR-EXT-011, ERR-EXT-003)
1. **First 5 min:** MON-001/MON-009 shows the stale domain; confirm not in blackout or SAP maintenance (`calendar` table).
2. **Diagnose:** agent log `event=odp.delta.*` for the provider; [SAP] ODQMON: subscriber `INT_FINSIGHT`, request status (running/locked/error), queue size; RSA1/ODQ cleanup job history.
3. **Locked/running request (ERR-EXT-008):** wait for it to finish; do not start a parallel delta. If hung > 30 min, Basis cancels the request in ODQMON; agent repeats with the previous token.
4. **Empty delta despite changes (ERR-EXT-004):** agent retried once after 5 min; compare control `$count`; Basis checks ODQ for the subscription.
5. **Token unknown / subscription invalid (ERR-EXT-011 / ERR-EXT-003):** domain halted automatically. Integration Lead approves controlled re-init: `agentctl odp reinit --source SRC-00x --gap-fill-from <last-token-timestamp>`; for ERR-EXT-003 follow RB-12 first.
6. **Close:** next scheduled delta succeeds, freshness back under SLA, recon for the gap period = 0 variance.

<a id="rb-08"></a>
### RB-08 FinSight token failure (ALR-012 FinSightAuthFailure, ALR-013 FinSightTokenAcquisitionFailed; ERR-LOAD-005/006/007/021/022, ERR-SYS-006)
1. **First 5 min:** MON-008 `finsight_token_expiry_seconds` per tenant. If expiry > 300 s, the current token still works: no data impact yet.
2. **Diagnose by code:** ERR-LOAD-022 (token endpoint timeout/5xx) -> FinSight auth side, contact Marcus Wei; ERR-LOAD-021 (`invalid_client`) -> secret rotated or revoked; ERR-LOAD-007 (`INSUFFICIENT_SCOPE`) -> scope removed; ERR-LOAD-006 (`INVALID_TOKEN`) -> issuer/key change; ERR-SYS-006 -> Secrets Manager access.
3. **Test manually:** token `curl` from section 7 step 15 for the tenant.
4. **Fix:** rotated secret -> update `mer-int/<env>/finsight/<tenant>` (`aws secretsmanager put-secret-value`), External Secrets refreshes within 5 min, restart not required; scope -> Marcus restores scope; no blind retries (Loader pauses the tenant, Kafka buffers).
5. **Close:** token refresh succeeds, backlog drained, no 401/403 in 30 min; security team informed for ERR-LOAD-006/021.

<a id="rb-04"></a>
### RB-04 Reconciliation break (ALR-004 ReconciliationBreak, ALR-027 ReconJobNotCompleted; ERR-RECON-001..009)
1. **First 5 min:** MON-006: domain, company code, variance amount, break type. Break report attached to the alert.
2. **Classify:** count mismatch (ERR-RECON-001) -> check DLQ/BEQ and in-flight batches (often explained by records still in BEQ or a batch still processing); checksum variance (ERR-RECON-002) -> compare record hashes for the batch, find lines with different amounts; RI (ERR-RECON-003) -> missing master data, trigger `md_costcentre_daily` / `md_profitcentre_daily`; orphan in target (ERR-RECON-005) -> reversal or deletion not propagated, trace via `finsightRecordId`; subledger vs GL or intercompany variance (ERR-RECON-007) -> break report to the GL/AP/AR owner; monthly trial balance variance (ERR-RECON-008) -> drill down by account and period and classify into BRK-01..04; record in the wrong tenant (ERR-RECON-009, P1) -> stop the Loader for that tenant, purge with Marcus Wei, fix the tenant map, replay (RB-13).
3. **Fix:** replay missing/wrong records from raw (RB-03 step 5); for master data, resync then auto-replay parked records.
4. **Recon job late (ALR-027):** Airflow re-triggers `recon_daily` once; if it fails, check `recon_db` (CPU, locks) and run manually: `airflow dags trigger recon_daily --conf '{"date":"<yyyy-mm-dd>"}'`.
5. **Deadline:** every break explained or fixed by 09:00 IST T+1; otherwise inform Dr. Kulkarni and the CFO office with the break list (D9).
6. **Close:** recon `RECONCILED`, break record kept with resolution note.

<a id="rb-01"></a>
### RB-01 Pipeline health / freshness (ALR-001, ALR-009, ALR-033)
Check MON-001 for the RED domain; if paused by calendar, no action. Otherwise follow the cause: extraction (RB-06), Kafka lag (RB-10), Loader breaker (RB-09), tenant (RB-13). CFO office notice if Tier 1 stale > 4 h.

<a id="rb-02"></a>
### RB-02 Error spikes (ALR-002, ALR-010)
MON-004 by error class. TRN classes -> check the downstream (RB-09 FinSight, RB-06 SAP). PRM/SYS after a release -> section 11. Retry budget caps retries automatically.

<a id="rb-07"></a>
### RB-07 Constraint violation (ALR-007 BatchWindowViolation, ALR-008 BandwidthBusinessHoursExceeded)
Immediately pause the offending job (`agentctl pause --source <id>`), inform Priya / Rajesh, verify `calendar` rows and shaper config; root cause before resuming.

<a id="rb-09"></a>
### RB-09 FinSight rate limit, circuit, latency (ALR-011, ALR-014, ALR-015, ALR-016)
Check MON-008 headroom and MON-012. Per tenant the Loader uses at most 480 req/min for normal load + 60 req/min retry budget = 540 of 600 (60 req/min headroom, D4 section 4.4). 429s: confirm Retry-After honoured, reduce historical/backfill traffic. Breaker open: check FinSight status with Marcus Wei; data waits in Kafka. Latency: compare per endpoint, consider smaller batches.

<a id="rb-10"></a>
### RB-10 Kafka (ALR-017 KafkaBrokerDown, ALR-020 KafkaConsumerLagHigh)
`aws kafka list-nodes --cluster-arn $MSK_ARN`; `kafka-topics.sh --describe --under-replicated-partitions`. One broker down: no action beyond AWS case if > 30 min. Lag: check KEDA scaling (`kubectl -n $NS get hpa`), consumer errors, downstream breakers.

<a id="rb-11"></a>
### RB-11 Nodes, disk, pods (ALR-018, ALR-019, ALR-029)
Disk: archive logs (`logrotate -f`, agent `agentctl spool compact`), request expansion. Nodes: check Cluster Autoscaler/Karpenter events. CrashLoop: `kubectl -n $NS logs <pod> --previous`; poison-message handling skips after 3 crashes; roll back if release-related.

<a id="rb-12"></a>
### RB-12 Schema change (ALR-021 SchemaChangeBreaking, ALR-034 SchemaChangeAdditive)
Follow D4 section 10: additive -> continue, mapping ticket. Breaking -> confirm domain halted (`domain.<slug>.enabled=false` for transformation), notify Priya (which transport/support pack), CFO office notice for GL; update mapping, register schema, blue-green deploy, re-enable, recon.

<a id="rb-13"></a>
### RB-13 Tenant locked or unmapped (ALR-022)
`TENANT_LOCKED`: tenant paused automatically, contact Marcus Wei and the project manager; no retries. Unmapped company code (ERR-MAP-008): add tenant map entry via Git + Argo CD only after business approval.

<a id="rb-14"></a>
### RB-14 Business exceptions (ALR-024, ALR-031)
Check BEQ by owner group (D4 section 8.7). Remind owners; escalate items > 5 business days to the CFO office weekly review. ALR-031 stale exchange rate: inform finance data steward to maintain TCURR.

<a id="rb-15"></a>
### RB-15 Control store (ALR-028)
Loaders pause automatically. `aws rds describe-events --source-identifier mer-int-prd-control --duration 60`; Multi-AZ failover takes 60-120 s. If not recovering in 15 min, escalate to Marcus Wei (AWS) and consider snapshot restore (R7).

<a id="rb-16"></a>
### RB-16 Agent / Direct Connect link (ALR-030)
[AGENT] `agentctl status`, `curl` to `ingest.mer-int.internal`; network team checks DX BGP and the IPsec backup. Agent spools locally (delta tokens frozen); after restore verify spool drains and freshness recovers.

<a id="rb-17"></a>
### RB-17 Error budget burn (ALR-026, ALR-032)
Review top error sources for the period; Argo CD sync window blocks non-urgent deploys while burn is high; Integration Lead decides on release freeze.

## 14. References
- Project brief 493560B, section A7 (deployment concepts), B8.3 (constraints).
- D0, D1 (sections 10, 11.7, 13), D4 (sections 8-13), D5, D6 (sections 6 and 10), D7 (TST-NFR-008, TST-FUN-013), D9.
- Argo CD and Argo Rollouts documentation (blue-green, canary); AWS documentation for Amazon EKS, ECS deployment circuit breaker, MSK, RDS snapshots, MWAA.
- SAP Help Portal: SAP Gateway service activation (`/IWFND/MAINT_SERVICE`), ODQMON, STMS.
- Humble, J. and Farley, D., *Continuous Delivery* (blue-green, expand-contract); Google SRE Book ch. 8 "Release Engineering".
