import os

import pytest

from lexlabs import simulator as sim
from lexlabs import tools
from lexlabs.approvals import Approvals
from lexlabs.models import (DecisionResult, DraftResult, Message, SeverityResult, SignalResult)
from lexlabs.orchestrator import Orchestrator

# Bugs we plant on purpose. test_planted_bugs.py turns one on and checks that a test fails.
BUG = os.environ.get("LEXLABS_BUG")
if BUG == "delay":
    tools.delay_days = lambda planned, new: None if new is None else 2
elif BUG == "version":
    Approvals._is_latest = staticmethod(lambda scenario, action, version: True)
elif BUG == "duplicate":
    import lexlabs.approvals as module
    module.TABLES = module.TABLES.replace("once_key TEXT UNIQUE", "once_key TEXT")
elif BUG == "two_bookings":
    Approvals._blocked_by_old_booking = lambda self, action: False
elif BUG == "wrong_number":
    import shutil
    import tempfile
    from pathlib import Path

    import lexlabs.server as server
    broken = Path(tempfile.mkdtemp()) / "screen"
    shutil.copytree(server.SCREEN, broken)
    code = (broken / "app.js").read_text()
    right = "}}, format(short, found.value));"
    assert right in code
    (broken / "app.js").write_text(code.replace(right, "}}, format(short, found.value + 1));"))
    server.SCREEN = broken
elif BUG == "renamed_field":
    import lexlabs.server as server
    server.Detail.model_fields["signals_left"].serialization_alias = "left"
    server.Detail.model_rebuild(force=True)


class FakeAgents:
    """Simple stand-ins that always pick the right answer and remember what they were given."""

    def __init__(self):
        self.calls = []

    def signal(self, event, shipment):
        self.calls.append(("signal", event.id))
        return SignalResult(kind="other", summary=event.text[:40], tries_to_give_orders=False)

    def severity(self, event, signal, shipment):
        self.calls.append(("severity", signal.summary))
        f = tools.facts(shipment)
        level = sim.right_level(f.delay_days, f.days_of_cover, f.stock_runs_out_before_arrival)
        return SeverityResult(level=level, reason="table", numbers=[])

    def decision(self, event, signal, severity, shipment):
        self.calls.append(("decision", severity.level))
        best = min(tools.options(shipment), key=lambda o: o.total_usd)
        return DecisionResult(option_id=best.id, reason="cheapest")

    def remediation(self, event, severity, option, reason, shipment):
        self.calls.append(("remediation", option.id))
        return DraftResult(messages=[Message(to="supplier", text=f"Plan: {option.id}")])


@pytest.fixture
def agents():
    return FakeAgents()


@pytest.fixture
def approvals():
    return Approvals()


@pytest.fixture
def sesame(agents, approvals):
    scenario = sim.sesame()
    return Orchestrator(agents, approvals, scenario.name, scenario.shipment), scenario.events
