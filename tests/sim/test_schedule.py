"""Tier-based extraction schedule (api/API_SAP_Source.yaml `schedule`, docs section 7.4).

Tier 1 and 2 sources run every 30 minutes, each at its own minute offset so they never all call SAP at
the same moment. Tier 3 sources run once a day at 05:00 IST in the order PC -> CC -> FA -> budget.
"""
from __future__ import annotations

import io
from datetime import datetime, time, timezone

import httpx
import pytest
from sqlalchemy import select, text

from sim.common.config import get_settings
from sim.common.logs import JsonLogger
from sim.common.metrics import domain_tiers
from sim.common.models import load_calls
from sim.common.reference_data import FRESHNESS_SLA_SECONDS, GL_SCHEDULE
from sim.common.runtime import Runtime
from sim.common.time_windows import IST, Schedule, extraction_block_reason, finsight_drain_share
from sim.domains import extract
from sim.domains.pipeline import Clients, by_priority, cycle
from sim.domains.registry import DOMAINS


def ist(day, hour, minute):
    return datetime(2026, 12, day, hour, minute, tzinfo=IST).astimezone(timezone.utc)


def test_offsets_follow_the_spec():
    offsets = {"gl": GL_SCHEDULE.offset_minutes,
               **{name: domain.schedule.offset_minutes for name, domain in DOMAINS.items()}}
    assert offsets == {"gl": 0, "ap": 3, "ar": 6, "bank": 9, "matledger": 12, "po": 15, "so": 18,
                       "inventory": 21, "profitcentre": None, "costcentre": None, "fixedasset": None,
                       "budget": None}
    assert {name for name, domain in DOMAINS.items() if domain.schedule.tier == 3} == {
        "profitcentre", "costcentre", "fixedasset", "budget"}
    assert [DOMAINS[name].schedule.after for name in ("profitcentre", "costcentre", "fixedasset", "budget")] == [
        None, "profitcentre", "costcentre", "fixedasset"]


@pytest.mark.parametrize("now, start", [
    (ist(23, 10, 2), ist(23, 9, 33)),    # before 10:03 the 09:33 slot is still current
    (ist(23, 10, 3), ist(23, 10, 3)),
    (ist(23, 10, 32), ist(23, 10, 3)),
    (ist(23, 10, 33), ist(23, 10, 33)),
    (ist(23, 0, 1), ist(22, 23, 33)),    # just after midnight: yesterday's last slot
])
def test_slot_start_for_offset_3(now, start):
    assert Schedule(tier=1, offset_minutes=3).slot_start(now) == start.astimezone(IST)


def test_four_tier1_sources_start_three_minutes_apart():
    """The example of section 7.4: at 10:00 only GL starts; AP, AR and bank follow at :03, :06 and :09."""
    schedules = {"gl": GL_SCHEDULE, **{name: DOMAINS[name].schedule for name in ("ap", "ar", "bank")}}
    last_run = ist(23, 9, 45)  # everyone ran in the previous half hour
    due = {minute: [name for name, schedule in schedules.items()
                    if extraction_block_reason(ist(23, 10, minute), last_run, 0, schedule) is None]
           for minute in (0, 3, 6, 9)}
    assert due == {0: ["gl"], 3: ["gl", "ap"], 6: ["gl", "ap", "ar"], 9: ["gl", "ap", "ar", "bank"]}


def test_once_per_slot():
    schedule = Schedule(tier=1, offset_minutes=3)
    assert extraction_block_reason(ist(23, 10, 20), ist(23, 10, 3), 0, schedule) == "waiting_for_slot"
    assert extraction_block_reason(ist(23, 10, 33), ist(23, 10, 3), 0, schedule) is None
    assert extraction_block_reason(ist(23, 10, 20), ist(23, 10, 3), 0, None) is None  # schedule off (on demand)


def test_daily_tier3_runs_once_after_0500():
    schedule = Schedule(tier=3, daily_at=time(5, 0))
    assert schedule.slot_start(ist(23, 4, 59)) == ist(22, 5, 0).astimezone(IST)
    assert extraction_block_reason(ist(23, 5, 0), ist(22, 5, 1), 30, schedule) is None
    assert extraction_block_reason(ist(23, 14, 0), ist(23, 5, 1), 30, schedule) == "waiting_for_slot"
    assert schedule.next_start(ist(23, 14, 0)) == ist(24, 5, 0).astimezone(IST)


@pytest.fixture
async def scheduled(clean):
    """Domain pipeline with the production schedule and ODP interval (the test settings switch both off)."""
    settings = get_settings().model_copy(update={"extract_schedule": True, "extract_interval_minutes": 30})
    runtime = Runtime("domain-pipeline", settings=settings, log=JsonLogger("domain-pipeline", io.StringIO()))
    clients = Clients(runtime)
    async with httpx.AsyncClient(base_url=settings.sap_base_url, timeout=60) as sap_admin:
        body = {"sources": ["profitcentre", "costcentre", "fixedasset", "budget", "ap"], "count": 2, "seed": 1}
        (await sap_admin.post("/admin/sources/generate", json=body)).raise_for_status()
        yield runtime, clients
    await clients.close()
    await runtime.close()


async def test_tier3_runs_in_order_once_a_day(scheduled):
    runtime, clients = scheduled
    morning = ist(23, 5, 10)
    tier3 = [DOMAINS[name] for name in ("budget", "fixedasset", "costcentre", "profitcentre")]  # wrong order

    # Cost centres wait until profit centres have run and reconciled today
    skipped = await extract.run_once(runtime, clients.sap, DOMAINS["costcentre"], now=morning)
    assert skipped == {"status": "SKIPPED", "reason": "waiting_for_profitcentre"}

    # A cycle sorts by tier and dependency, so even listed backwards all four run, in order, in one cycle
    summary = await cycle(runtime, clients, tier3, now=morning)
    assert list(summary) == ["profitcentre", "costcentre", "fixedasset", "budget"]
    assert all(result["extract"]["status"] == "EXTRACTED" for result in summary.values())

    # Later the same day nothing runs again; the next day it does
    later = await cycle(runtime, clients, tier3, now=ist(23, 15, 0))
    assert {result["extract"]["reason"] for result in later.values()} == {"waiting_for_slot"}
    next_day = await extract.run_once(runtime, clients.sap, DOMAINS["profitcentre"], now=ist(24, 5, 1))
    assert next_day["status"] in ("EXTRACTED", "EMPTY")


async def test_tier1_source_waits_for_its_own_slot(scheduled):
    runtime, clients = scheduled
    ap = DOMAINS["ap"]
    first = await extract.run_once(runtime, clients.sap, ap, now=ist(23, 10, 4))
    assert first["status"] == "EXTRACTED"
    await cycle(runtime, clients, [ap], now=ist(23, 10, 5))  # finish and reconcile the batch
    assert (await extract.run_once(runtime, clients.sap, ap, now=ist(23, 10, 30)))["reason"] == "waiting_for_slot"
    # The ODP interval (30 min from 10:04) also has to pass, so 10:33 is still too early
    assert (await extract.run_once(runtime, clients.sap, ap, now=ist(23, 10, 33)))["status"] == "SKIPPED"
    assert (await extract.run_once(runtime, clients.sap, ap, now=ist(23, 10, 35)))["status"] in ("EXTRACTED", "EMPTY")


# Tier priority

def test_domains_are_processed_in_tier_order():
    order = [domain.name for domain in by_priority(reversed(list(DOMAINS.values())))]
    assert order == ["ap", "ar", "bank", "matledger", "po", "so", "inventory",
                     "profitcentre", "costcentre", "fixedasset", "budget"]


@pytest.mark.parametrize("hour, minute, reason", [
    (4, 29, "batch_window"), (4, 30, "catchup_grace"), (4, 44, "catchup_grace"), (4, 45, None)])
def test_catch_up_starts_at_0445(hour, minute, reason):
    assert extraction_block_reason(ist(23, hour, minute), None, 30) == reason


@pytest.mark.parametrize("day, hour, minute, share", [
    (6, 5, 59, 1.0),    # first Sunday, still in maintenance (the loader does not run at all)
    (6, 6, 0, 0.5), (6, 6, 14, 0.5), (6, 6, 15, 1.0),
    (13, 6, 5, 1.0),    # second Sunday: no maintenance, no ramp
])
def test_drain_ramp_after_finsight_maintenance(day, hour, minute, share):
    assert finsight_drain_share(ist(day, hour, minute)) == share


def test_freshness_sla_per_tier():
    tiers = domain_tiers()
    assert {name for name, tier in tiers.items() if tier == 1} == {"gl", "ap", "ar", "bank"}
    assert {FRESHNESS_SLA_SECONDS[tiers[name]] for name in ("gl", "po", "budget")} == {2700, 3600, 86400}


async def test_after_finsight_maintenance_tier1_loads_first_at_half_rate(clean):
    """Data extracted during FinSight maintenance waits; at 06:05 it drains Tier 1 first, calls halved."""
    settings = get_settings().model_copy(update={"loader_max_records_per_call": 20})  # ramp: 10 per call
    runtime = Runtime("domain-pipeline", settings=settings, log=JsonLogger("domain-pipeline", io.StringIO()))
    clients = Clients(runtime)
    try:
        async with httpx.AsyncClient(base_url=settings.sap_base_url, timeout=60) as sap_admin:
            body = {"sources": ["budget", "inventory", "po", "bank", "ap"], "count": 3, "seed": 2}
            (await sap_admin.post("/admin/sources/generate", json=body)).raise_for_status()
        domains = [DOMAINS[name] for name in ("budget", "inventory", "po", "bank", "ap")]
        during = await cycle(runtime, clients, domains, now=ist(6, 5, 30))  # first Sunday, FinSight maintenance
        assert all(result["extract"]["status"] == "EXTRACTED" and result["loaded"] == 0 for result in during.values())

        await cycle(runtime, clients, domains, now=ist(6, 6, 5))  # maintenance over: drain with the ramp
        async with runtime.engine.connect() as conn:
            calls = (await conn.execute(select(load_calls.c.loader_batch_id, load_calls.c.record_count)
                                        .order_by(load_calls.c.id))).all()
        prefix_tier = {domain.prefix: domain.schedule.tier for domain in DOMAINS.values()}
        tiers = [prefix_tier[batch_id.split("-")[1]] for batch_id, _ in calls]
        assert tiers == sorted(tiers) and tiers[0] == 1 and tiers[-1] == 3
        assert max(count for _, count in calls) == 10  # budget has more than 10 records per tenant
        async with runtime.engine.connect() as conn:
            waiting = (await conn.execute(text(
                "SELECT count(*) FROM message_queue WHERE topic LIKE 'finsight.ready.%' AND status <> 'DONE'"))).scalar()
        assert waiting == 0
    finally:
        await clients.close()
        await runtime.close()
