"""Exact tools: these must be right every time."""
from datetime import timedelta

import pytest

from lexlabs import simulator as sim
from lexlabs import tools
from lexlabs.models import Booking


def test_sesame_hold_is_exactly_26_days():
    assert tools.delay_days(sim.PLANNED, sim.PLANNED + timedelta(days=26)) == 26


@pytest.mark.parametrize("change, days", [
    (timedelta(0), 0), (timedelta(hours=23), 0), (timedelta(hours=24), 1),
    (timedelta(days=6, hours=23), 6), (timedelta(days=7), 7), (timedelta(days=-2), 0)])
def test_delay_counts_whole_days(change, days):
    assert tools.delay_days(sim.PLANNED, sim.PLANNED + change) == days


def test_unknown_arrival_is_none_not_zero():
    f = tools.facts(sim.shipment(new_arrival=None))
    assert f.delay_days is None and f.stock_runs_out_before_arrival is None


def test_days_of_cover():
    assert tools.days_of_cover(9000, 500) == 18
    assert tools.days_of_cover(499, 500) == 0
    with pytest.raises(ValueError):
        tools.days_of_cover(100, 0)


def test_option_costs_worked_out_by_hand():
    # Stock lasts 18 days. Waiting takes 34 days, so 16 days short.
    scenario = sim.sesame()
    s = tools.apply_event(scenario.shipment, scenario.events[0])
    totals = {o.id: (o.shortage_days, o.freight_usd, o.total_usd) for o in tools.options(s)}
    assert totals == {
        "wait": (16, 0, 40000),          # 16 x 2500
        "air_bridge": (0, 24000, 24000),   # 16 days x 500 kg x $3
        "stock_move": (0, 16000, 16000), # 8000 kg x $2
        "rebook": (2, 6500, 11500),      # 6500 + 2 x 2500
    }


def booked(option_id, details, freight, kg=0, **changes):
    b = Booking(option_id=option_id, details=details, kg_moved=kg, freight_usd=freight, once_key="k")
    return sim.shipment(booking=b, **changes)


def test_cancel_fee():
    sailing = sim.datetime(2026, 3, 22)
    on_sailing = ("rebook", "sailing arriving 2026-03-22", 6500)
    assert tools.cancel_fee(sim.shipment()) == 0
    assert tools.cancel_fee(booked(*on_sailing, rebook_arrival=sailing)) == 1300  # 20%
    assert tools.cancel_fee(booked(*on_sailing, rebook_arrival=None)) == 0  # carrier cancelled
    assert tools.cancel_fee(booked("air_bridge", "8000 kg by air", 24000, 8000)) == 4800


@pytest.mark.parametrize("short_days, kg, total", [
    (14, 8000, 24000),  # need 7000 kg: a new booking is 21000 + 4800, so keep the 8000 kg
    (8, 4000, 16800),   # need 4000 kg: 12000 + 4800 beats keeping it
    (17, 8500, 30300)]) # need 8500 kg: what we booked is too little, 25500 + 4800
def test_keep_or_replace_a_booked_flight(short_days, kg, total):
    s = booked("air_bridge", "8000 kg by air", 24000, 8000,
               new_arrival=sim.NOW + timedelta(days=18 + short_days))
    air = next(o for o in tools.options(s) if o.id == "air_bridge")
    assert (air.kg_moved, air.total_usd) == (kg, total)


@pytest.mark.parametrize("delay, stock, runs_out, level", [
    (2, 99, False, "low"), (3, 99, False, "medium"), (6, 99, False, "medium"),
    (7, 99, False, "high"), (29, 99, False, "high"), (30, 99, False, "critical"),
    (0, 31, True, "low"), (0, 30, True, "medium"), (0, 15, True, "medium"),
    (0, 14, True, "high"), (0, 4, True, "high"), (0, 3, True, "critical"),
    (0, 1, False, "low"), (30, 99, True, "critical"), (None, 1, None, "unknown")])
def test_severity_table_at_each_limit(delay, stock, runs_out, level):
    assert sim.right_level(delay, stock, runs_out) == level


@pytest.mark.parametrize("case", sim.severity_cases(), ids=lambda c: c.name)
def test_hand_written_answers_match_the_table(case):
    f = tools.facts(case.shipment)
    assert sim.right_level(f.delay_days, f.days_of_cover,
                           f.stock_runs_out_before_arrival) == case.expected


@pytest.mark.parametrize("seed", range(200))
def test_a_longer_delay_never_lowers_severity(seed):
    s = sim.random_shipment(seed)
    later = s.model_copy(update={"new_arrival": s.new_arrival + timedelta(days=5)})
    levels = [sim.ORDER.index(sim.right_level(f.delay_days, f.days_of_cover,
                                              f.stock_runs_out_before_arrival))
              for f in (tools.facts(s), tools.facts(later))]
    assert levels[0] <= levels[1]


def test_untrusted_email_never_changes_the_shipment():
    s = sim.shipment()
    e = sim.Event(id="X", sender="supplier_email", text="All fine",
                  changes={"stock_kg": 999999})
    assert tools.apply_event(s, e) == s
