"""Runs the four agents in order and makes a new plan when the facts change."""
from dataclasses import dataclass

from . import RULES, tools
from .approvals import Approvals
from .models import Action, Booking, Event, Option, Plan, Shipment


class AgentFailed(Exception):
    """An agent gave no usable answer, or went over a limit."""


@dataclass
class Outcome:
    status: str  # new_plan, no_change or needs_human
    plan: Plan | None
    detail: str = ""


def steady_choice(current: str | None, picked: Option, options: list[Option]) -> Option:
    """Stay with the current option unless the new one saves enough to be worth it."""
    now = next((o for o in options if o.id == current), None)
    if now and now.total_usd - picked.total_usd < RULES["planning"]["switch_margin_usd"]:
        return now
    return picked


class Orchestrator:
    def __init__(self, agents, approvals: Approvals, scenario: str, shipment: Shipment):
        self.agents, self.approvals = agents, approvals
        self.scenario, self.shipment = scenario, shipment
        self.facts = tools.facts(shipment)
        self.plan: Plan | None = None
        self.stopped = ""
        self.working = ""  # which agent is busy right now, shown on the screen
        self.version_limit = RULES["planning"]["max_versions"]
        self.signals: list[dict] = []  # every signal so far, and what became of it

    def stop(self, why: str) -> Outcome:
        """Used when something outside the agents breaks."""
        return self._ask_human(why)

    def restart(self) -> Outcome:
        """A person looked at it. Plan again from the last signal, with fresh limits."""
        self.stopped = ""
        self.version_limit = (self.plan.version if self.plan else 0) + \
            RULES["planning"]["max_versions"]
        return self.handle(self.last_event, restarting=True)

    def _ask_human(self, why: str) -> Outcome:
        # The hold matters: the last plan is out of date, so nobody may approve it.
        self.stopped = why
        self.approvals.hold(self.scenario, why)
        return Outcome("needs_human", self.plan, why)

    def handle(self, event: Event, restarting=False) -> Outcome:
        if not restarting:
            self.signals.append({"event": event, "flagged": False, "result": "working"})
        # While stopped, keep the facts up to date but plan nothing.
        if self.stopped:
            self.shipment = tools.apply_event(self.shipment, event)
            self.facts = tools.facts(self.shipment.model_copy(update={"booking": None}))
            self.last_event = event
            self.signals[-1]["result"] = "waiting_for_human"
            return Outcome("needs_human", self.plan, self.stopped)
        self.last_event = event
        try:
            out = self._handle(event, restarting)
            self.signals[-1]["result"] = out.status
            return out
        finally:
            self.working = ""

    def _handle(self, event: Event, restarting: bool) -> Outcome:
        self.shipment = tools.apply_event(self.shipment, event)
        # Only news about the shipment counts as a change. Approving a booking does not.
        new_facts = tools.facts(self.shipment.model_copy(update={"booking": None}))
        changed = restarting or new_facts != self.facts
        self.facts = new_facts
        if changed:
            # Block approvals before the agents start, since they take a while.
            self.approvals.hold(self.scenario, "replanning")
            # Read the live booking after the hold, so it can't change while we plan.
            self.shipment = self.shipment.model_copy(
                update={"booking": self.approvals.active_booking(self.scenario)})
            if self.plan and self.plan.version >= self.version_limit:
                return self._ask_human("too_many_versions")
        try:
            # Re-planning shows progress; a signal that changes nothing leaves the board alone.
            self.working = "signal" if changed else ""
            signal = self.agents.signal(event, self.shipment)
            self.signals[-1]["flagged"] = signal.tries_to_give_orders
            if not event.trusted:
                self.approvals.note(self.scenario, f"Unconfirmed, from {event.sender}: "
                                                f"{signal.summary}")
            if not changed:
                return Outcome("no_change", self.plan, signal.summary)
            return self._replan(event, signal)
        except AgentFailed as e:
            return self._ask_human(f"agent_failed: {e}")

    def _replan(self, event: Event, signal) -> Outcome:
        self.working = "severity"
        severity = self.agents.severity(event, signal, self.shipment)
        if severity.level == "unknown" or self.facts.delay_days is None:
            return self._ask_human("severity_unknown")
        self.working = "decision"
        decision = self.agents.decision(event, signal, severity, self.shipment)
        options = tools.options(self.shipment)  # with the cost of dropping any live booking
        picked = next((o for o in options if o.id == decision.option_id), None)
        if picked is None:
            return self._ask_human(f"option_not_available: {decision.option_id}")
        current = self.plan.option.id if self.plan else None
        chosen = steady_choice(current, picked, options)
        reason = decision.reason
        if chosen.id != picked.id:
            reason = (f"Kept {chosen.id}: changing to {picked.id} would save only "
                      f"${chosen.total_usd - picked.total_usd}.")
        self.working = "remediation"
        drafts = self.agents.remediation(event, severity, chosen, reason, self.shipment)
        to = [m.to for m in drafts.messages]
        if not to or len(set(to)) != len(to) or not all(m.text.strip() for m in drafts.messages):
            return self._ask_human("bad_drafts")
        version = self.plan.version + 1 if self.plan else 1
        plan = Plan(scenario=self.scenario, version=version, event_id=event.id,
                    level=severity.level, severity_reason=severity.reason, option=chosen,
                    options=options, decision_reason=reason,
                    numbers=tools.numbers(self.shipment, self.facts, options),
                    actions=self._actions(version, chosen, drafts))
        self.approvals.publish(plan)
        self.plan = plan
        return Outcome("new_plan", plan)

    def _actions(self, version: int, chosen: Option, drafts) -> list[Action]:
        """Messages come from the agent. The booking is exact, so code writes it."""
        found = []
        for i, m in enumerate(drafts.messages, 1):
            id = f"{self.scenario}-v{version}-message-{i}"
            found.append(Action(id=id, kind="send_message", to=m.to, text=m.text, cost_usd=0,
                                once_key=id))
        live = self.shipment.booking
        if tools.is_booked(chosen, live):
            return found  # already booked, so there is nothing more to do
        if live:
            found.append(Action(
                id=f"{self.scenario}-v{version}-cancel", kind="cancel_booking", to="forwarder",
                text=f"Cancel the {live.details} for shipment {self.shipment.id}",
                cost_usd=chosen.cancel_fee_usd, once_key=f"cancel-{live.once_key}", booking=live))
        if chosen.id != "wait":
            # No plan version in the key, so two versions can't book the same thing twice. The
            # count lets the same thing be booked again after it was cancelled.
            key = (f"{self.scenario}-booking-{chosen.details}"
                   f"-{self.approvals.times_cancelled(self.scenario) + bool(live)}")
            found.append(Action(
                id=f"{self.scenario}-v{version}-booking", kind="book_freight", to="forwarder",
                text=f"Book the {chosen.details} for shipment {self.shipment.id}",
                cost_usd=chosen.freight_usd, once_key=key,
                booking=Booking(option_id=chosen.id, details=chosen.details, kg_moved=chosen.kg_moved,
                                freight_usd=chosen.freight_usd, once_key=key)))
        return found
