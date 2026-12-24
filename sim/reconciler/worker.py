"""Reconciliation Service (D5): per-batch completeness and accuracy check, then delta-token commit.

A batch is reconciled once none of its messages are waiting in sap.raw.gl.v1 or finsight.ready.gl.v1.
Source  = SAP control totals for the batch's delta range (ZFI_GL_RECON_SRV, per document).
Target  = FinSight control totals for the same documents (per tenant).
Expected in target = source documents minus documents parked in the business exception queue (beq)
or the DLQ; those are explained exceptions listed in the report.
Status: RECONCILED, RECONCILED_WITH_EXCEPTIONS (explained exceptions only) or BREAK.
The pending delta token is committed only when the status is not BREAK; after a BREAK the next run
re-reads the same delta, and FinSight idempotency turns already-loaded lines into UNCHANGED.
"""
from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import httpx
from sqlalchemy import select, text, update

from sim.common import metrics, queue
from sim.common.guardrails import to_ist, utcnow
from sim.common.models import batch_runs, delta_tokens
from sim.common.reference_data import (
    DOMAIN, PROVIDER_GL, TOPIC_BEQ, TOPIC_DLQ, TOPIC_RAW, TOPIC_READY, tenant_for,
)
from sim.common.runtime import Runtime
from sim.extractor.worker import RECON_PATH

SERVICE = "reconciliation-service"
ZERO = Decimal("0.00")
TOLERANCE = Decimal("0.00")  # D5: zero tolerance on INR checksums per batch


def _inr(x: Decimal) -> str:
    """Indian digit grouping, e.g. 24,17,89,342.30."""
    sign = "-" if x < 0 else ""
    whole, frac = f"{abs(x):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return f"INR {sign}{whole}.{frac}"


def _secs(a: datetime | None, b: datetime | None) -> float | None:
    return round((b - a).total_seconds(), 3) if a and b else None


async def update_gauges(rt: Runtime) -> dict:
    async with rt.engine.connect() as conn:
        d = await queue.depth(conn)
    for topic, group in ((TOPIC_RAW, "cg-transformation-gl"), (TOPIC_READY, "cg-loader-gl")):
        metrics.queue_lag.labels(topic, "0", group).set(d.get((topic, "NEW"), 0) + d.get((topic, "PROCESSING"), 0))
    metrics.dlq_depth.labels(DOMAIN).set(d.get((TOPIC_DLQ, "PARKED"), 0))
    metrics.beq_depth.labels(DOMAIN).set(d.get((TOPIC_BEQ, "PARKED"), 0))
    return d


async def reconcile_batch(rt: Runtime, sap: httpx.AsyncClient, fs: httpx.AsyncClient, b: dict) -> dict:
    t0 = time.perf_counter()
    params = {"toToken": b["to_token"], **({"fromToken": b["from_token"]} if b["from_token"] else {})}
    resp = await sap.get(RECON_PATH, params=params)
    resp.raise_for_status()
    source = {}
    for r in resp.json()["d"]["results"]:
        key = f"{r['RBUKRS']}-{r['GJAHR']}-{r['BELNR'].lstrip('0') or '0'}"
        source[key] = {"cc": r["RBUKRS"], "lines": int(r["LineCount"]), "debit": Decimal(r["DebitHSL"]),
                       "credit": Decimal(r["CreditHSL"])}

    async with rt.engine.connect() as conn:
        rows = (await conn.execute(text(
            """
            SELECT id, topic, status, error_code, result, created_at, done_at,
                   coalesce(payload->>'documentId', payload->>'documentKey') AS doc
              FROM message_queue WHERE batch_id = :b
            """), {"b": b["batch_id"]})).mappings().all()
    raw = [r for r in rows if r["topic"] == TOPIC_RAW]
    beq = {r["doc"]: r["error_code"] for r in rows if r["topic"] == TOPIC_BEQ and r["status"] == "PARKED"}
    dlq = {r["doc"]: r["error_code"] for r in rows if r["topic"] == TOPIC_DLQ and r["status"] == "PARKED"}
    loaded = [r for r in rows if r["topic"] == TOPIC_READY and r["status"] == "DONE"
              and (r["result"] or {}).get("route") == "LOADED"]
    tally = Counter()
    for r in loaded:
        for k in ("created", "updated", "unchanged"):
            tally[k] += int((r["result"] or {}).get(k, 0))

    expected = {k: v for k, v in source.items() if k not in beq and k not in dlq}
    by_tenant: dict[str, list[str]] = defaultdict(list)
    for k, v in expected.items():
        by_tenant[tenant_for(v["cc"], rt.settings.environment)].append(k)
    target: dict[str, dict] = {}
    for tenant, ids in by_tenant.items():
        r = await fs.post("/admin/control-totals", json={"tenantId": tenant, "documentIds": ids})
        r.raise_for_status()
        for doc_id, t in r.json()["documents"].items():
            target[doc_id] = {"lines": t["lineCount"], "debit": Decimal(t["debitLC"]), "credit": Decimal(t["creditLC"])}

    breaks = []
    per_cc_var: dict[str, Decimal] = defaultdict(lambda: ZERO)
    per_cc_breaks: Counter = Counter()
    for k, s in expected.items():
        t = target.get(k)
        if t is None:
            breaks.append({"documentId": k, "errorCode": "ERR-RECON-001", "issue": "missing in FinSight",
                           "sourceLines": s["lines"], "targetLines": 0})
            per_cc_var[s["cc"]] += s["debit"] + s["credit"]
        elif t["lines"] != s["lines"]:
            breaks.append({"documentId": k, "errorCode": "ERR-RECON-001", "issue": "line count differs",
                           "sourceLines": s["lines"], "targetLines": t["lines"]})
        elif abs(t["debit"] - s["debit"]) > TOLERANCE or abs(t["credit"] - s["credit"]) > TOLERANCE:
            var = abs(t["debit"] - s["debit"]) + abs(t["credit"] - s["credit"])
            breaks.append({"documentId": k, "errorCode": "ERR-RECON-002", "issue": "checksum variance",
                           "sourceDebit": f"{s['debit']:.2f}", "targetDebit": f"{t['debit']:.2f}",
                           "sourceCredit": f"{s['credit']:.2f}", "targetCredit": f"{t['credit']:.2f}",
                           "variance": f"{var:.2f}"})
            per_cc_var[s["cc"]] += var
        else:
            continue
        per_cc_breaks[s["cc"]] += 1

    src_debit = sum((v["debit"] for v in source.values()), ZERO)
    src_credit = sum((v["credit"] for v in source.values()), ZERO)
    tgt_debit = sum((v["debit"] for v in target.values()), ZERO)
    tgt_credit = sum((v["credit"] for v in target.values()), ZERO)
    status = "BREAK" if breaks else ("RECONCILED_WITH_EXCEPTIONS" if beq or dlq else "RECONCILED")
    errors = Counter(list(beq.values()) + list(dlq.values()))
    async with rt.engine.connect() as conn:
        dlq_total = int((await conn.execute(text(
            "SELECT count(*) FROM message_queue WHERE topic = :t AND status = 'PARKED'"), {"t": TOPIC_DLQ})).scalar_one())


    raw_done = [r["done_at"] for r in raw if r["done_at"]]
    ready_done = [r["done_at"] for r in rows if r["topic"] in (TOPIC_READY, TOPIC_DLQ) and r["done_at"]] + \
                 [r["created_at"] for r in rows if r["topic"] == TOPIC_DLQ]
    load_done = max(ready_done) if ready_done else (max(raw_done) if raw_done else b["extract_finished_at"])
    total_secs = _secs(b["extract_started_at"], load_done)
    src_lines = sum(v["lines"] for v in source.values())
    report = {
        "batchId": b["batch_id"],
        "extractionTimestamp": to_ist(b["extract_started_at"]).isoformat(),
        "loadCompletionTimestamp": to_ist(load_done).isoformat() if load_done else None,
        "dataDomain": "General Ledger Journal Entries",
        "sourceSystem": f"SAP S/4HANA ({rt.settings.environment}, Client {rt.settings.sap_client}, "
                        f"Company Codes {', '.join(sorted({v['cc'] for v in source.values()}))})",
        "targetSystem": f"Zetheta FinSight (Tenants: {', '.join(sorted(by_tenant)) or '-'})",
        "extractionMethod": f"ODP Delta via CDS View {PROVIDER_GL} (SRC-001)",
        "deltaTokenPrevious": b["from_token"] or "(initial load)",
        "deltaTokenCurrent": b["to_token"],
        "documentsExtracted": len(source),
        "recordsExtractedFromSource": src_lines,
        "recordsFailedValidation": sum(source[k]["lines"] for k in beq if k in source),
        "recordsPassedValidation": src_lines - sum(source[k]["lines"] for k in beq if k in source),
        "recordsRoutedToDlq": sum(source[k]["lines"] for k in dlq if k in source),
        "recordsLoadedToTarget": tally["created"] + tally["updated"],
        "recordsSkippedIdempotentDuplicates": tally["unchanged"],
        "sourceChecksumDebit": _inr(src_debit),
        "sourceChecksumCredit": _inr(src_credit),
        "expectedTargetChecksumDebit": _inr(sum((v["debit"] for v in expected.values()), ZERO)),
        "expectedTargetChecksumCredit": _inr(sum((v["credit"] for v in expected.values()), ZERO)),
        "targetChecksumDebit": _inr(tgt_debit),
        "targetChecksumCredit": _inr(tgt_credit),
        "debitCreditBalanceVariance": _inr(abs(tgt_debit - tgt_credit)),
        "sourceTargetRecordCountVariance": src_lines - sum(v["lines"] for v in target.values()),
        "reconciliationStatus": status,
        "breaks": breaks,
        "exceptions": [{"documentId": k, "queue": "beq.gl.v1", "errorCode": c} for k, c in beq.items()]
                      + [{"documentId": k, "queue": "dlq.gl.v1", "errorCode": c} for k, c in dlq.items()],
        "topErrors": [{"errorCode": c, "documents": n} for c, n in errors.most_common(3)],
        "dlqRecordsRoutedThisBatch": len(dlq),
        "cumulativeDlqDepth": dlq_total,
        "totalProcessingSeconds": total_secs,
        "extractionSeconds": _secs(b["extract_started_at"], b["extract_finished_at"]),
        "transformationSeconds": _secs(b["extract_finished_at"], max(raw_done)) if raw_done else None,
        "loadingSeconds": _secs(max(raw_done), load_done) if raw_done and load_done else None,
        "throughputRecordsPerSecond": round(src_lines / total_secs, 1) if total_secs else None,
        "reconciledAt": to_ist(utcnow()).isoformat(),
    }

    async with rt.engine.begin() as conn:
        await conn.execute(update(batch_runs).where(batch_runs.c.batch_id == b["batch_id"])
                           .values(status=status, report=json.loads(json.dumps(report, default=str)),
                                   reconciled_at=utcnow()))
        if status != "BREAK":
            await conn.execute(update(delta_tokens).where(
                (delta_tokens.c.provider == PROVIDER_GL) & (delta_tokens.c.pending_batch_id == b["batch_id"]))
                .values(committed_token=b["to_token"], pending_token=None, pending_batch_id=None,
                        last_success_at=utcnow()))
        else:
            await conn.execute(update(delta_tokens).where(
                (delta_tokens.c.provider == PROVIDER_GL) & (delta_tokens.c.pending_batch_id == b["batch_id"]))
                .values(pending_token=None, pending_batch_id=None))

    for cc in {v["cc"] for v in source.values()}:
        metrics.recon_status.labels(DOMAIN, cc).set(2 if per_cc_breaks[cc] else 0)
        metrics.recon_variance.labels(DOMAIN, cc).set(float(per_cc_var[cc]))
        metrics.recon_breaks.labels(DOMAIN, cc).set(per_cc_breaks[cc])
    _write_report(rt, report)
    log = rt.log.error if status == "BREAK" else rt.log.info
    log("recon.batch.completed",
        f"{status}: {len(source)} documents, {len(beq)} quarantined, {len(dlq)} in DLQ, {len(breaks)} breaks"
        + ("; delta token kept, next run repeats the delta" if status == "BREAK" else "; delta token committed"),
        correlation_id=b["correlation_id"], batch_id=b["batch_id"], record_count=src_lines,
        duration_ms=int((time.perf_counter() - t0) * 1000),
        error_code=breaks[0]["errorCode"] if breaks else None)
    return report


def _write_report(rt: Runtime, report: dict) -> None:
    folder = Path(rt.settings.reports_dir)
    folder.mkdir(parents=True, exist_ok=True)
    labels = [
        ("Batch ID", "batchId"), ("Extraction Timestamp", "extractionTimestamp"),
        ("Load Completion Timestamp", "loadCompletionTimestamp"), ("Data Domain", "dataDomain"),
        ("Source System", "sourceSystem"), ("Target System", "targetSystem"),
        ("Extraction Method", "extractionMethod"), ("Delta Token (Previous)", "deltaTokenPrevious"),
        ("Delta Token (Current)", "deltaTokenCurrent"), ("Records Extracted from Source", "recordsExtractedFromSource"),
        ("Records Passed Validation", "recordsPassedValidation"), ("Records Failed Validation", "recordsFailedValidation"),
        ("Records Routed to DLQ", "recordsRoutedToDlq"), ("Records Loaded to Target", "recordsLoadedToTarget"),
        ("Records Skipped (Idempotent Duplicates)", "recordsSkippedIdempotentDuplicates"),
        ("Source Checksum (SUM of HSL where DRCRK=S)", "sourceChecksumDebit"),
        ("Source Checksum (SUM of HSL where DRCRK=H)", "sourceChecksumCredit"),
        ("Expected in Target, Debit (source minus explained exceptions)", "expectedTargetChecksumDebit"),
        ("Expected in Target, Credit (source minus explained exceptions)", "expectedTargetChecksumCredit"),
        ("Target Checksum (SUM of amountLC where type=DEBIT)", "targetChecksumDebit"),
        ("Target Checksum (SUM of amountLC where type=CREDIT)", "targetChecksumCredit"),
        ("Debit-Credit Balance Variance", "debitCreditBalanceVariance"),
        ("Source-Target Record Count Variance", "sourceTargetRecordCountVariance"),
        ("Reconciliation Status", "reconciliationStatus"),
        ("DLQ Records Routed This Batch", "dlqRecordsRoutedThisBatch"), ("Cumulative DLQ Depth", "cumulativeDlqDepth"),
        ("Total Processing Duration (s)", "totalProcessingSeconds"), ("Extraction Duration (s)", "extractionSeconds"),
        ("Transformation Duration (s)", "transformationSeconds"), ("Loading Duration (s)", "loadingSeconds"),
        ("Throughput (records/s)", "throughputRecordsPerSecond"),
    ]
    md = [f"# Reconciliation report {report['batchId']}", "", "| Field | Value |", "|---|---|"]
    md += [f"| {label} | {report.get(key)} |" for label, key in labels]
    for e in report["topErrors"]:
        md.append(f"| Top Error: {e['errorCode']} | {e['documents']} document(s) |")
    if report["breaks"]:
        md += ["", "## Breaks", "", "| Document | Error | Issue | Detail |", "|---|---|---|---|"]
        md += [f"| {b['documentId']} | {b['errorCode']} | {b['issue']} | "
               f"{ {k: v for k, v in b.items() if k not in ('documentId', 'errorCode', 'issue')} } |"
               for b in report["breaks"]]
    if report["exceptions"]:
        md += ["", "## Explained exceptions", "", "| Document | Queue | Error |", "|---|---|---|"]
        md += [f"| {e['documentId']} | {e['queue']} | {e['errorCode']} |" for e in report["exceptions"]]
    (folder / f"{report['batchId']}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (folder / f"{report['batchId']}.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")


async def run_once(rt: Runtime, sap: httpx.AsyncClient, fs: httpx.AsyncClient) -> int:
    async with rt.engine.begin() as conn:
        swept = await queue.sweep_stuck(conn, rt.settings.stuck_message_seconds)
    if swept:
        rt.log.warn("recon.queue.swept", f"{swept} messages stuck in PROCESSING returned to NEW")
    await update_gauges(rt)
    async with rt.engine.connect() as conn:
        batches = (await conn.execute(select(batch_runs).where(batch_runs.c.status.in_(["EXTRACTED", "REPLAYING"]))
                                      .order_by(batch_runs.c.extract_started_at))).mappings().all()
    done = 0
    for b in batches:
        async with rt.engine.connect() as conn:
            if await queue.pending_for_batch(conn, b["batch_id"], [TOPIC_RAW, TOPIC_READY]):
                continue
        await reconcile_batch(rt, sap, fs, dict(b))
        done += 1
    if done:
        await update_gauges(rt)
    return done


def make_clients(rt: Runtime) -> tuple[httpx.AsyncClient, httpx.AsyncClient]:
    s = rt.settings
    sap = httpx.AsyncClient(base_url=s.sap_base_url, auth=(s.sap_user, s.sap_password),
                            headers={"sap-client": s.sap_client}, timeout=60)
    fs = httpx.AsyncClient(base_url=s.finsight_base_url, timeout=30)
    return sap, fs


