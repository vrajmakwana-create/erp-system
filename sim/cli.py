"""Operator CLI for the local simulation.  Run `python -m sim.cli --help`.

Examples:
  python -m sim.cli init-db                      create tables in sap_mock, finsight_mock, integration
  python -m sim.cli generate --docs 100 --bad-ratio 0.1
  python -m sim.cli run-once --ignore-interval   one full cycle in this process (no service windows needed)
  python -m sim.cli status
  python -m sim.cli fs-fault 429 --count 3       next 3 FinSight batch calls return 429
  python -m sim.cli dlq list / dlq replay
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

import httpx
from sqlalchemy import select, text, update

from sim.common import queue
from sim.common.config import get_settings
from sim.common.db import create_schema, make_engine, truncate_all
from sim.common.logs import JsonLogger
from sim.common.models import batch_runs, delta_tokens, metadata as integration_md
from sim.common.reference_data import PROVIDER_GL, TOPIC_BEQ, TOPIC_DLQ, TOPIC_RAW, TOPIC_READY
from sim.common.runtime import Runtime
from sim.mock_finsight.models import metadata as finsight_md
from sim.mock_sap.models import metadata as sap_md


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


async def cmd_init_db(a) -> None:
    s = get_settings()
    for name, url, md in (("sap_mock", s.sap_db_url, sap_md), ("finsight_mock", s.finsight_db_url, finsight_md),
                          ("integration", s.integration_db_url, integration_md)):
        await create_schema(url, md, reset=a.reset)
        print(f"{name}: {'re-created' if a.reset else 'ready'} ({', '.join(t.name for t in md.sorted_tables)})")


async def cmd_reset(a) -> None:
    if not a.yes:
        sys.exit("This deletes all simulation data in sap_mock, finsight_mock and integration. Re-run with --yes.")
    s = get_settings()
    for url, md in ((s.sap_db_url, sap_md), (s.finsight_db_url, finsight_md), (s.integration_db_url, integration_md)):
        eng = make_engine(url, 1)
        await truncate_all(eng, md)
        async with eng.begin() as conn:  # numbering starts again at 1 (change_seq, batch ID suffixes)
            for seq in md._sequences.values():
                await conn.exec_driver_sql(f'ALTER SEQUENCE "{seq.name}" RESTART WITH 1')
        await eng.dispose()
    print("all simulation tables truncated, sequences restarted")
    # Running mocks also keep state in memory (faults, locked tenants, rate-limit windows, token lifetime)
    for name, base in (("mock SAP", s.sap_base_url), ("mock FinSight", s.finsight_base_url)):
        try:
            async with httpx.AsyncClient(base_url=base, timeout=10) as c:
                (await c.post("/admin/reset")).raise_for_status()
            print(f"{name}: in-memory state reset")
        except httpx.HTTPError:
            print(f"{name}: not running (nothing in memory to reset)")


async def _admin(base: str, method: str, path: str, **kw):
    async with httpx.AsyncClient(base_url=base, timeout=120) as c:
        r = await c.request(method, path, **kw)
        r.raise_for_status()
        return r.json()


async def cmd_generate(a) -> None:
    body = {"count": a.docs, "bad_ratio": a.bad_ratio, "special_ratio": a.special_ratio,
            "reversal_ratio": a.reversal_ratio, "fx_ratio": a.fx_ratio, "seed": a.seed}
    if a.bad_count is not None:
        body["bad_count"] = a.bad_count
    if a.kinds:
        body["bad_kinds"] = a.kinds.split(",")
    if a.company_codes:
        body["company_codes"] = a.company_codes.split(",")
    res = await _admin(get_settings().sap_base_url, "POST", "/admin/generate", json=body)
    bad = [d for d in res["documents"] if d.get("badKind")]
    print(f"created {res['created']} documents in mock SAP ({len(bad)} with a deliberate defect)")
    for d in bad:
        print(f"  {d['documentKey']:<22} {d['badKind']:<20} expected rule {d['expectedRule']}")


async def cmd_run_once(a) -> None:
    from sim.extractor.worker import SapClient, run_once as extract
    from sim.loader.client import FinSightClient
    from sim.loader.worker import drain as load_drain
    from sim.reconciler.worker import make_clients, run_once as reconcile
    from sim.transformer.worker import drain as transform_drain

    s = get_settings()
    if a.ignore_interval:
        s = s.model_copy(update={"extract_interval_minutes": 0})
    rt = Runtime("sap-extraction-agent", settings=s)
    sap = SapClient(rt)
    fs = FinSightClient(rt)
    rsap, rfs = make_clients(rt)
    try:
        print("extract   ", await extract(rt, sap))
        rt.service, rt.log = "transformation-engine", JsonLogger("transformation-engine")
        print("transform ", await transform_drain(rt), "documents")
        rt.service, rt.log = "finsight-loader", JsonLogger("finsight-loader")
        print("load      ", await load_drain(rt, fs), "documents")
        rt.service, rt.log = "reconciliation-service", JsonLogger("reconciliation-service")
        print("reconcile ", await reconcile(rt, rsap, rfs), "batch(es)")
    finally:
        await sap.close()
        await fs.close()
        await rsap.aclose()
        await rfs.aclose()
        await rt.close()


async def cmd_extract(a) -> None:
    """Run only the SAP Extraction Agent once (needs mock SAP, not FinSight)."""
    from sim.extractor.worker import SapClient, run_once as extract

    s = get_settings()
    if a.ignore_interval:
        s = s.model_copy(update={"extract_interval_minutes": 0})
    rt = Runtime("sap-extraction-agent", settings=s)
    sap = SapClient(rt)
    try:
        _print(await extract(rt, sap))
    finally:
        await sap.close()
        await rt.close()


async def cmd_transform(a) -> None:
    """Run only the Transformation Engine until sap.raw.gl.v1 is empty (needs only the database)."""
    from sim.transformer.worker import drain as transform_drain

    rt = Runtime("transformation-engine")
    try:
        n = await transform_drain(rt)
        async with rt.engine.connect() as conn:
            d = await queue.depth(conn)
        print(json.dumps({"processed": n, "queue": {f"{t} {s}": c for (t, s), c in sorted(d.items())}}, indent=2))
    finally:
        await rt.close()


async def cmd_load(a) -> None:
    """Run only the FinSight Loader until finsight.ready.gl.v1 is empty (needs mock FinSight)."""
    from sim.loader.client import FinSightClient
    from sim.loader.worker import drain as load_drain

    rt = Runtime("finsight-loader")
    fs = FinSightClient(rt)
    try:
        n = await load_drain(rt, fs)
        async with rt.engine.connect() as conn:
            d = await queue.depth(conn)
            calls = (await conn.execute(text(
                "SELECT outcome, count(*) AS n, sum(record_count) AS records FROM load_calls GROUP BY 1"))).all()
        print(json.dumps({
            "documentsFinished": n,
            "queue": {f"{t} {s}": c for (t, s), c in sorted(d.items())},
            "loadCallsSoFar": {r.outcome: {"calls": r.n, "records": int(r.records)} for r in calls},
        }, indent=2))
        waiting = d.get((TOPIC_READY, "NEW"), 0)
        if waiting:
            print(f"{waiting} message(s) still NEW: FinSight paused them (circuit open, tenant locked or "
                  f"maintenance). Run `load` again later.")
    finally:
        await fs.close()
        await rt.close()


async def cmd_reconcile(a) -> None:
    """Run only the Reconciliation Service once (needs mock SAP and mock FinSight)."""
    from sim.reconciler.worker import make_clients, run_once as reconcile

    rt = Runtime("reconciliation-service")
    sap, fs = make_clients(rt)
    try:
        n = await reconcile(rt, sap, fs)
        async with rt.engine.connect() as conn:
            rows = (await conn.execute(select(batch_runs.c.batch_id, batch_runs.c.status)
                                       .order_by(batch_runs.c.extract_started_at.desc()).limit(5))).all()
            tok = (await conn.execute(select(delta_tokens.c.committed_token, delta_tokens.c.pending_batch_id))).first()
        print(json.dumps({"batchesReconciled": n,
                          "latestBatches": {r.batch_id: r.status for r in rows},
                          "committedToken": tok.committed_token if tok else None,
                          "pendingBatch": tok.pending_batch_id if tok else None}, indent=2))
        if n == 0 and tok and tok.pending_batch_id:
            print("Nothing reconciled: the pending batch still has messages waiting in sap.raw.gl.v1 or "
                  "finsight.ready.gl.v1. Run `transform` and `load` first.")
    finally:
        await sap.aclose()
        await fs.aclose()
        await rt.close()


async def cmd_status(a) -> None:
    s = get_settings()
    eng = make_engine(s.integration_db_url, 1)
    async with eng.connect() as conn:
        tok = (await conn.execute(select(delta_tokens).where(delta_tokens.c.provider == PROVIDER_GL))).mappings().first()
        depth = await queue.depth(conn)
        runs = (await conn.execute(select(batch_runs.c.batch_id, batch_runs.c.status, batch_runs.c.docs_extracted,
                                          batch_runs.c.lines_extracted, batch_runs.c.from_token, batch_runs.c.to_token)
                                   .order_by(batch_runs.c.extract_started_at.desc()).limit(a.limit))).mappings().all()
    await eng.dispose()
    print("Delta token:", dict(tok) if tok else "(no run yet)")
    print("\nQueue (topic / status / messages):")
    for (topic, status), n in sorted(depth.items()):
        print(f"  {topic:<22} {status:<11} {n}")
    print("\nLatest batches:")
    for r in runs:
        print(f"  {r['batch_id']}  {r['status']:<27} docs={r['docs_extracted']:<5} lines={r['lines_extracted']:<6}"
              f" {r['from_token'] or 'initial'} -> {r['to_token']}")
    for name, base in (("mock SAP", s.sap_base_url), ("mock FinSight", s.finsight_base_url)):
        try:
            print(f"\n{name}:", json.dumps(await _admin(base, "GET", "/admin/stats")))
        except httpx.HTTPError as exc:
            print(f"\n{name}: not reachable ({type(exc).__name__})")


async def cmd_sap_fault(a) -> None:
    base = get_settings().sap_base_url
    if a.mode == "clear":
        _print(await _admin(base, "DELETE", "/admin/faults"))
    else:
        _print(await _admin(base, "POST", "/admin/faults",
                            json={"mode": a.mode, "count": a.count, "skip": a.skip, "delay": a.delay}))


async def cmd_fs_fault(a) -> None:
    base = get_settings().finsight_base_url
    if a.mode == "clear":
        _print(await _admin(base, "DELETE", "/admin/faults"))
    else:
        _print(await _admin(base, "POST", "/admin/faults",
                            json={"mode": a.mode, "count": a.count, "tenant": a.tenant, "retry_after": a.retry_after}))


async def cmd_tenant(a) -> None:
    _print(await _admin(get_settings().finsight_base_url, "POST", f"/admin/tenants/{a.tenant}/{a.action}"))


async def cmd_tokens(a) -> None:
    _print(await _admin(get_settings().finsight_base_url, "POST", f"/admin/tokens/{a.action}"))


async def cmd_tamper(a) -> None:
    _print(await _admin(get_settings().finsight_base_url, "POST", "/admin/tamper",
                        json={"tenantId": a.tenant, "lineItemId": a.line, "deltaAmount": a.delta}))


async def cmd_delete_doc(a) -> None:
    _print(await _admin(get_settings().finsight_base_url, "POST", "/admin/delete-document",
                        json={"tenantId": a.tenant, "documentId": a.doc}))


async def list_parked(engine, topic: str, batch: str | None = None) -> list[dict]:
    q = "SELECT id, batch_id, msg_key, error_code, error_detail, created_at FROM message_queue " \
        "WHERE topic = :t AND status = 'PARKED'" + (" AND batch_id = :b" if batch else "") + " ORDER BY id"
    async with engine.connect() as conn:
        return [dict(r) for r in (await conn.execute(text(q), {"t": topic, "b": batch})).mappings()]


async def replay_dlq(engine, batch: str | None = None, error_code: str | None = None) -> int:
    """TST-FUN-012: move parked DLQ messages back to the stage that failed them.
    Load-stage entries go to finsight.ready.gl.v1, transform-stage entries to sap.raw.gl.v1.
    The batch is set to REPLAYING so the Reconciliation Service checks it again."""
    n = 0
    async with engine.begin() as conn:
        q = "SELECT * FROM message_queue WHERE topic = :t AND status = 'PARKED'"
        params = {"t": TOPIC_DLQ}
        if batch:
            q += " AND batch_id = :b"
            params["b"] = batch
        if error_code:
            q += " AND error_code = :c"
            params["c"] = error_code
        rows = (await conn.execute(text(q + " ORDER BY id FOR UPDATE"), params)).mappings().all()
        batches = set()
        for r in rows:
            p = r["payload"]
            if p.get("stage") == "load":
                await queue.publish(conn, TOPIC_READY, r["msg_key"], p["ready"], r["batch_id"], r["correlation_id"])
            else:
                await queue.publish(conn, TOPIC_RAW, r["msg_key"], p["document"], r["batch_id"], r["correlation_id"])
            await queue.ack(conn, [r["id"]], {"replayed": True}, status="REPLAYED")
            batches.add(r["batch_id"])
            n += 1
        if batches:
            await conn.execute(update(batch_runs).where(batch_runs.c.batch_id.in_(batches)).values(status="REPLAYING"))
    return n


async def cmd_parked(a, topic: str) -> None:
    eng = make_engine(get_settings().integration_db_url, 1)
    try:
        if a.action == "list":
            for r in await list_parked(eng, topic, a.batch):
                detail = r["error_detail"]
                first = detail[0] if isinstance(detail, list) and detail else detail
                print(f"{r['id']:>6} {r['batch_id']} {r['msg_key']:<28} {r['error_code']}  {json.dumps(first, default=str)[:160]}")
        elif topic == TOPIC_DLQ:
            print(f"replayed {await replay_dlq(eng, a.batch, a.code)} DLQ message(s)")
        else:
            sys.exit("BEQ records are fixed in SAP; the correction arrives as a new delta. Only `list` is supported.")
    finally:
        await eng.dispose()


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="python -m sim.cli", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    x = sub.add_parser("init-db", help="create tables in the three databases")
    x.add_argument("--reset", action="store_true", help="drop and re-create (deletes data)")
    x = sub.add_parser("reset", help="truncate all simulation tables")
    x.add_argument("--yes", action="store_true")

    x = sub.add_parser("generate", help="post documents in mock SAP")
    x.add_argument("--docs", type=int, default=50)
    x.add_argument("--bad-ratio", type=float, default=0.0)
    x.add_argument("--bad-count", type=int)
    x.add_argument("--kinds", help="comma list: future_date,invalid_date,missing_cost_centre,unknown_cost_centre,"
                                   "unbalanced,bad_currency,gst_mix,unknown_account")
    x.add_argument("--special-ratio", type=float, default=0.05)
    x.add_argument("--reversal-ratio", type=float, default=0.0)
    x.add_argument("--fx-ratio", type=float, default=0.1)
    x.add_argument("--company-codes")
    x.add_argument("--seed", type=int)

    x = sub.add_parser("run-once", help="extract, transform, load and reconcile once, in this process")
    x.add_argument("--ignore-interval", action="store_true", help="skip the 30-minute ODP interval check (demo)")

    x = sub.add_parser("extract", help="run only the extractor once (mock SAP -> sap.raw.gl.v1)")
    x.add_argument("--ignore-interval", action="store_true", help="skip the ODP interval check")

    sub.add_parser("transform", help="run only the transformer once (sap.raw.gl.v1 -> finsight.ready.gl.v1 / beq / dlq)")
    sub.add_parser("load", help="run only the loader once (finsight.ready.gl.v1 -> FinSight)")
    sub.add_parser("reconcile", help="run only the reconciler once (compare SAP and FinSight, commit token)")

    x = sub.add_parser("status", help="delta token, queue depth, batches, mock stats")
    x.add_argument("--limit", type=int, default=10)

    x = sub.add_parser("sap-fault", help="inject a mock SAP fault")
    x.add_argument("mode", choices=["timeout", "503", "500", "401", "drop", "clear"])
    x.add_argument("--count", type=int, default=1)
    x.add_argument("--skip", type=int, default=0, help="successful requests before the fault starts")
    x.add_argument("--delay", type=float, default=65.0)

    x = sub.add_parser("fs-fault", help="inject a mock FinSight fault")
    x.add_argument("mode", choices=["429", "500", "503", "504", "504-after-commit", "409", "clear"])
    x.add_argument("--count", type=int, default=1)
    x.add_argument("--tenant")
    x.add_argument("--retry-after", type=int, default=1)

    x = sub.add_parser("tenant", help="lock or unlock a FinSight tenant")
    x.add_argument("action", choices=["lock", "unlock"])
    x.add_argument("tenant")

    x = sub.add_parser("tokens", help="expire or revoke all FinSight access tokens")
    x.add_argument("action", choices=["expire", "revoke"])

    x = sub.add_parser("tamper", help="change an amount in FinSight (reconciliation break test)")
    x.add_argument("--tenant", required=True)
    x.add_argument("--line", required=True, help="lineItemId, e.g. MC01-2025-100000001-001")
    x.add_argument("--delta", default="1.50")

    x = sub.add_parser("delete-doc", help="delete a document in FinSight (missing-record break test)")
    x.add_argument("--tenant", required=True)
    x.add_argument("--doc", required=True)

    for name in ("dlq", "beq"):
        x = sub.add_parser(name, help=f"inspect{' or replay' if name == 'dlq' else ''} the {name.upper()}")
        x.add_argument("action", choices=["list", "replay"] if name == "dlq" else ["list"])
        x.add_argument("--batch")
        x.add_argument("--code", help="replay only this error code")

    a = p.parse_args(argv)
    handlers = {
        "init-db": cmd_init_db, "reset": cmd_reset, "generate": cmd_generate, "run-once": cmd_run_once, "extract": cmd_extract, "transform": cmd_transform, "load": cmd_load, "reconcile": cmd_reconcile,
        "status": cmd_status, "sap-fault": cmd_sap_fault, "fs-fault": cmd_fs_fault, "tenant": cmd_tenant,
        "tokens": cmd_tokens, "tamper": cmd_tamper, "delete-doc": cmd_delete_doc,
        "dlq": lambda a: cmd_parked(a, TOPIC_DLQ), "beq": lambda a: cmd_parked(a, TOPIC_BEQ),
    }
    try:
        asyncio.run(handlers[a.cmd](a))
    except httpx.ConnectError as exc:
        sys.exit(f"Cannot reach a mock service ({exc}). Start them with .\\run_all.ps1 first.")


if __name__ == "__main__":
    main()
