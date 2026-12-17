"""Exact answers, worked out by normal code. The AI never does this maths."""
from datetime import datetime

from . import RULES
from .models import Booking, Event, Facts, Number, Option, Shipment

COSTS = RULES["costs"]


def delay_days(planned: datetime, new: datetime | None) -> int | None:
    """Whole days late. None if the new arrival is unknown; early counts as 0."""
    return None if new is None else max(0, (new - planned).days)


def days_of_cover(stock_kg: int, daily_use_kg: int) -> int:
    """Whole days until the stock runs out."""
    if daily_use_kg <= 0:
        raise ValueError("daily use must be more than zero")
    return stock_kg // daily_use_kg


def is_booked(option: Option, booking: Booking | None) -> bool:
    return booking is not None and (option.id, option.details) == (booking.option_id,
                                                                   booking.details)


def _sailing(s: Shipment) -> str:
    return f"sailing arriving {s.rebook_arrival.date()}"


def cancel_fee(s: Shipment) -> int:
    """What it costs to drop the live booking. Free if the carrier cancelled that sailing."""
    b = s.booking
    if b is None:
        return 0
    if b.option_id == "rebook" and (s.rebook_arrival is None or _sailing(s) != b.details):
        return 0
    return b.freight_usd * COSTS["cancel_fee_percent"] // 100


def options(s: Shipment) -> list[Option]:
    stock = days_of_cover(s.stock_kg, s.daily_use_kg)

    def option(id, details, arrives_in_days, freight_usd, kg_moved=0) -> Option:
        shortage = max(0, arrives_in_days - stock)
        o = Option(id=id, details=details, kg_moved=kg_moved, arrives_in_days=arrives_in_days,
                   shortage_days=shortage, freight_usd=freight_usd, cancel_fee_usd=0, total_usd=0)
        fee = 0 if is_booked(o, s.booking) else cancel_fee(s)
        total = freight_usd + shortage * COSTS["shortage_per_day_usd"] + fee
        return o.model_copy(update={"cancel_fee_usd": fee, "total_usd": total})

    def cover(id, kg) -> Option:
        """Bring in enough goods to cover the shortage, by air or from another site."""
        air = id == "air_bridge"
        days = COSTS["air_days"] if air else COSTS["stock_move_days"]
        rate = COSTS["air_per_kg_usd"] if air else COSTS["stock_move_per_kg_usd"]
        where = "by air" if air else "from another site"
        choices = [option(id, f"{kg} kg {where}", days, kg * rate, kg)]
        b = s.booking
        if b and b.option_id == id and b.kg_moved >= kg:
            # What is already booked is enough. Keeping it can beat booking a smaller load.
            choices.insert(0, option(id, b.details, days, b.freight_usd, b.kg_moved))
        return min(choices, key=lambda o: o.total_usd)

    found = []
    if s.new_arrival is not None:
        wait = option("wait", "", (s.new_arrival.date() - s.now.date()).days, 0)
        found.append(wait)
        if wait.shortage_days:
            kg = wait.shortage_days * s.daily_use_kg
            found.append(cover("air_bridge", kg))
            booked = s.booking.kg_moved if s.booking and s.booking.option_id == "stock_move" else 0
            if max(s.other_site_stock_kg, booked) >= kg:
                found.append(cover("stock_move", kg))
    if s.rebook_arrival is not None:
        found.append(option("rebook", _sailing(s), (s.rebook_arrival.date() - s.now.date()).days,
                            s.rebook_freight_usd))
    return found


def facts(s: Shipment) -> Facts:
    stock = days_of_cover(s.stock_kg, s.daily_use_kg)
    runs_out = None
    if s.new_arrival is not None:
        runs_out = stock < (s.new_arrival.date() - s.now.date()).days
    return Facts(delay_days=delay_days(s.planned_arrival, s.new_arrival), days_of_cover=stock,
                 stock_runs_out_before_arrival=runs_out, options=options(s))


def numbers(s: Shipment, f: Facts, priced: list[Option]) -> list[Number]:
    """Every number a plan shows, each with the tool and inputs it came from."""
    per_day = COSTS["shortage_per_day_usd"]
    found = [
        Number(name="delay_days", value=f.delay_days,
               source=f"delay_days: whole days from {s.planned_arrival:%Y-%m-%d %H:%M} to "
                      f"{s.new_arrival:%Y-%m-%d %H:%M}"),
        Number(name="days_of_cover", value=f.days_of_cover,
               source=f"days_of_cover: {s.stock_kg} kg in stock / {s.daily_use_kg} kg used a day"),
    ]
    for o in priced:
        freight = o.details or "no new freight"
        for name, value, source in [
            ("arrives_in_days", o.arrives_in_days, f"days from {s.now:%Y-%m-%d} to arrival"),
            ("shortage_days", o.shortage_days,
             f"{o.arrives_in_days} days to arrival - {f.days_of_cover} days of cover, at least 0"),
            ("freight_usd", o.freight_usd, freight),
            ("cancel_fee_usd", o.cancel_fee_usd,
             f"{COSTS['cancel_fee_percent']}% of the live booking, free if the carrier cancelled it"),
            ("total_usd", o.total_usd, f"{o.freight_usd} freight + {o.shortage_days} days short x "
                                       f"{per_day} + {o.cancel_fee_usd} cancel fee")]:
            found.append(Number(name=f"{o.id}.{name}", value=value, source=f"options: {source}"))
    return found


def apply_event(s: Shipment, e: Event) -> Shipment:
    """Use an event's changes, but never those from an untrusted sender."""
    if not e.trusted or not e.changes:
        return s
    return Shipment.model_validate({**s.model_dump(), **e.changes})
