"""Operator CLI for the local simulation.  Run `python -m sim.cli --help`.

Examples:
  python -m sim.cli init-db                      create tables in fde_sap, fde_finsight, fde_integration
  python -m sim.cli generate --docs 100 --bad-ratio 0.1     data for all 12 SAP sources (--sources gl,ap to pick)
  python -m sim.cli run-once --ignore-interval   one full cycle for all 12 sources, in this process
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
from sqlalchemy import func, select, text, update

from sim.common import queue
from sim.common.config import get_settings
from sim.common.db import create_schema, make_engine, truncate_all
from sim.common.logs import JsonLogger
from sim.common.models import batch_runs, delta_tokens, metadata as integration_md
from sim.common.metrics import domain_tiers as metrics_domain_tiers
from sim.common.reference_data import FRESHNESS_SLA_SECONDS, TOPIC_BEQ, TOPIC_DLQ, TOPIC_RAW, TOPIC_READY
from sim.common.runtime import Runtime
from sim.common.time_windows import utcnow
from sim.mock_finsight.models import UPGRADES as FINSIGHT_UPGRADES, metadata as finsight_md
from sim.mock_sap.models import metadata as sap_md


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _databases(settings) -> list[tuple[str, str, object]]:
    """(database name, URL, table metadata) for the three databases, in creation order."""
    return [
        (url.rsplit("/", 1)[-1], url, tables)
        for url, tables in ((settings.sap_db_url, sap_md), (settings.finsight_db_url, finsight_md),
                            (settings.integration_db_url, integration_md))
    ]


def _extract_settings(args):
    """Settings for an extraction run. --ignore-interval makes it an on-demand run: no minimum interval
    between pulls and no waiting for the source's schedule slot."""
    settings = get_settings()
    if args.ignore_interval:
        settings = settings.model_copy(update={"extract_interval_minutes": 0, "extract_schedule": False})
    return settings


def _schedules() -> dict[str, tuple[str, object]]:
    """{ODP provider: (source name, Schedule)} for all 12 sources."""
    from sim.common.reference_data import GL_SCHEDULE, PROVIDER_GL
    from sim.domains.registry import DOMAINS

    schedules = {PROVIDER_GL: ("gl", GL_SCHEDULE)}
    schedules.update({domain.provider: (domain.name, domain.schedule) for domain in DOMAINS.values()})
    return schedules


def _queue_summary(depth: dict) -> dict:
    """Turn {(topic, status): count} into {"topic status": count} for JSON output."""
    return {f"{topic} {status}": count for (topic, status), count in sorted(depth.items())}


async def _admin(base: str, method: str, path: str, **request_kwargs):
    """Call an /admin endpoint of a mock service and return the JSON body."""
    async with httpx.AsyncClient(base_url=base, timeout=120) as client:
        response = await client.request(method, path, **request_kwargs)
        response.raise_for_status()
        return response.json()


async def cmd_init_db(args) -> None:
    """Create the tables in the three databases (drop them first with --reset)."""
    for name, url, tables in _databases(get_settings()):
        await create_schema(url, tables, reset=args.reset)
        if tables is finsight_md:  # widen columns of tables made by an older version
            db = make_engine(url, 1)
            async with db.begin() as conn:
                for statement in FINSIGHT_UPGRADES:
                    await conn.exec_driver_sql(statement)
            await db.dispose()
        state = "re-created" if args.reset else "ready"
        table_names = ", ".join(table.name for table in tables.sorted_tables)
        print(f"{name}: {state} ({table_names})")


async def cmd_reset(args) -> None:
    """Delete all simulation data and reset the in-memory state of running mocks."""
    if not args.yes:
        names = ", ".join(name for name, _url, _tables in _databases(get_settings()))
        sys.exit(f"This deletes all simulation data in {names}. Re-run with --yes.")
    settings = get_settings()
    for name, url, tables in _databases(settings):
        db = make_engine(url, 1)
        await truncate_all(db, tables)
        # Restart sequences so change_seq and batch ID suffixes start again at 1.
        async with db.begin() as conn:
            for sequence in tables._sequences.values():
                await conn.exec_driver_sql(f'ALTER SEQUENCE "{sequence.name}" RESTART WITH 1')
        await db.dispose()
        print(f"{name}: {len(tables.sorted_tables)} tables truncated, sequences restarted")
    # Running mocks also keep state in memory (faults, locked tenants, rate-limit windows, token lifetime).
    for name, base in (("mock SAP", settings.sap_base_url), ("mock FinSight", settings.finsight_base_url)):
        try:
            async with httpx.AsyncClient(base_url=base, timeout=10) as client:
                (await client.post("/admin/reset")).raise_for_status()
            print(f"{name}: in-memory state reset")
        except httpx.HTTPError:
            print(f"{name}: not running (nothing in memory to reset)")


ALL_SOURCE_NAMES = ("gl", "ap", "ar", "costcentre", "profitcentre", "matledger", "po", "so", "fixedasset", "bank",
                    "budget", "inventory")


def _selected_sources(text_value: str | None) -> list[str]:
    """Source names from a --sources value (names or ids such as SRC-007); default all 12, GL first."""
    from sim.domains.registry import find_domain

    if not text_value:
        return list(ALL_SOURCE_NAMES)
    selected = []
    for item in text_value.split(","):
        item = item.strip().lower()
        if item in ("gl", "src-001"):
            name = "gl"
        else:
            domain = find_domain(item)
            if domain is None:
                sys.exit(f"unknown source {item!r}; allowed: {', '.join(ALL_SOURCE_NAMES)} (or SRC-001..SRC-012)")
            name = domain.name
        if name not in selected:
            selected.append(name)
    return [name for name in ALL_SOURCE_NAMES if name in selected]


async def _generate_gl(args) -> None:
    """Post GL documents (SRC-001) and list the ones with a deliberate defect."""
    body = {
        "count": args.docs,
        "bad_ratio": args.bad_ratio,
        "special_ratio": args.special_ratio,
        "reversal_ratio": args.reversal_ratio,
        "fx_ratio": args.fx_ratio,
        "seed": args.seed,
    }
    if args.bad_count is not None:
        body["bad_count"] = args.bad_count
    if args.kinds:
        body["bad_kinds"] = args.kinds.split(",")
    if args.company_codes:
        body["company_codes"] = args.company_codes.split(",")
    result = await _admin(get_settings().sap_base_url, "POST", "/admin/generate", json=body)
    defective = [doc for doc in result["documents"] if doc.get("badKind")]
    print(f"SRC-001 gl: created {result['created']} documents ({len(defective)} with a deliberate defect)")
    for doc in defective:
        print(f"  {doc['documentKey']:<22} {doc['badKind']:<20} expected rule {doc['expectedRule']}")


async def _generate_other(names: list[str], count: int, company_codes: str | None, seed: int | None) -> None:
    """Create `count` business events for each of the given non-GL sources."""
    body: dict = {"sources": names, "count": count, "seed": seed}
    if company_codes:
        body["company_codes"] = company_codes.split(",")
    result = await _admin(get_settings().sap_base_url, "POST", "/admin/sources/generate", json=body)
    print(f"  {'source':<8} {'name':<13} {'table':<14} {'events':>6} {'records':>8} {'new':>6} {'changed':>8}")
    for source_id, info in result["sources"].items():
        print(f"  {source_id:<8} {info['name']:<13} {info['table']:<14} {info['events']:>6} "
              f"{info['records']:>8} {info['created']:>6} {info['changed']:>8}")


async def cmd_generate(args) -> None:
    """Create data in mock SAP for all 12 sources, or the ones in --sources.

    GL gets --docs journal entries (with the GL options for defects, reversals, special periods, FX);
    every other source gets --docs business events (or --count, if given).
    """
    names = _selected_sources(args.sources)
    if "gl" in names:
        await _generate_gl(args)
    others = [name for name in names if name != "gl"]
    if others:
        count = args.count if args.count is not None else args.docs
        await _generate_other(others, count, args.company_codes, args.seed)


async def cmd_generate_sources(args) -> None:
    """Shortcut kept for older scripts: `generate` for the 11 non-GL sources only."""
    names = [name for name in _selected_sources(args.sources) if name != "gl"] if args.sources else \
        list(ALL_SOURCE_NAMES[1:])
    await _generate_other(names, args.count, args.company_codes, args.seed)


def _switch_service(runtime: Runtime, service: str) -> None:
    """Make the shared runtime log as the next pipeline service."""
    runtime.service = service
    runtime.log = JsonLogger(service)


async def _run_gl_once(args) -> None:
    """Extract, transform, load and reconcile the GL once in this process."""
    from sim.extractor.worker import SapClient, run_once as extract
    from sim.loader.client import FinSightClient
    from sim.loader.worker import drain as load_drain
    from sim.reconciler.worker import make_clients, run_once as reconcile
    from sim.transformer.worker import drain as transform_drain

    runtime = Runtime("sap-extraction-agent", settings=_extract_settings(args))
    sap = SapClient(runtime)
    finsight = FinSightClient(runtime)
    recon_sap, recon_finsight = make_clients(runtime)
    try:
        print("SRC-001 gl")
        print("  extract   ", await extract(runtime, sap))
        _switch_service(runtime, "transformation-engine")
        print("  transform ", await transform_drain(runtime), "documents")
        _switch_service(runtime, "finsight-loader")
        print("  load      ", await load_drain(runtime, finsight), "documents")
        _switch_service(runtime, "reconciliation-service")
        print("  reconcile ", await reconcile(runtime, recon_sap, recon_finsight), "batch(es)")
    finally:
        await sap.close()
        await finsight.close()
        await recon_sap.aclose()
        await recon_finsight.aclose()
        await runtime.close()


async def cmd_run_once(args) -> None:
    """Run extract, transform, load and reconcile once for all 12 sources (or the ones in --sources)."""
    names = _selected_sources(args.sources)
    if "gl" in names:
        await _run_gl_once(args)
    others = [name for name in names if name != "gl"]
    if others:
        await _run_domains_once(args, others)


async def _run_domains_once(args, names: list[str]) -> None:
    """One extract-transform-load-reconcile cycle for the given non-GL domains."""
    from sim.domains.pipeline import SERVICE, Clients, cycle
    from sim.domains.registry import DOMAINS

    runtime = Runtime(SERVICE, settings=_extract_settings(args))
    clients = Clients(runtime)
    try:
        summary = await cycle(runtime, clients, [DOMAINS[name] for name in names])
    finally:
        await clients.close()
        await runtime.close()
    print(f"  {'domain':<13} {'extract':<10} {'units':>6} {'records':>8} {'loaded':>7} {'reconciled':>10}")
    for name, result in summary.items():
        extracted = result["extract"]
        print(f"  {name:<13} {extracted['status']:<10} {extracted.get('units', 0):>6} "
              f"{extracted.get('records', 0):>8} {result['loaded']:>7} {result['reconciled']:>10}"
              + (f"  ({extracted['reason']})" if extracted.get("reason") else ""))


async def cmd_run_domains(args) -> None:
    """Shortcut kept for older scripts: `run-once` for the 11 non-GL domains only."""
    names = [name for name in _selected_sources(args.domains) if name != "gl"] if args.domains else \
        list(ALL_SOURCE_NAMES[1:])
    await _run_domains_once(args, names)


async def _domain_stage(args, stage: str) -> None:
    """Run one stage (extract, transform, load or reconcile) for the non-GL sources in --sources."""
    from sim.domains import extract, load, reconcile, transform
    from sim.domains.pipeline import SERVICE, Clients, by_priority, drain
    from sim.domains.registry import DOMAINS

    names = [name for name in _selected_sources(getattr(args, "sources", None)) if name != "gl"]
    if not names:
        return
    settings = _extract_settings(args) if stage == "extract" else get_settings()
    runtime = Runtime(SERVICE, settings=settings)
    clients = Clients(runtime)
    try:
        for domain in by_priority(DOMAINS[name] for name in names):
            if stage == "extract":
                result = await extract.run_once(runtime, clients.sap, domain)
            elif stage == "transform":
                result = {"processed": await drain(transform.run_once, runtime, domain)}
            elif stage == "load":
                result = {"finished": await drain(lambda: load.run_once(runtime, clients.finsight, domain))}
            else:
                result = {"reconciled": await reconcile.run_once(runtime, clients.admin_finsight, domain)}
            print(f"{domain.source_id} {domain.name:<13} {json.dumps(result, default=str)}")
    finally:
        await clients.close()
        await runtime.close()


async def cmd_extract(args) -> None:
    """Run only the extraction once for all 12 sources (or --sources). Needs mock SAP, not FinSight."""
    from sim.extractor.worker import SapClient, run_once as extract

    if "gl" in _selected_sources(args.sources):
        runtime = Runtime("sap-extraction-agent", settings=_extract_settings(args))
        sap = SapClient(runtime)
        try:
            print("SRC-001 gl           ", json.dumps(await extract(runtime, sap), default=str))
        finally:
            await sap.close()
            await runtime.close()
    await _domain_stage(args, "extract")


async def cmd_transform(args) -> None:
    """Run only the transformation until the raw topics of all 12 sources (or --sources) are empty."""
    from sim.transformer.worker import drain as transform_drain

    if "gl" in _selected_sources(args.sources):
        runtime = Runtime("transformation-engine")
        try:
            print("SRC-001 gl           ", json.dumps({"processed": await transform_drain(runtime)}))
        finally:
            await runtime.close()
    await _domain_stage(args, "transform")


async def cmd_load(args) -> None:
    """Run only the loading until the ready topics of all 12 sources (or --sources) are empty."""
    if "gl" in _selected_sources(args.sources):
        await _load_gl()
    await _domain_stage(args, "load")


async def cmd_reconcile(args) -> None:
    """Run only the reconciliation once for all 12 sources (or --sources)."""
    if "gl" in _selected_sources(args.sources):
        await _reconcile_gl()
    await _domain_stage(args, "reconcile")


async def _load_gl() -> None:
    """Run the GL loader until finsight.ready.gl.v1 is empty (needs mock FinSight)."""
    from sim.loader.client import FinSightClient
    from sim.loader.worker import drain as load_drain

    runtime = Runtime("finsight-loader")
    finsight = FinSightClient(runtime)
    try:
        finished = await load_drain(runtime, finsight)
        calls_query = text(
            "SELECT outcome, count(*) AS n, sum(record_count) AS records FROM load_calls GROUP BY 1"
        )
        async with runtime.engine.connect() as conn:
            depth = await queue.depth(conn)
            calls = (await conn.execute(calls_query)).all()
        print(json.dumps({
            "documentsFinished": finished,
            "queue": _queue_summary(depth),
            "loadCallsSoFar": {row.outcome: {"calls": row.n, "records": int(row.records)} for row in calls},
        }, indent=2))
        waiting = depth.get((TOPIC_READY, "NEW"), 0)
        if waiting:
            print(f"{waiting} message(s) still NEW: FinSight paused them (circuit open, tenant locked or "
                  f"maintenance). Run `load` again later.")
    finally:
        await finsight.close()
        await runtime.close()


async def _reconcile_gl() -> None:
    """Run the GL Reconciliation Service once (needs mock SAP and mock FinSight)."""
    from sim.reconciler.worker import make_clients, run_once as reconcile

    runtime = Runtime("reconciliation-service")
    sap, finsight = make_clients(runtime)
    try:
        reconciled = await reconcile(runtime, sap, finsight)
        latest_query = (
            select(batch_runs.c.batch_id, batch_runs.c.status)
            .where(batch_runs.c.domain == "gl")
            .order_by(batch_runs.c.extract_started_at.desc())
            .limit(5)
        )
        token_query = (select(delta_tokens.c.committed_token, delta_tokens.c.pending_batch_id)
                       .where(delta_tokens.c.provider == "ZI_JOURNALENTRYITEM_ODP"))
        async with runtime.engine.connect() as conn:
            latest = (await conn.execute(latest_query)).all()
            token_row = (await conn.execute(token_query)).first()
        print(json.dumps({
            "batchesReconciled": reconciled,
            "latestBatches": {row.batch_id: row.status for row in latest},
            "committedToken": token_row.committed_token if token_row else None,
            "pendingBatch": token_row.pending_batch_id if token_row else None,
        }, indent=2))
        if reconciled == 0 and token_row and token_row.pending_batch_id:
            print("Nothing reconciled: the pending batch still has messages waiting in sap.raw.gl.v1 or "
                  "finsight.ready.gl.v1. Run `transform` and `load` first.")
    finally:
        await sap.aclose()
        await finsight.aclose()
        await runtime.close()


async def cmd_status(args) -> None:
    """Print the delta token, queue depth, latest batches and mock statistics."""
    settings = get_settings()
    token_query = select(delta_tokens).order_by(delta_tokens.c.provider)
    runs_query = (
        select(
            batch_runs.c.batch_id,
            batch_runs.c.status,
            batch_runs.c.docs_extracted,
            batch_runs.c.lines_extracted,
            batch_runs.c.from_token,
            batch_runs.c.to_token,
        )
        .order_by(batch_runs.c.extract_started_at.desc())
        .limit(args.limit)
    )
    db = make_engine(settings.integration_db_url, 1)
    async with db.connect() as conn:
        token_rows = (await conn.execute(token_query)).mappings().all()
        freshness = dict((await conn.execute(
            select(batch_runs.c.domain, func.max(batch_runs.c.reconciled_at))
            .where(batch_runs.c.status.in_(["RECONCILED", "RECONCILED_WITH_EXCEPTIONS"]))
            .group_by(batch_runs.c.domain))).all())
        depth = await queue.depth(conn)
        runs = (await conn.execute(runs_query)).mappings().all()
    await db.dispose()

    print("Extraction schedule and delta tokens:")
    print(f"  {'source':<13} {'schedule':<42} {'next run (IST)':<16} {'committed token':<16} pending batch")
    tokens = {row["provider"]: row for row in token_rows}
    now = utcnow()
    for provider, (name, schedule) in _schedules().items():
        row = tokens.get(provider) or {}
        if not row.get("last_run_at") or row["last_run_at"] < schedule.slot_start(now):
            next_run = "due now"  # has not run in the current slot: runs on the next worker poll
        else:
            next_run = f"{schedule.next_start(now):%d %b %H:%M}"
        print(f"  {name:<13} {schedule.describe():<42} {next_run:<16} "
              f"{row.get('committed_token') or '(none)':<16} {row.get('pending_batch_id') or '-'}")
    if not get_settings().extract_schedule:
        print("  (EXTRACT_SCHEDULE is off: sources run whenever the ODP interval allows)")

    print("\nFreshness (last reconciled batch per domain vs its tier SLA):")
    sla_by_tier = FRESHNESS_SLA_SECONDS
    for name, tier in sorted(metrics_domain_tiers().items(), key=lambda item: item[1]):
        last = freshness.get(name)
        if last is None:
            verdict, age = "NO DATA", "-"
        else:
            seconds = (now - last).total_seconds()
            verdict = "OK" if seconds <= sla_by_tier[tier] else "LATE"
            age = f"{int(seconds // 3600)}h {int(seconds % 3600 // 60):02d}m"
        print(f"  {name:<13} Tier {tier}  SLA {sla_by_tier[tier] // 60:>5} min  age {age:>9}  {verdict}")
    print("\nQueue (topic / status / messages):")
    for (topic, status), count in sorted(depth.items()):
        print(f"  {topic:<22} {status:<11} {count}")
    print("\nLatest batches:")
    for run in runs:
        print(f"  {run['batch_id']}  {run['status']:<27} docs={run['docs_extracted']:<5} "
              f"lines={run['lines_extracted']:<6} {run['from_token'] or 'initial'} -> {run['to_token']}")
    for name, base in (("mock SAP", settings.sap_base_url), ("mock FinSight", settings.finsight_base_url)):
        try:
            print(f"\n{name}:", json.dumps(await _admin(base, "GET", "/admin/stats")))
        except httpx.HTTPError as exc:
            print(f"\n{name}: not reachable ({type(exc).__name__})")


async def cmd_sap_fault(args) -> None:
    """Inject a fault in mock SAP, or clear all faults."""
    base = get_settings().sap_base_url
    if args.mode == "clear":
        _print(await _admin(base, "DELETE", "/admin/faults"))
    else:
        fault = {"mode": args.mode, "count": args.count, "skip": args.skip, "delay": args.delay}
        _print(await _admin(base, "POST", "/admin/faults", json=fault))


async def cmd_fs_fault(args) -> None:
    """Inject a fault in mock FinSight, or clear all faults."""
    base = get_settings().finsight_base_url
    if args.mode == "clear":
        _print(await _admin(base, "DELETE", "/admin/faults"))
    else:
        fault = {"mode": args.mode, "count": args.count, "tenant": args.tenant,
                 "retry_after": args.retry_after}
        _print(await _admin(base, "POST", "/admin/faults", json=fault))


async def cmd_tenant(args) -> None:
    """Lock or unlock a FinSight tenant."""
    path = f"/admin/tenants/{args.tenant}/{args.action}"
    _print(await _admin(get_settings().finsight_base_url, "POST", path))


async def cmd_tokens(args) -> None:
    """Expire or revoke all FinSight access tokens."""
    _print(await _admin(get_settings().finsight_base_url, "POST", f"/admin/tokens/{args.action}"))


async def cmd_tamper(args) -> None:
    """Change one amount in FinSight to cause a reconciliation break."""
    body = {"tenantId": args.tenant, "lineItemId": args.line, "deltaAmount": args.delta}
    _print(await _admin(get_settings().finsight_base_url, "POST", "/admin/tamper", json=body))


async def cmd_delete_doc(args) -> None:
    """Delete a document in FinSight to cause a missing-record break."""
    body = {"tenantId": args.tenant, "documentId": args.doc}
    _print(await _admin(get_settings().finsight_base_url, "POST", "/admin/delete-document", json=body))


async def list_parked(engine, topic: str, batch: str | None = None) -> list[dict]:
    """Parked messages on a topic (DLQ or BEQ), optionally for one batch, oldest first."""
    query = (
        "SELECT id, batch_id, msg_key, error_code, error_detail, created_at FROM message_queue "
        "WHERE topic = :t AND status = 'PARKED'"
    )
    if batch:
        query += " AND batch_id = :b"
    query += " ORDER BY id"
    async with engine.connect() as conn:
        result = await conn.execute(text(query), {"t": topic, "b": batch})
        return [dict(row) for row in result.mappings()]


async def replay_dlq(engine, batch: str | None = None, error_code: str | None = None) -> int:
    """Move parked DLQ messages back to the stage that failed them and return how many moved.

    Load-stage entries go to finsight.ready.gl.v1, transform-stage entries to sap.raw.gl.v1.
    Their batches are set to REPLAYING so the Reconciliation Service checks them again.
    """
    replayed = 0
    async with engine.begin() as conn:
        query = "SELECT * FROM message_queue WHERE topic = :t AND status = 'PARKED'"
        params = {"t": TOPIC_DLQ}
        if batch:
            query += " AND batch_id = :b"
            params["b"] = batch
        if error_code:
            query += " AND error_code = :c"
            params["c"] = error_code
        messages = (await conn.execute(text(query + " ORDER BY id FOR UPDATE"), params)).mappings().all()
        batches = set()
        for message in messages:
            payload = message["payload"]
            if payload.get("stage") == "load":
                topic, body = TOPIC_READY, payload["ready"]
            else:
                topic, body = TOPIC_RAW, payload["document"]
            await queue.publish(conn, topic, message["msg_key"], body, message["batch_id"],
                                message["correlation_id"])
            await queue.ack(conn, [message["id"]], {"replayed": True}, status="REPLAYED")
            batches.add(message["batch_id"])
            replayed += 1
        if batches:
            await conn.execute(
                update(batch_runs).where(batch_runs.c.batch_id.in_(batches)).values(status="REPLAYING")
            )
    return replayed


async def cmd_parked(args, topic: str) -> None:
    """List parked DLQ/BEQ messages, or replay the DLQ."""
    db = make_engine(get_settings().integration_db_url, 1)
    try:
        if args.action == "list":
            for message in await list_parked(db, topic, args.batch):
                detail = message["error_detail"]
                first_detail = detail[0] if isinstance(detail, list) and detail else detail
                detail_text = json.dumps(first_detail, default=str)[:160]
                print(f"{message['id']:>6} {message['batch_id']} {message['msg_key']:<28} "
                      f"{message['error_code']}  {detail_text}")
        elif topic == TOPIC_DLQ:
            print(f"replayed {await replay_dlq(db, args.batch, args.code)} DLQ message(s)")
        else:
            sys.exit("BEQ records are fixed in SAP; the correction arrives as a new delta. "
                     "Only `list` is supported.")
    finally:
        await db.dispose()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sim.cli", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    command = sub.add_parser("init-db", help="create tables in the three databases")
    command.add_argument("--reset", action="store_true", help="drop and re-create (deletes data)")
    command = sub.add_parser("reset", help="truncate all simulation tables")
    command.add_argument("--yes", action="store_true")

    command = sub.add_parser("generate", help="create data in mock SAP for all 12 sources (or --sources)")
    command.add_argument("--sources", help="comma list of names or ids (gl,ap,ar,costcentre,profitcentre,"
                                           "matledger,po,so,fixedasset,bank,budget,inventory); default all")
    command.add_argument("--docs", type=int, default=50,
                         help="GL documents, and business events for every other source (default 50)")
    command.add_argument("--count", type=int, help="business events per non-GL source (default: --docs)")
    command.add_argument("--bad-ratio", type=float, default=0.0, help="GL only")
    command.add_argument("--bad-count", type=int, help="GL only")
    command.add_argument("--kinds", help="GL only, comma list: future_date,invalid_date,missing_cost_centre,"
                                         "unknown_cost_centre,unbalanced,bad_currency,gst_mix,unknown_account")
    command.add_argument("--special-ratio", type=float, default=0.05, help="GL only")
    command.add_argument("--reversal-ratio", type=float, default=0.0, help="GL only")
    command.add_argument("--fx-ratio", type=float, default=0.1, help="GL only")
    command.add_argument("--company-codes")
    command.add_argument("--seed", type=int)

    command = sub.add_parser("generate-sources", help="shortcut: generate for the 11 non-GL sources only")
    command.add_argument("--sources", help="comma list of ids or names (ap,ar,costcentre,profitcentre,matledger,"
                                           "po,so,fixedasset,bank,budget,inventory); default all")
    command.add_argument("--count", type=int, default=10, help="business events per source")
    command.add_argument("--company-codes")
    command.add_argument("--seed", type=int)

    command = sub.add_parser("run-once", help="extract, transform, load and reconcile all 12 sources once, "
                                              "in this process")
    command.add_argument("--sources", help="comma list of names or ids; default all 12")
    command.add_argument("--ignore-interval", action="store_true",
                         help="on-demand run: skip the schedule slots and the 30-minute ODP interval (demo)")

    command = sub.add_parser("run-domains", help="shortcut: run-once for the 11 non-GL domains only")
    command.add_argument("--domains", help="comma list (ap,ar,costcentre,profitcentre,matledger,po,so,"
                                           "fixedasset,bank,budget,inventory); default all")
    command.add_argument("--ignore-interval", action="store_true", help="on-demand run: skip the schedule slots and the ODP interval")

    command = sub.add_parser("extract", help="run only the extraction once (mock SAP -> sap.raw.<domain>.v1)")
    command.add_argument("--ignore-interval", action="store_true", help="on-demand run: skip the schedule slot and the ODP interval")
    command.add_argument("--sources", help="comma list of names or ids; default all 12")

    for name, text_help in (
            ("transform", "run only the transformation (sap.raw.<domain>.v1 -> finsight.ready.<domain>.v1 / beq / dlq)"),
            ("load", "run only the loading (finsight.ready.<domain>.v1 -> FinSight)"),
            ("reconcile", "run only the reconciliation (compare SAP and FinSight, commit the delta token)")):
        command = sub.add_parser(name, help=text_help)
        command.add_argument("--sources", help="comma list of names or ids; default all 12")

    command = sub.add_parser("status", help="delta token, queue depth, batches, mock stats")
    command.add_argument("--limit", type=int, default=10)

    command = sub.add_parser("sap-fault", help="inject a mock SAP fault")
    command.add_argument("mode", choices=["timeout", "503", "500", "401", "drop", "clear"])
    command.add_argument("--count", type=int, default=1)
    command.add_argument("--skip", type=int, default=0, help="successful requests before the fault starts")
    command.add_argument("--delay", type=float, default=65.0)

    command = sub.add_parser("fs-fault", help="inject a mock FinSight fault")
    command.add_argument("mode", choices=["429", "500", "503", "504", "504-after-commit", "409", "clear"])
    command.add_argument("--count", type=int, default=1)
    command.add_argument("--tenant")
    command.add_argument("--retry-after", type=int, default=1)

    command = sub.add_parser("tenant", help="lock or unlock a FinSight tenant")
    command.add_argument("action", choices=["lock", "unlock"])
    command.add_argument("tenant")

    command = sub.add_parser("tokens", help="expire or revoke all FinSight access tokens")
    command.add_argument("action", choices=["expire", "revoke"])

    command = sub.add_parser("tamper", help="change an amount in FinSight (reconciliation break test)")
    command.add_argument("--tenant", required=True)
    command.add_argument("--line", required=True, help="lineItemId, e.g. MC01-2025-100000001-001")
    command.add_argument("--delta", default="1.50")

    command = sub.add_parser("delete-doc", help="delete a document in FinSight (missing-record break test)")
    command.add_argument("--tenant", required=True)
    command.add_argument("--doc", required=True)

    for name in ("dlq", "beq"):
        is_dlq = name == "dlq"
        command = sub.add_parser(name, help=f"inspect{' or replay' if is_dlq else ''} the {name.upper()}")
        command.add_argument("action", choices=["list", "replay"] if is_dlq else ["list"])
        command.add_argument("--batch")
        command.add_argument("--code", help="replay only this error code")
    return parser


def main(argv=None) -> None:
    args = _build_parser().parse_args(argv)
    handlers = {
        "init-db": cmd_init_db,
        "reset": cmd_reset,
        "generate": cmd_generate,
        "generate-sources": cmd_generate_sources,
        "run-once": cmd_run_once,
        "run-domains": cmd_run_domains,
        "extract": cmd_extract,
        "transform": cmd_transform,
        "load": cmd_load,
        "reconcile": cmd_reconcile,
        "status": cmd_status,
        "sap-fault": cmd_sap_fault,
        "fs-fault": cmd_fs_fault,
        "tenant": cmd_tenant,
        "tokens": cmd_tokens,
        "tamper": cmd_tamper,
        "delete-doc": cmd_delete_doc,
        "dlq": lambda parsed: cmd_parked(parsed, TOPIC_DLQ),
        "beq": lambda parsed: cmd_parked(parsed, TOPIC_BEQ),
    }
    try:
        asyncio.run(handlers[args.cmd](args))
    except httpx.ConnectError as exc:
        sys.exit(f"Cannot reach a mock service ({exc}). Start them with .\\run_all.ps1 first.")


if __name__ == "__main__":
    main()
