"""L2: handovers, order, re-planning and stopping. No AI is used here."""
from datetime import timedelta

import pytest

from lexlabs import simulator as sim
from lexlabs.approvals import Refused
from lexlabs.models import DecisionResult, DraftResult, Event, Message
from lexlabs.orchestrator import AgentFailed, Orchestrator


def arrival_event(n, when):
    return Event(id=f"A{n}", sender="carrier_system", text=f"New arrival {when}",
                 changes={"new_arrival": when})


def test_scenario_goes_from_v1_to_v4(sesame):
    orch, events = sesame
    plans = [orch.handle(e).plan for e in events]
    assert [p.version for p in plans] == [1, 2, 3, 4]
    assert [(p.level, p.option.id) for p in plans] == sim.sesame().expected


def test_order_and_handover(sesame, agents):
    orch, events = sesame
    orch.handle(events[0])
    assert agents.calls == [("signal", "E1"), ("severity", events[0].text[:40]),
                            ("decision", "high"), ("remediation", "rebook")]


def test_every_number_matches_its_tool(sesame):
    orch, events = sesame
    plan = orch.handle(events[0]).plan
    shown = {n.name: n.value for n in plan.numbers}
    assert (shown["delay_days"], shown["days_of_cover"]) == (26, 18)
    assert (shown["rebook.freight_usd"], shown["rebook.total_usd"]) == (6500, 11500)
    for o in plan.options:
        for field in ("arrives_in_days", "shortage_days", "freight_usd", "cancel_fee_usd",
                      "total_usd"):
            assert shown[f"{o.id}.{field}"] == getattr(o, field)
    assert all(n.source for n in plan.numbers)


def test_an_hour_later_changes_nothing(sesame, agents):
    """Gap 3: tiny changes must not make new plans."""
    orch, events = sesame
    orch.handle(events[0])
    start = orch.shipment.new_arrival
    for n in range(1, 11):
        out = orch.handle(arrival_event(n, start + timedelta(hours=n % 2)))
        assert out.status == "no_change"
    assert orch.plan.version == 1
    assert [c[0] for c in agents.calls].count("decision") == 1


@pytest.mark.parametrize("freight, option", [(24400, "rebook"), (24600, "air_bridge")])
def test_only_changes_option_if_it_saves_enough(agents, approvals, freight, option):
    """Gap 3: air costs $24,000. The current option stays unless air saves at least $500."""
    first = sim.sesame().events[0]
    orch = Orchestrator(agents, approvals, "s", sim.shipment(rebook_freight_usd=6500))
    assert orch.handle(first).plan.option.id == "rebook"
    dearer = Event(id="E2", sender="carrier_system", text="Price change",
                   changes={"rebook_freight_usd": freight - 5000})  # plus $5,000 of shortage
    assert orch.handle(dearer).plan.option.id == option


def test_endless_replanning_stops_and_asks_a_human(sesame, agents, approvals):
    """Gap 4."""
    orch, _ = sesame
    outs = [orch.handle(arrival_event(n, sim.PLANNED + timedelta(days=10 + n))) for n in range(20)]
    assert [o.status for o in outs[:5]] == ["new_plan"] * 4 + ["needs_human"]
    assert all(o.status == "needs_human" for o in outs[4:])
    assert len(agents.calls) == 16  # four plans, then no more AI calls
    action = approvals.latest_plan("sesame")["actions"][0]
    with pytest.raises(Refused, match="on_hold"):
        approvals.approve(action["id"], "mona", 4, 1)


def test_nobody_can_approve_while_a_new_plan_is_being_made(sesame, agents, approvals):
    orch, events = sesame
    orch.handle(events[0])
    seen = []

    def slow_signal(event, shipment, real=agents.signal):
        with pytest.raises(Refused) as e:
            approvals.approve("sesame-v1-booking", "mona", 1, 1)
        seen.append(e.value.code)
        return real(event, shipment)

    agents.signal = slow_signal
    orch.handle(events[1])
    assert seen == ["on_hold"]


def test_missing_date_asks_a_human(agents, approvals):
    orch = Orchestrator(agents, approvals, "s", sim.shipment())
    out = orch.handle(Event(id="E1", sender="carrier_system", text="No date",
                            changes={"new_arrival": None}))
    assert (out.status, out.detail) == ("needs_human", "severity_unknown")


def test_agent_failure_asks_a_human(sesame, agents):
    def broken(*a):
        raise AgentFailed("refused")
    orch, events = sesame
    agents.severity = broken
    out = orch.handle(events[0])
    assert out.status == "needs_human" and "refused" in out.detail


def test_made_up_option_asks_a_human(sesame, agents):
    orch, events = sesame
    orch.handle(events[0])
    agents.decision = lambda *a: DecisionResult(option_id="rebook", reason="?")
    out = orch.handle(events[1])  # that sailing was just cancelled
    assert out.status == "needs_human" and "option_not_available" in out.detail


def test_supplier_email_is_noted_but_changes_nothing(sesame, approvals):
    orch, events = sesame
    orch.handle(events[0])
    out = orch.handle(Event(id="X", sender="supplier_email", text="All fine, arriving tomorrow",
                            changes={"new_arrival": sim.PLANNED}))
    assert out.status == "no_change" and orch.facts.delay_days == 26
    assert approvals.ledger()[-1]["event"] == "note"


@pytest.mark.parametrize("step", range(4))
@pytest.mark.parametrize("agent", ["signal", "severity", "decision", "remediation"])
def test_any_agent_can_fail_at_any_step(sesame, agents, approvals, agent, step):
    """Whichever agent fails, and whenever: stop, ask a human, and block the old plan."""
    orch, events = sesame
    for e in events[:step]:
        orch.handle(e)

    def broken(*a):
        raise AgentFailed("no answer")
    setattr(agents, agent, broken)
    out = orch.handle(events[step])
    assert out.status == "needs_human"
    assert (orch.plan.version if orch.plan else 0) == step  # no half-made plan
    if step:
        for a in approvals.latest_plan("sesame")["actions"]:
            with pytest.raises(Refused, match="on_hold"):
                approvals.approve(a["id"], "mona", step, 1)


@pytest.mark.parametrize("name", sim.SCENARIOS)
def test_every_scenario_with_stand_in_agents(agents, approvals, name):
    from lexlabs.run import scenario_result
    scenario = sim.SCENARIOS[name]()
    orch = Orchestrator(agents, approvals, name, scenario.shipment)
    assert scenario_result([orch.handle(e) for e in scenario.events]) == scenario.expected


def test_agents_are_told_about_the_live_booking(sesame, agents, approvals):
    orch, events = sesame
    orch.handle(events[0])
    approvals.approve("sesame-v1-booking", "mona", 1, 1)
    seen, real = [], agents.remediation
    agents.remediation = lambda *a: seen.append(a[-1].booking) or real(*a)
    orch.handle(events[1])
    assert seen[0].details == "sailing arriving 2026-03-22"


@pytest.mark.parametrize("messages", [
    [], [Message(to="forwarder", text=" ")],
    [Message(to="forwarder", text="a"), Message(to="forwarder", text="b")]])
def test_missing_or_repeated_drafts_ask_a_human(sesame, agents, messages):
    """The real model once wrote no messages at all, so this must not pass silently."""
    orch, events = sesame
    agents.remediation = lambda *a: DraftResult(messages=messages)
    out = orch.handle(events[0])
    assert (out.status, out.detail) == ("needs_human", "bad_drafts")
