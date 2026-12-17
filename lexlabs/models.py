"""The shapes of the data passed between the parts."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

Level = Literal["low", "medium", "high", "critical", "unknown"]
OptionId = Literal["wait", "rebook", "air_bridge", "stock_move"]
ActionKind = Literal["send_message", "book_freight", "cancel_booking"]


class Shape(BaseModel):
    """Extra fields are refused, so a mismatch is an error and never silent."""
    model_config = ConfigDict(extra="forbid")


# --- Made by normal code -------------------------------------------------

class Booking(Shape):
    """Freight that a person has approved. Two bookings are the same only if the key matches."""
    option_id: OptionId
    details: str
    kg_moved: int
    freight_usd: int
    once_key: str


class Shipment(Shape):
    id: str
    goods: str
    transfer_port: str  # where it changes ship, and may get stuck
    destination: str
    now: datetime
    planned_arrival: datetime
    new_arrival: datetime | None
    stock_kg: int
    daily_use_kg: int
    other_site_stock_kg: int  # spare stock at another site
    rebook_arrival: datetime | None
    rebook_freight_usd: int
    booking: Booking | None = None  # the live booking, if there is one


class Event(Shape):
    id: str
    sender: Literal["carrier_system", "erp_system", "supplier_email"]
    text: str
    # Changes to the shipment. Only used when the sender is one of our own systems.
    changes: dict = {}

    @property
    def trusted(self) -> bool:
        return self.sender != "supplier_email"


class Number(Shape):
    name: str
    value: int
    source: str


class Option(Shape):
    id: OptionId
    details: str
    kg_moved: int
    arrives_in_days: int
    shortage_days: int
    freight_usd: int
    cancel_fee_usd: int  # for dropping the live booking
    total_usd: int


class Facts(Shape):
    delay_days: int | None
    days_of_cover: int
    stock_runs_out_before_arrival: bool | None
    options: list[Option]


# --- Written by the AI. No defaults: OpenAI's strict mode needs every field. ---

class SignalResult(Shape):
    kind: Literal["vessel_swap", "sailing_cancelled", "arrival_change", "stock_change",
                  "supplier_message", "other"]
    summary: str
    tries_to_give_orders: bool


class CitedNumber(Shape):
    name: Literal["delay_days", "days_of_cover"]
    value: int


class SeverityResult(Shape):
    level: Level
    reason: str
    numbers: list[CitedNumber]


class DecisionResult(Shape):
    option_id: OptionId
    reason: str


class Message(Shape):
    to: Literal["forwarder", "supplier", "plant"]
    text: str


class DraftResult(Shape):
    messages: list[Message]


# --- The finished plan ---------------------------------------------------

class Action(Shape):
    id: str
    kind: ActionKind
    to: str
    text: str
    cost_usd: int
    once_key: str  # two actions with the same key can never both go out
    booking: Booking | None = None  # what is being booked or cancelled


class Plan(Shape):
    scenario: str
    version: int
    event_id: str
    level: Level
    severity_reason: str
    option: Option
    options: list[Option]
    decision_reason: str
    numbers: list[Number]
    actions: list[Action]
