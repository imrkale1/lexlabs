"""What happens to a booking that was already approved when the plan changes."""
import random
from datetime import timedelta

import pytest

from lexlabs import RULES, tools
from lexlabs import simulator as sim
from lexlabs.approvals import Approvals, Refused
from lexlabs.models import Event
from lexlabs.orchestrator import Orchestrator


def approve_all(approvals, plan, person="mona"):
    for a in plan.actions:
        approvals.approve(a.id, person, plan.version, 1)


def kinds(plan):
    return [a.kind for a in plan.actions if a.kind != "send_message"]


def test_full_scenario_when_every_plan_is_approved(sesame, approvals):
    orch, events = sesame
    seen = []
    for e in events:
        plan = orch.handle(e).plan
        approve_all(approvals, plan)
        live = approvals.active_booking("sesame")
        seen.append((kinds(plan), live.details if live else None))
    assert seen == [
        (["book_freight"], "sailing arriving 2026-03-22"),
        (["cancel_booking", "book_freight"], "8000 kg from another site"),
        (["cancel_booking"], None),
        (["book_freight"], "4000 kg by air")]  # a second, different flight: the old bug
    money = [(r["kind"], r["cost_usd"]) for r in approvals.outbox() if r["kind"] != "send_message"]
    assert money == [("book_freight", 6500), ("cancel_booking", 0), ("book_freight", 16000),
                     ("cancel_booking", 3200), ("book_freight", 12000)]


def test_new_booking_waits_until_the_old_one_is_cancelled(sesame, approvals):
    orch, events = sesame
    approve_all(approvals, orch.handle(events[0]).plan)
    orch.handle(events[1])
    with pytest.raises(Refused, match="cancel_old_booking_first"):
        approvals.approve("sesame-v2-booking", "mona", 2, 1)
    assert approvals.approve("sesame-v2-cancel", "mona", 2, 1) == "sent"
    assert approvals.approve("sesame-v2-booking", "mona", 2, 1) == "sent"


def test_only_a_manager_can_cancel(sesame, approvals):
    orch, events = sesame
    approve_all(approvals, orch.handle(events[0]).plan)
    orch.handle(events[1])
    for person in ("vera", "pete", "stranger"):
        with pytest.raises(Refused, match="not_allowed"):
            approvals.approve("sesame-v2-cancel", person, 2, 1)


def test_unapproved_booking_needs_no_cancelling(sesame):
    orch, events = sesame
    orch.handle(events[0])
    assert kinds(orch.handle(events[1]).plan) == ["book_freight"]


def test_ignored_cancellation_is_drafted_again(sesame, approvals):
    """Nobody approved the cancellation in v2, so the old booking is still live in v3."""
    orch, events = sesame
    approve_all(approvals, orch.handle(events[0]).plan)
    orch.handle(events[1])
    assert kinds(orch.handle(events[2]).plan) == ["cancel_booking"]


def test_same_thing_can_be_booked_again_after_cancelling(sesame, approvals):
    orch, events = sesame
    approve_all(approvals, orch.handle(events[0]).plan)
    approve_all(approvals, orch.handle(events[2]).plan)  # on time after all: cancel
    assert approvals.active_booking("sesame") is None
    plan = orch.handle(events[0]).plan  # late again, same sailing
    approve_all(approvals, plan)
    assert approvals.active_booking("sesame").details == "sailing arriving 2026-03-22"


def test_cancel_fee_stops_a_switch_that_is_not_worth_it(agents, approvals):
    """Air is $500 cheaper, enough to switch, until you add the $1,300 cancel fee."""
    orch = Orchestrator(agents, approvals, "s", sim.shipment())
    approve_all(approvals, orch.handle(sim.sesame().events[0]).plan)
    plan = orch.handle(Event(id="E2", sender="erp_system", text="Stock count",
                             changes={"stock_kg": 15000})).plan
    totals = {o.id: o.total_usd for o in tools.options(
        orch.shipment.model_copy(update={"booking": None}))}
    assert totals["rebook"] - totals["air_bridge"] == 500
    assert plan.option.id == "rebook" and kinds(plan) == []


CHANGES = [
    lambda r: {"new_arrival": sim.PLANNED + timedelta(hours=r.randint(0, 45 * 24))},
    lambda r: {"stock_kg": r.randint(0, 20000)},
    lambda r: {"rebook_arrival": None},
    lambda r: {"rebook_arrival": sim.NOW + timedelta(days=r.randint(5, 30)),
               "rebook_freight_usd": r.randint(1000, 20000)},
    lambda r: {"new_arrival": None}]


@pytest.mark.parametrize("seed", range(300))
def test_rules_that_must_always_hold(seed, agents, monkeypatch):
    """Random events, random people, random clicks. These rules must hold after every one."""
    monkeypatch.setitem(RULES["planning"], "max_versions", 8)
    r, approvals = random.Random(seed), Approvals()
    orch = Orchestrator(agents, approvals, "s", sim.random_shipment(seed))
    old = []
    for n in range(12):
        trusted = r.random() < 0.8
        out = orch.handle(Event(id=f"E{n}", text="news",
                                sender="carrier_system" if trusted else "supplier_email",
                                changes=r.choices(CHANGES, [5, 5, 2, 4, 0.5])[0](r)))
        before = orch.plan
        for a in r.choices(old, k=3) if old else []:  # clicks on old plans
            if a[0] != (before.version if before else 0):
                with pytest.raises(Refused):
                    approvals.approve(a[1], "mona", a[0], 1)
        if out.status == "needs_human" and out.plan:
            for a in out.plan.actions:
                with pytest.raises(Refused, match="on_hold"):
                    approvals.approve(a.id, "mona", out.plan.version, 1)
        if out.status == "new_plan":
            options = tools.options(orch.shipment)
            assert out.plan.option in options
            assert (out.plan.option.total_usd - min(o.total_usd for o in options)
                    < RULES["planning"]["switch_margin_usd"])
            for a in r.sample(out.plan.actions, r.randint(0, len(out.plan.actions))):
                try:
                    approvals.approve(a.id, r.choice(["mona", "mona", "pete"]), out.plan.version, 1)
                except Refused as e:
                    assert e.code in ("not_allowed", "cancel_old_booking_first")
            old += [(out.plan.version, a.id) for a in out.plan.actions]
        rows = approvals.outbox()
        booked = sum(x["kind"] == "book_freight" for x in rows)
        cancelled = sum(x["kind"] == "cancel_booking" for x in rows)
        assert booked - cancelled in (0, 1), "more than one live booking"
        assert (approvals.active_booking("s") is not None) == (booked - cancelled == 1)
        assert len({x["once_key"] for x in rows}) == len(rows)
