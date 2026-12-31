"""Builds the Postman collection and environment for the local simulation (sim/).

The requests match the routes in sim/mock_sap/app.py and sim/mock_finsight/app.py. The example batch
body is taken from mock FinSight (EXAMPLE_BATCH), so it always passes the DST-001 contract.

Run from the repository root:  .\\venv\\Scripts\\python.exe tools\\build_postman_local.py
"""
from __future__ import annotations

import copy
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sim.common.config import get_settings  # noqa: E402
from sim.mock_finsight.app import EXAMPLE_BATCH  # noqa: E402
from sim.domain_contracts import ALL_DOMAIN_SCOPES  # noqa: E402
from sim.mock_sap.sources import SOURCES, Source  # noqa: E402

ALL_SCOPES = "finsight.gl.write " + ALL_DOMAIN_SCOPES  # GL plus DST-002..DST-012

OUT_DIR = ROOT / "api" / "postman"
COLLECTION_FILE = OUT_DIR / "FDE-9B_LocalSim.postman_collection.json"
ENVIRONMENT_FILE = OUT_DIR / "FDE-9B_LocalSim.postman_environment.json"

SAP_GL = "{{sapBaseUrl}}/sap/opu/odata/sap/ZFI_GL_JOURNALENTRY_ODP_SRV/FactsOfJournalEntryItem"
SAP_RECON = "{{sapBaseUrl}}/sap/opu/odata/sap/ZFI_GL_RECON_SRV/DocumentTotals"
FS_API = "{{finsightBaseUrl}}/api/v2/tenants/{{tenantId}}"


def _id(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"fde-9b-local/{name}"))


def _url(raw: str, query: list[tuple[str, str, bool]] | None = None) -> dict:
    # Postman reads host/path/query, not only raw, so split the URL into its parts.
    scheme, _, rest = raw.partition("://") if "://" in raw else ("", "", raw)
    host_port, _, path = rest.partition("/")
    host, _, port = host_port.partition(":") if not host_port.startswith("{{") else (host_port, "", "")
    url: dict = {"raw": raw, "host": [host], "path": path.split("/") if path else []}
    if scheme:
        url["protocol"] = scheme
    if port:
        url["port"] = port
    if query:
        url["query"] = [{"key": k, "value": v, "disabled": not on} for k, v, on in query]
        enabled = [f"{k}={v}" for k, v, on in query if on]
        if enabled:
            url["raw"] = raw + "?" + "&".join(enabled)
    return url


def request(name: str, method: str, raw_url: str, *, description: str = "", query=None, headers=None,
            body=None, form=None, auth: str = "bearer", tests: str | None = None,
            prerequest: str | None = None) -> dict:
    req: dict = {"method": method, "header": [], "url": _url(raw_url, query), "description": description}
    if auth in ("sap", "sap_wrong"):
        password = "{{sapPassword}}" if auth == "sap" else "{{sapWrongPassword}}"
        req["auth"] = {"type": "basic", "basic": [
            {"key": "username", "value": "{{sapUser}}", "type": "string"},
            {"key": "password", "value": password, "type": "string"}]}
    elif auth == "bearer":
        req["auth"] = {"type": "bearer", "bearer": [
            {"key": "token", "value": "{{accessToken}}", "type": "string"}]}
    else:
        req["auth"] = {"type": "noauth"}
    for key, value in (headers or {}).items():
        req["header"].append({"key": key, "value": value})
    if body is not None:
        req["header"].append({"key": "Content-Type", "value": "application/json"})
        req["body"] = {"mode": "raw", "raw": json.dumps(body, indent=2, default=str),
                       "options": {"raw": {"language": "json"}}}
    if form is not None:
        req["body"] = {"mode": "urlencoded",
                       "urlencoded": [{"key": k, "value": v, "type": "text"} for k, v in form]}
    item: dict = {"id": _id(name), "name": name, "request": req, "event": []}
    if prerequest:
        item["event"].append({"listen": "prerequest",
                              "script": {"type": "text/javascript", "exec": prerequest.strip().splitlines()}})
    if tests:
        item["event"].append({"listen": "test",
                              "script": {"type": "text/javascript", "exec": tests.strip().splitlines()}})
    return item


def folder(name: str, description: str, items: list[dict]) -> dict:
    return {"id": _id("folder/" + name), "name": name, "description": description, "item": items}


# --- test scripts -------------------------------------------------------------------------------

SAVE_TOKEN = """
pm.test("200 token issued", () => pm.response.to.have.status(200));
const body = pm.response.json();
pm.environment.set("accessToken", body.access_token);
pm.environment.set("refreshToken", body.refresh_token);
pm.test("Bearer token with expiry", () => {
  pm.expect(body.token_type).to.eql("Bearer");
  pm.expect(body.expires_in).to.be.above(0);
});
"""

SAVE_DELTA = """
pm.test("200 OData page", () => pm.response.to.have.status(200));
const d = (pm.response.json() || {}).d || {};
pm.test("has results", () => pm.expect(d.results).to.be.an("array"));
const link = d.__delta || d.__next || "";
const delta = (link.match(/!deltatoken='([^']+)'/) || [])[1];
const skip = (link.match(/\\$skiptoken='([^']+)'/) || [])[1];
if (delta) { pm.environment.set("deltaToken", delta); console.log("next deltaToken", delta); }
pm.environment.set("skipToken", skip || "");
if (skip) console.log("more pages: skipToken", skip);
"""

FRESH_IDEMPOTENCY = """
// New Idempotency-Key, batchId and record keys every time, so each send is a new call.
// FinSight accepts a batchId only once per tenant (409 DUPLICATE_ENTRY otherwise).
const hex = () => [...Array(64)].map(() => Math.floor(Math.random() * 16).toString(16)).join("");
const d = new Date(), p = (n) => String(n).padStart(2, "0");
const stamp = `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}${p(d.getHours())}${p(d.getMinutes())}`;
const batchId = `BATCH-GL-${stamp}-${String(Math.floor(Math.random() * 1000)).padStart(3, "0")}`;
pm.variables.set("newBatchId", batchId);
pm.variables.set("idemHeader", "postman-" + Date.now());
pm.variables.set("recKey1", hex());
pm.variables.set("recKey2", hex());
"""

REPLAY_SETUP = """
// Create the key, batchId and record keys once, then reuse them: the second send replays the stored answer.
const hex = () => [...Array(64)].map(() => Math.floor(Math.random() * 16).toString(16)).join("");
if (!pm.collectionVariables.get("replayKey")) {
  const d = new Date(), p = (n) => String(n).padStart(2, "0");
  const stamp = `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}${p(d.getHours())}${p(d.getMinutes())}`;
  pm.collectionVariables.set("replayKey", "postman-replay-" + Date.now());
  pm.collectionVariables.set("replayBatchId", `BATCH-GL-${stamp}-${String(Math.floor(Math.random() * 1000)).padStart(3, "0")}`);
  pm.collectionVariables.set("replayRec1", hex());
  pm.collectionVariables.set("replayRec2", hex());
}
"""

REPLAY_TESTS = """
pm.test("202 accepted", () => pm.response.to.have.status(202));
const replayed = pm.response.headers.get("Idempotent-Replayed") === "true";
console.log(replayed ? "Stored answer replayed (Idempotent-Replayed: true)" : "First send stored; send again to see the replay");
"""

SKIP_WITHOUT_SKIPTOKEN = """
if (!pm.environment.get("skipToken")) {
  console.log("No more pages: the previous response had the delta link.");
  pm.execution.skipRequest();
}
"""

NEXT_PAGE_TESTS = SAVE_DELTA + """
// Keep reading pages until the last one, which carries the delta token.
if (pm.environment.get("skipToken")) pm.execution.setNextRequest(pm.info.requestName);
"""

SKIP_WITHOUT_DELTATOKEN = """
if (!pm.environment.get("deltaToken")) {
  console.log("No deltaToken yet: run the initial load (and its next pages) first.");
  pm.execution.skipRequest();
}
"""

BATCH_ACCEPTED = """
pm.test("202 accepted", () => pm.response.to.have.status(202));
const body = pm.response.json();
if (body.batchId) pm.environment.set("batchId", body.batchId);
pm.test("records accepted", () => pm.expect(body).to.have.property("batchId"));
"""

EXPECT_STATUS = """
pm.test("status {code}", () => pm.response.to.have.status({code}));
"""


def expect(code: int) -> str:
    return EXPECT_STATUS.replace("{code}", str(code))


DOMAIN_FRESH_KEYS = """
// New batchId and record key every send. FinSight accepts a batchId only once per tenant.
const hex = () => [...Array(64)].map(() => Math.floor(Math.random() * 16).toString(16)).join("");
const d = new Date(), p = (n) => String(n).padStart(2, "0");
const stamp = `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}${p(d.getHours())}${p(d.getMinutes())}`;
pm.variables.set("newBatchId", `BATCH-{prefix}-${stamp}-${String(Math.floor(Math.random() * 500) + 500).padStart(3, "0")}`);
pm.variables.set("idemHeader", "postman-" + Date.now());
pm.variables.set("recKey1", hex());
"""


def domain_examples() -> dict[str, dict]:
    """One valid FinSight record per domain (tenant TNT-MER-MC01-SBX), built by the real mapping from
    generated SAP data, so the example bodies always pass the DST-002..DST-012 contracts."""
    import random
    from datetime import date, datetime, timezone

    from sim.domains import mapping as domain_mapping
    from sim.domains.load import wire_record
    from sim.domains.registry import DOMAINS
    from sim.domains.transform import to_record
    from sim.mock_sap import source_generators as generators
    from sim.mock_sap.sources import SOURCES

    today = date(2026, 12, 23)
    context = domain_mapping.Context(environment="DEV", as_of=today)
    examples = {}
    for source in SOURCES.values():
        domain = DOMAINS[source.name]
        gen_context = generators.GenContext(random.Random(7), today, "20261223043000", ["MC01"])
        records = [record for group in source.generate(gen_context, [], 3) for record in group]
        unit = [record for record in records if domain.unit_of(record) == domain.unit_of(records[0])]
        built = domain.build(unit, context)[0]
        message = {"id": 1, "batch_id": f"BATCH-{domain.prefix}-202612231000-001",
                   "payload": {"extractedAt": datetime(2026, 12, 23, 4, 30, tzinfo=timezone.utc)
                               .isoformat().replace("+00:00", "Z")}}
        examples[source.name] = wire_record(domain, to_record(domain, built, context, message))
    return examples


def domain_folder(batch_headers: dict) -> dict:
    """Folder 4b: one batch request per destination DST-002..DST-012, plus the cost centre PUT."""
    from sim.domain_contracts import ENDPOINTS
    from sim.domains.registry import DOMAINS

    examples = domain_examples()
    items = []
    for name, endpoint in ENDPOINTS.items():
        record = copy.deepcopy(examples[name])
        record["idempotencyKey"] = "{{recKey1}}"
        body = {"batchId": "{{newBatchId}}", "sourceSystem": "S4H-MER-DEV", "domain": name,
                "extractedAt": "2026-12-23T04:30:00Z", "recordCount": 1, "records": [record]}
        items.append(request(
            f"{endpoint.dst_id} {endpoint.title} batch", "POST", f"{FS_API}/{endpoint.resource}:batch",
            headers={**batch_headers, "X-Batch-ID": "{{newBatchId}}"},
            description=f"`{endpoint.record_field}` records, scope `{endpoint.scope}`. The example record was "
                        f"built by sim/domains/mapping.py from generated {DOMAINS[name].source_id} data. "
                        "Each send gets a new batchId and record key, so a resend is UPDATED, not UNCHANGED.",
            body=body, prerequest=DOMAIN_FRESH_KEYS.replace("{prefix}", DOMAINS[name].prefix),
            tests=BATCH_ACCEPTED))
    put_record = copy.deepcopy(examples["costcentre"])
    cost_centre_id = put_record["costCentre"]["costCentreId"]
    items.append(request(
        "DST-004 Cost centre single upsert (PUT)", "PUT", f"{FS_API}/cost-centres/{cost_centre_id}", body=put_record,
        description="Full replacement of one cost centre. 201 when created, 200 when updated or unchanged; "
                    "the path id and tenant must equal the body.",
        tests='pm.test("201 or 200", () => pm.expect(pm.response.code).to.be.oneOf([200, 201]));'))
    return folder("4b. FinSight API (DST-002 to DST-012, port 8002)",
                  "The other 11 destinations. Bearer token from folder 3 (it asks for every write scope). "
                  "Bodies are for tenant TNT-MER-MC01-SBX, so keep `tenantId` = TNT-MER-MC01-SBX.", items)


def for_source(script: str, name: str) -> str:
    """A paging/delta script that keeps its tokens in per-source variables, e.g. deltaToken_ap."""
    return script.replace("deltaToken", f"deltaToken_{name}").replace("skipToken", f"skipToken_{name}")


FULL_PAGE_TESTS = """
pm.test("200 OData page", () => pm.response.to.have.status(200));
const d = (pm.response.json() || {}).d || {};
pm.test("has results", () => pm.expect(d.results).to.be.an("array"));
pm.test("full extraction: no delta link", () => pm.expect(d).to.not.have.property("__delta"));
"""


def source_folder(source: Source) -> dict:
    """Requests for one of the sources SRC-002 to SRC-012: initial load, next page and next changes
    (delta sources) or full read pages (SRC-011)."""
    url = "{{sapBaseUrl}}" + source.path
    name = source.name
    company_filter = (f"{source.company_field} eq 'MC01'", False)
    if source.delta:
        items = [
            request(f"{source.source_id} initial load (no token)", "GET", url, auth="sap",
                    description=f"Every change of {source.title} so far, 10 rows per page. Saves "
                                f"`skipToken_{name}` (more pages) or `deltaToken_{name}` (last page).",
                    query=[("$top", "10", True), ("$inlinecount", "allpages", True), ("$format", "json", True),
                           ("$filter", *company_filter)],
                    tests=for_source(SAVE_DELTA, name)),
            request(f"{source.source_id} next page (skiptoken)", "GET", url, auth="sap",
                    description="Continues the paged read until the last page, which holds the delta token.",
                    query=[("$skiptoken", f"'{{{{skipToken_{name}}}}}'", True), ("$top", "10", True)],
                    prerequest=for_source(SKIP_WITHOUT_SKIPTOKEN, name),
                    tests=for_source(NEXT_PAGE_TESTS, name)),
            request(f"{source.source_id} next changes (with token)", "GET", url, auth="sap",
                    description="Only changes after the saved token. Run 'Generate data for SRC-002..012' "
                                "again first to see new (C) and changed (U) records.",
                    query=[("!deltatoken", f"'{{{{deltaToken_{name}}}}}'", True), ("$top", "100", True),
                           ("$inlinecount", "allpages", True)],
                    prerequest=for_source(SKIP_WITHOUT_DELTATOKEN, name), tests=for_source(SAVE_DELTA, name)),
        ]
    else:
        items = [
            request(f"{source.source_id} full read (first page)", "GET", url, auth="sap",
                    description="Full extraction: always the current totals, no delta link. 50 rows per page.",
                    query=[("$top", "50", True), ("$inlinecount", "allpages", True), ("$format", "json", True),
                           ("$filter", *company_filter)],
                    tests=FULL_PAGE_TESTS + for_source(SAVE_DELTA, name)),
            request(f"{source.source_id} full read (next page)", "GET", url, auth="sap",
                    query=[("$skiptoken", f"'{{{{skipToken_{name}}}}}'", True), ("$top", "50", True)],
                    prerequest=for_source(SKIP_WITHOUT_SKIPTOKEN, name),
                    tests=FULL_PAGE_TESTS + for_source(NEXT_PAGE_TESTS, name)),
            request(f"{source.source_id} delta token rejected (400)", "GET", url, auth="sap",
                    description="A full extraction has no delta queue, so a delta token is a bad request.",
                    query=[("!deltatoken", "'D000000000001'", True)], tests=expect(400)),
        ]
    return folder(f"{source.source_id} {source.title}", f"`{source.path}`, table `{source.table.name}` in "
                  f"fde_sap. Key: {', '.join(source.key_fields)}.", items)


def batch_body(templated_keys: bool) -> dict:
    body = copy.deepcopy(EXAMPLE_BATCH)
    if templated_keys:
        body["batchId"] = "{{newBatchId}}"
        body["records"][0]["idempotencyKey"] = "{{recKey1}}"
        body["records"][1]["idempotencyKey"] = "{{recKey2}}"
    else:
        body["batchId"] = "{{replayBatchId}}"
        body["records"][0]["idempotencyKey"] = "{{replayRec1}}"
        body["records"][1]["idempotencyKey"] = "{{replayRec2}}"
    return body


def build() -> tuple[dict, dict]:
    settings = get_settings()
    batch_headers = {"Idempotency-Key": "{{idemHeader}}", "X-Correlation-ID": "{{$guid}}",
                     "X-Batch-ID": "{{newBatchId}}", "X-Source-System": "S4H-MER-DEV"}
    post_batch_url = FS_API + "/journal-entries:batch"

    sap = folder("2. Mock SAP OData (SRC-001, port 8001)", "Mock SAP Gateway, ODP delta over OData. Basic auth "
                 "with the technical user from .env (SAP_USER / SAP_PASSWORD).", [
        request("GL delta - initial load (no token)", "GET", SAP_GL, auth="sap",
                description="First read: returns every change, 5 rows per page so paging is visible. "
                            "The test script saves `skipToken` (more pages) or `deltaToken` (last page).",
                query=[("$top", "5", True), ("$inlinecount", "allpages", True), ("$format", "json", True),
                       ("$filter", "RBUKRS eq 'MC01'", False)],
                tests=SAVE_DELTA),
        request("GL delta - next page (skiptoken)", "GET", SAP_GL, auth="sap",
                description="Continues a paged read. In the Collection Runner it repeats until the last "
                            "page, which holds the delta token. Send it by hand to step one page at a time.",
                query=[("$skiptoken", "'{{skipToken}}'", True), ("$top", "5", True)],
                prerequest=SKIP_WITHOUT_SKIPTOKEN, tests=NEXT_PAGE_TESTS),
        request("GL delta - next changes (with token)", "GET", SAP_GL, auth="sap",
                description="Reads only changes after `deltaToken`. Run 'Generate documents' again first "
                            "to see new rows; with no new changes `results` is empty.",
                query=[("!deltatoken", "'{{deltaToken}}'", True), ("$top", "100", True),
                       ("$inlinecount", "allpages", True)],
                prerequest=SKIP_WITHOUT_DELTATOKEN, tests=SAVE_DELTA),
        request("Document control totals (recon)", "GET", SAP_RECON, auth="sap",
                description="Per-document line count and debit/credit totals for the token range "
                            "(fromToken, toToken]. The Reconciliation Service compares these with FinSight.",
                query=[("fromToken", "D000000000000", True), ("toToken", "{{deltaToken}}", True)],
                prerequest=SKIP_WITHOUT_DELTATOKEN, tests=expect(200)),
        request("GL delta - wrong password (401)", "GET", SAP_GL, auth="sap_wrong",
                description="Right user, wrong password (`sapWrongPassword`): SAP returns 401 (CLS-PRM-01).",
                tests=expect(401)),
    ])

    sap_admin = folder("1. Mock SAP admin (simulation controls)", "Not part of the SAP API. Run 'Generate "
                       "documents' first so the OData reads in folder 2 return rows.", [
        request("Generate documents", "POST", "{{sapBaseUrl}}/admin/generate", auth="none",
                description="Simulates users posting journal entries. `bad_count` creates documents that "
                            "fail data quality (quarantined to beq.gl.v1). Allowed `bad_kinds` are listed "
                            "in sim/mock_sap/generator.py.",
                body={"count": 20, "bad_ratio": 0.0, "bad_count": 2, "special_ratio": 0.05,
                      "reversal_ratio": 0.0, "fx_ratio": 0.1, "company_codes": ["MC01", "MC02", "MC03"],
                      "seed": 42},
                tests=expect(200)),
        request("Stats (rows, documents, current token)", "GET", "{{sapBaseUrl}}/admin/stats", auth="none",
                description="GL totals at the top level, rows and current delta token of every other "
                            "source under `sources`.",
                tests=expect(200)),
        request("Generate data for SRC-002..012", "POST", "{{sapBaseUrl}}/admin/sources/generate", auth="none",
                description="Simulates business activity in AP, AR, cost and profit centres, material "
                            "ledger, purchase and sales orders, fixed assets, bank statements, budget and "
                            "inventory. Missing master data is loaded first, then `count` events per source. "
                            "`sources` takes ids (SRC-007) or names (po); leave it out for all 11.",
                body={"sources": [source.name for source in SOURCES.values()], "count": 10,
                      "company_codes": ["MC01", "MC02", "MC03"], "seed": 42},
                tests=expect(200)),
        request("Inject fault (503, mid-batch)", "POST", "{{sapBaseUrl}}/admin/faults", auth="none",
                description="mode: timeout | 503 | 500 | 401 | drop. `skip` lets that many calls succeed "
                            "first (SAP outage mid-batch, TST-FIN-001).",
                body={"mode": "503", "count": 5, "skip": 1, "delay": 65.0}, tests=expect(200)),
        request("Clear faults", "DELETE", "{{sapBaseUrl}}/admin/faults", auth="none", tests=expect(200)),
    ])

    sap_sources = folder("2b. Mock SAP OData (SRC-002 to SRC-012, port 8001)",
                         "The other 11 SAP sources, with the same paging and delta behaviour as the GL. Run "
                         "'Generate data for SRC-002..012' in folder 1 first. Each source keeps its own "
                         "tokens (`deltaToken_<name>`, `skipToken_<name>`). SRC-011 is a full extraction "
                         "without delta tokens. These sources are not extracted by the pipeline workers.",
                         [source_folder(source) for source in SOURCES.values()])

    oauth = folder("3. FinSight OAuth 2.0", "Client credentials from .env (FINSIGHT_CLIENT_ID / "
                   "FINSIGHT_CLIENT_SECRET). The test script saves `accessToken`, used by folder 4.", [
        request("Get access token (client credentials)", "POST", "{{finsightBaseUrl}}/oauth2/token",
                auth="none",
                form=[("grant_type", "client_credentials"), ("client_id", "{{clientId}}"),
                      ("client_secret", "{{clientSecret}}"), ("scope", ALL_SCOPES)],
                tests=SAVE_TOKEN),
        request("Refresh access token", "POST", "{{finsightBaseUrl}}/oauth2/token", auth="none",
                description="A refresh token works once; the old access token is revoked.",
                form=[("grant_type", "refresh_token"), ("refresh_token", "{{refreshToken}}")],
                tests=SAVE_TOKEN),
        request("Wrong client secret (401)", "POST", "{{finsightBaseUrl}}/oauth2/token", auth="none",
                form=[("grant_type", "client_credentials"), ("client_id", "{{clientId}}"),
                      ("client_secret", "wrong")],
                tests=expect(401)),
    ])

    finsight = folder("4. FinSight API (DST-001, port 8002)", "Bearer token from folder 3. The example body "
                      "is for tenant TNT-MER-MC01-SBX; the body tenant must match the path (cross-tenant "
                      "guard), so keep `tenantId` = TNT-MER-MC01-SBX when posting.", [
        request("Post journal entries batch", "POST", post_batch_url, headers=batch_headers,
                description="Max 1,000 records. The pre-request script makes a new Idempotency-Key and new "
                            "record keys each time. Lines of a document must sum to 0.",
                body=batch_body(templated_keys=True), prerequest=FRESH_IDEMPOTENCY, tests=BATCH_ACCEPTED),
        request("Post same batch again (idempotent replay)", "POST", post_batch_url,
                headers={**batch_headers, "Idempotency-Key": "{{replayKey}}", "X-Batch-ID": "{{replayBatchId}}"},
                description="Fixed Idempotency-Key and fixed body. Send twice: the second answer is the "
                            "stored one with header `Idempotent-Replayed: true`. Change the body and send "
                            "again to get 409 DUPLICATE_ENTRY.",
                body=batch_body(templated_keys=False), prerequest=REPLAY_SETUP, tests=REPLAY_TESTS),
        request("Batch status", "GET", FS_API + "/batches/{{batchId}}", tests=expect(200)),
        request("Batch records", "GET", FS_API + "/batches/{{batchId}}/records",
                query=[("limit", "100", True), ("outcome", "ACCEPTED", False)], tests=expect(200)),
        request("List batches", "GET", FS_API + "/batches",
                query=[("limit", "20", True), ("status", "COMPLETED", False)], tests=expect(200)),
        request("List journal entries", "GET", FS_API + "/journal-entries",
                query=[("limit", "50", True), ("documentId", "MC01-2026-900000001", False),
                       ("postingDate", "2026-12-22", False)],
                tests=expect(200)),
        request("No token (401)", "GET", FS_API + "/batches", auth="none", tests=expect(401)),
    ])

    fs_admin = folder("5. Mock FinSight admin (simulation controls)", "Not part of the FinSight API.", [
        request("Inject fault", "POST", "{{finsightBaseUrl}}/admin/faults", auth="none",
                description="mode: 429 | 500 | 503 | 504 | 504-after-commit | 409. `tenant` limits it to "
                            "one tenant; leave null for all.",
                body={"mode": "500", "count": 3, "tenant": "{{tenantId}}", "retry_after": 1}, tests=expect(200)),
        request("Clear faults", "DELETE", "{{finsightBaseUrl}}/admin/faults", auth="none", tests=expect(200)),
        request("Lock tenant", "POST", "{{finsightBaseUrl}}/admin/tenants/{{tenantId}}/lock", auth="none",
                tests=expect(200)),
        request("Unlock tenant", "POST", "{{finsightBaseUrl}}/admin/tenants/{{tenantId}}/unlock", auth="none",
                tests=expect(200)),
        request("Expire all tokens", "POST", "{{finsightBaseUrl}}/admin/tokens/expire", auth="none",
                tests=expect(200)),
        request("Revoke all tokens", "POST", "{{finsightBaseUrl}}/admin/tokens/revoke", auth="none",
                tests=expect(200)),
        request("Change settings (token TTL, rate limit)", "POST", "{{finsightBaseUrl}}/admin/settings",
                auth="none", body={"token_ttl_seconds": 3600, "rate_limit_per_minute": 600}, tests=expect(200)),
        request("Control totals for documents", "POST", "{{finsightBaseUrl}}/admin/control-totals",
                auth="none", body={"tenantId": "{{tenantId}}", "documentIds": ["MC01-2026-900000001"]},
                tests=expect(200)),
        request("Tamper amount (+1.50, recon break)", "POST", "{{finsightBaseUrl}}/admin/tamper", auth="none",
                description="Changes a stored amount without SAP knowing (TST-REC-001).",
                body={"tenantId": "{{tenantId}}", "lineItemId": "MC01-2026-900000001-001", "deltaAmount": "1.50"},
                tests=expect(200)),
        request("Delete document (missing-record break)", "POST", "{{finsightBaseUrl}}/admin/delete-document",
                auth="none", body={"tenantId": "{{tenantId}}", "documentId": "MC01-2026-900000001"},
                tests=expect(200)),
        request("Stats", "GET", "{{finsightBaseUrl}}/admin/stats", auth="none", tests=expect(200)),
    ])

    retry_dlq = folder("6. Scenario: 500 errors, retries and DLQ", "Shows what the loader sees when FinSight "
                       "fails. Run in order with the Collection Runner. The loader retries a 500 at most 3 "
                       "times and then parks the document in dlq.gl.v1; the DLQ itself is a pipeline queue "
                       "(no HTTP), so check it with `python -m sim.cli dlq list` and replay with "
                       "`python -m sim.cli dlq replay`.", [
        request("Step 1 - get token", "POST", "{{finsightBaseUrl}}/oauth2/token", auth="none",
                form=[("grant_type", "client_credentials"), ("client_id", "{{clientId}}"),
                      ("client_secret", "{{clientSecret}}"), ("scope", "finsight.gl.write finsight.batches.read")],
                tests=SAVE_TOKEN),
        request("Step 2 - inject 3 x 500 for the tenant", "POST", "{{finsightBaseUrl}}/admin/faults",
                auth="none", body={"mode": "500", "count": 3, "tenant": "{{tenantId}}", "retry_after": 1},
                tests=expect(200)),
        *[request(f"Step {n} - attempt {n - 2} fails (500 INTERNAL_ERROR)", "POST", post_batch_url,
                  headers=batch_headers, body=batch_body(templated_keys=True), prerequest=FRESH_IDEMPOTENCY,
                  tests=expect(500)) for n in (3, 4, 5)],
        request("Step 6 - after the fault, the call works (202)", "POST", post_batch_url,
                headers=batch_headers, body=batch_body(templated_keys=True), prerequest=FRESH_IDEMPOTENCY,
                description="In the pipeline, this is what `dlq replay` does: it sends the parked documents "
                            "again with the same keys.",
                tests=BATCH_ACCEPTED),
    ])

    metrics = folder("7. Worker metrics (Prometheus)", "Each worker started by run_all.ps1 exposes /metrics.", [
        request(f"{name} metrics", "GET", f"http://localhost:{port}/metrics", auth="none", tests=expect(200))
        for name, port in (("Extractor", 9101), ("Transformer", 9102), ("Loader", 9103), ("Reconciler", 9104))
    ])

    resets = folder("8. Reset (deletes data)", "Truncates the mock databases. Not part of a normal run; "
                    "the pipeline's own tables in fde_integration are reset with `python -m sim.cli reset --yes`.", [
        request("Reset mock SAP", "POST", "{{sapBaseUrl}}/admin/reset", auth="none", tests=expect(200)),
        request("Reset mock FinSight", "POST", "{{finsightBaseUrl}}/admin/reset", auth="none", tests=expect(200)),
    ])

    collection = {        "info": {
            "_postman_id": _id("collection"),
            "name": "FDE-9B Local Simulation (mock SAP + mock FinSight)",
            "description": (
                "Requests for the runnable simulation in sim/. Start it with `.\\run_all.ps1` (or start "
                "only the two mocks with uvicorn), import the environment "
                "FDE-9B_LocalSim.postman_environment.json, then run folder 3 to get a token.\n\n"
                "Swagger UI of the mocks: http://localhost:8001/docs and http://localhost:8002/docs.\n\n"
                "For the production design (SRC-001..012, DST-001..012) use "
                "FDE-9B_Integration.postman_collection.json instead.\n\n"
                "Generated by tools/build_postman_local.py."),
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "item": [sap_admin, sap, sap_sources, oauth, finsight, domain_folder(batch_headers), fs_admin, retry_dlq,
                 metrics, resets],
    }

    def var(key: str, value: str, secret: bool = False) -> dict:
        return {"key": key, "value": value, "type": "secret" if secret else "default", "enabled": True}

    environment = {
        "id": _id("environment"),
        "name": "FDE-9B Local Simulation",
        "values": [
            var("sapBaseUrl", settings.sap_base_url.rstrip("/")),
            var("sapUser", settings.sap_user),
            var("sapPassword", settings.sap_password, secret=True),
            var("sapWrongPassword", "not-the-password"),
            var("finsightBaseUrl", settings.finsight_base_url.rstrip("/")),
            var("clientId", settings.finsight_client_id),
            var("clientSecret", settings.finsight_client_secret, secret=True),
            var("tenantId", "TNT-MER-MC01-SBX"),
            var("accessToken", "", secret=True),
            var("refreshToken", "", secret=True),
            var("deltaToken", ""),
            var("skipToken", ""),
            var("batchId", EXAMPLE_BATCH["batchId"]),
            *[var(f"{token}_{source.name}", "") for source in SOURCES.values()
              for token in ("deltaToken", "skipToken")],
        ],
        "_postman_variable_scope": "environment",
    }
    return collection, environment


def main() -> None:
    collection, environment = build()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    COLLECTION_FILE.write_text(json.dumps(collection, indent=2), encoding="utf-8")
    ENVIRONMENT_FILE.write_text(json.dumps(environment, indent=2), encoding="utf-8")
    def count_requests(items: list[dict]) -> int:
        return sum(count_requests(item["item"]) if "item" in item else 1 for item in items)

    count = count_requests(collection["item"])
    print(f"{COLLECTION_FILE.relative_to(ROOT)}: {count} requests in {len(collection['item'])} folders")
    print(f"{ENVIRONMENT_FILE.relative_to(ROOT)} (values from .env, git-ignored)")


if __name__ == "__main__":
    main()
