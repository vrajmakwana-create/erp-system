| Field | Value |
|---|---|
| Document ID | D7-TST-SEC |
| Title | Security Test Scenarios TST-SEC-001 to TST-SEC-003 |
| Version | v1.0 |
| Date | Project Day 11 |
| Author | `Vinet Kakadea` |
| Status | Draft for review |

Parent document: [D7 Integration Testing Plan](../docs/D7_Integration_Testing_Plan_v1.md). Requirement IDs from D0; error and alert IDs from D4. Common preconditions CP-1..CP-5 from [TST_Functional.md](TST_Functional.md) apply. TST-SEC-004 (data residency) is in [TST_Additional.md](TST_Additional.md).

Default environment: **QAS**. Security tests are run only against Meridian-owned QAS resources and the FinSight sandbox tenants, with written approval from Rajesh Venkataraman (VP IT Infrastructure) and Marcus Wei (FinSight platform) recorded in the test log. No scans are run against PRD.

---

## TST-SEC-001 OAuth token expires during extraction/load

| Field | Value |
|---|---|
| Appendix G ID | TST-SEC-001 |
| Objective | Token expiry mid-run is handled by automatic refresh with no data loss and no manual action. |
| Requirements | FR-16, NFR-15 |
| Error codes / classes | ERR-LOAD-005 (`TOKEN_EXPIRED`, RP-TOKEN), ERR-LOAD-021 (`invalid_client`), ERR-LOAD-022 (token endpoint timeout), ERR-SYS-006 (secret retrieval failure); CLS-PRM-01; ALR-012, ALR-013 |
| Priority | P1 |
| Preconditions | Sandbox OAuth client `mer-int-loader-qa` with token TTL reduced to 300 s (agreed with platform team for the test), or WireMock auth mock with the same TTL. Client secret in AWS Secrets Manager `mer-int/qa/finsight/client`. |
| Test data | 200,000 GL lines streamed over 20 minutes (spans 4 token lifetimes). |
| Automation | pytest + WireMock (forced `401 TOKEN_EXPIRED` on 3 random calls while token is still within TTL, simulating server-side revocation/clock skew). |

**Steps**
1. Start the load; record token issue/refresh events from Loader logs (`event=token_refreshed`).
2. Inject 3 forced `TOKEN_EXPIRED` responses.
3. Make the token endpoint time out for 3 minutes (WireMock delay 15 s > 10 s timeout).
4. Rotate the client secret in the sandbox without updating Secrets Manager; then update `mer-int/qa/finsight/client` and restart nothing.
5. Block Secrets Manager VPC endpoint for 5 minutes (Chaos Mesh) while a cached secret is valid.
6. Complete run; reconcile.

**Expected result / pass criteria**
- Proactive refresh at 80% of TTL (every 240 s in this test) - at least 4 refreshes; refresh uses `refresh_token` grant, falling back to `client_credentials` when the refresh token is rejected.
- Each forced 401 results in one refresh and one retry of the same request with the same `Idempotency-Key`; no record reaches DLQ.
- 200,000/200,000 records loaded, duplicates 0, recon `RECONCILED`; no human intervention.
- Token endpoint timeout: Loader keeps using the current token until expiry and retries with backoff (ERR-LOAD-022; ALR-013 fires only if token expiry gets within 300 s); no load interruption if recovered before expiry.
- Rotated secret: ERR-LOAD-021, loading for the tenant stops, ALR-013 (P1) to security and platform; after Secrets Manager update the Loader picks up the new secret within 5 minutes (secret cache TTL) and resumes with no data loss.
- Secrets Manager outage: cached secret used (ERR-SYS-006 logged), no interruption.
- Tokens never written to logs (grep of OpenSearch index for `eyJ` prefix returns 0 hits).

---

## TST-SEC-002 Invalid, expired and missing tokens / unauthorised access

| Field | Value |
|---|---|
| Appendix G ID | TST-SEC-002 |
| Objective | All unauthenticated or under-privileged requests are rejected with 401/403, are audit-logged, and expose no data. |
| Requirements | NFR-12, NFR-14, NFR-16, FR-16 |
| Error codes / classes | ERR-LOAD-006 (`INVALID_TOKEN`), ERR-LOAD-007 (`INSUFFICIENT_SCOPE`), ERR-EXT-007 (SAP certificate/authorisation failure), CLS-PRM-01, ALR-012, ALR-025 |
| Priority | P1 |
| Preconditions | Postman collection `api/postman/FDE-9B_Integration.postman_collection.json` (D2) with environment `FDE-9B_Sandbox`; OWASP ZAP 2.15 baseline + API scan profile against Ingestion Gateway (`https://ingest.mer-int-qa.internal`) and webhook `/webhooks/finsight`. |
| Test data | Tokens: none, malformed (`Bearer abc.def`), expired (exp in past), signed by wrong issuer, valid token with only `finsight.gl.write` used on `/payables:batch`, valid MC01 token used for `TNT-MER-MC02-SBX`. Agent client cert: none, expired, self-signed. Webhook: missing/invalid HMAC signature. |
| Automation | Postman/Newman negative tests (`newman run api/postman/FDE-9B_Integration.postman_collection.json --folder Auth -e api/postman/FDE-9B_Sandbox.postman_environment.json`, extended with a negative-token folder in the implementation phase), OWASP ZAP API scan in CI, pytest for mTLS (`ssl` handshake expectations). |

**Steps**
1. Send each invalid token case to FinSight DST-001/DST-002 (sandbox) and to Ingestion Gateway.
2. Connect to Ingestion Gateway without / with invalid client certificate.
3. Post webhook callbacks with bad signature.
4. Run ZAP API scan with the OpenAPI definition.
4a. SAP side (with Priya Deshmukh): call OData with an expired `INT_FINSIGHT` certificate in QAS; attempt `RFC_READ_TABLE` and an SE16-style table read with `INT_FINSIGHT`; review role in SUIM/PFCG.
4b. Ops Console: log in with a user in `INT-OPS-VIEWER` and attempt a replay; attempt a bulk replay > 1,000 messages as `INT-OPS-OPERATOR` without approver.
5. Check audit log (`integration.audit.v1` + OpenSearch `audit-*`) for every attempt.

**Expected result / pass criteria**
- Missing/malformed/expired/wrong-issuer -> 401 (`INVALID_TOKEN` or `TOKEN_EXPIRED`); wrong scope -> 403 `INSUFFICIENT_SCOPE`; cross-tenant -> 403. Loader behaviour: `INVALID_TOKEN` triggers one full re-authentication, then security alert, no further retries; `INSUFFICIENT_SCOPE` -> no retry, platform-admin alert.
- mTLS failures rejected at TLS handshake; no HTTP response body returned.
- Webhook with bad signature -> 401, payload not processed.
- SAP: expired certificate -> ERR-EXT-007, extraction for the service stops, ALR-025 to SAP Basis; `RFC_READ_TABLE` and table reads denied (no `S_TABU_DIS`/`S_TABU_NAM`; `S_RFC` limited to named function groups).
- Ops Console: viewer replay -> 403; bulk replay > 1,000 without a second approver -> blocked (four-eyes); both attempts audited.
- Response bodies contain no record data, stack traces or internal hostnames (Newman assertions).
- 100% of rejected attempts appear in the audit log within 60 s with timestamp, source IP, correlation ID, reason.
- ZAP: 0 High, 0 Medium findings unresolved (Low/Info triaged).

---

## TST-SEC-003 Encryption verification (in transit and at rest)

| Field | Value |
|---|---|
| Appendix G ID | TST-SEC-003 |
| Objective | Verify TLS 1.2+ (TLS 1.3 target) on every hop and AES-256 encryption at rest for Kafka (including DLQ topics), S3, RDS and agent local buffer. |
| Requirements | NFR-12, NFR-13, NFR-19 |
| Priority | P1 |
| Preconditions | Read-only IAM role `mer-int-qa-auditor`; `testssl.sh` 3.2 and `sslyze` on a jump host inside the Integration VPC and on the Pune agent VM. |
| Test data | n/a (configuration inspection) plus one DLQ message produced for disk-level check. |
| Automation | pytest wrapper around `testssl.sh --jsonfile`, AWS CLI checks (below); results archived as evidence for Dr. Sanjay Kulkarni (Internal Audit). |

**Steps**
1. TLS scan: `testssl.sh --protocols --ciphers sapgw-q.meridian.local:44300`, Ingestion Gateway, `api.finsight.zetheta.com:443`, `auth.finsight.zetheta.com:443`, MSK bootstrap `:9094`.
2. MSK: `aws kafka describe-cluster-v2 --cluster-arn <arn> --query 'ClusterInfo.Provisioned.EncryptionInfo'`.
3. S3: `aws s3api get-bucket-encryption --bucket mer-int-raw-aps1` (also `mer-int-claimcheck-aps1`, `mer-int-audit-aps1`); `aws s3api get-object-lock-configuration --bucket mer-int-audit-aps1`.
4. RDS: `aws rds describe-db-instances --query 'DBInstances[].{id:DBInstanceIdentifier,enc:StorageEncrypted,kms:KmsKeyId}'`.
5. EBS/EKS nodes: `aws ec2 describe-volumes --filters Name=tag:cluster,Values=mer-int-qa --query 'Volumes[?Encrypted==`false`]'`.
6. Agent VM: verify local buffer directory on LUKS-encrypted volume (`lsblk -f`, `cryptsetup status`), keystore file permissions 600.
7. Packet capture (tcpdump) on agent egress for 60 s; confirm no plaintext payload.

**Expected result / pass criteria**
- All endpoints: TLS 1.0/1.1 disabled, TLS 1.2 and 1.3 enabled (agent <-> Ingestion Gateway: TLS 1.3 only with mTLS); no ciphers rated weak/insecure; certificates valid >= 30 days.
- MSK: `EncryptionInTransit.ClientBroker=TLS`, `InCluster=true`, at-rest KMS CMK (AES-256-GCM) - covers all topics including `dlq.*.v1`.
- S3: default SSE-KMS on all 3 buckets; audit bucket Object Lock COMPLIANCE mode, 8-year retention.
- RDS `integration_control` and `recon_db`: `StorageEncrypted=true` with CMK. Unencrypted EBS volumes = 0.
- Agent buffer on encrypted volume (AES-256-XTS); tcpdump shows only TLS records.
- Logs: PAN/GSTIN masked in OpenSearch (sample 1,000 log lines, 0 unmasked values, NFR-19).
