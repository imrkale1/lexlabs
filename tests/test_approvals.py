"""Gaps 1, 2, 5 and 8: who can approve what, once, and only on the latest plan."""
import sqlite3
import subprocess
import sys
import threading

import pytest

from lexlabs import ROOT, RULES
from lexlabs import simulator as sim
from lexlabs.approvals import Approvals, Refused
from lexlabs.orchestrator import Orchestrator

MESSAGE, BOOKING = "sesame-v1-message-1", "sesame-v1-booking"


@pytest.fixture
def v1(sesame):
    orch, events = sesame
    orch.handle(events[0])
    return orch


def refused(code, fn, *args):
    with pytest.raises(Refused) as e:
        fn(*args)
    assert e.value.code == code


# --- Gap 1: duplicates ---

def test_double_approve_sends_once(v1, approvals):
    assert approvals.approve(BOOKING, "mona", 1, 1) == "sent"
    assert approvals.approve(BOOKING, "mona", 1, 1) == "already_sent"
    assert len(approvals.outbox()) == 1


def test_many_clicks_at_the_same_moment_send_once(tmp_path, agents):
    path = tmp_path / "a.db"
    scenario = sim.sesame()
    Orchestrator(agents, Approvals(path), "sesame", scenario.shipment).handle(scenario.events[0])
    results, start = [], threading.Barrier(8)

    def click():
        mine = Approvals(path)
        start.wait()
        results.append(mine.approve(BOOKING, "mona", 1, 1))

    threads = [threading.Thread(target=click) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["already_sent"] * 7 + ["sent"]
    assert len(Approvals(path).outbox()) == 1


def test_crash_halfway_then_retry_sends_once(tmp_path, agents):
    path = tmp_path / "a.db"
    scenario = sim.sesame()
    Orchestrator(agents, Approvals(path), "sesame", scenario.shipment).handle(scenario.events[0])
    crash = ("import os, sys; from lexlabs.approvals import Approvals\n"
             "a = Approvals(sys.argv[1]); a._log = lambda *x, **y: os._exit(9)\n"
             f"a.approve('{BOOKING}', 'mona', 1, 1)")
    assert subprocess.run([sys.executable, "-c", crash, str(path)], cwd=ROOT).returncode == 9
    after = Approvals(path)
    assert after.outbox() == []
    assert after.approve(BOOKING, "mona", 1, 1) == "sent"
    assert len(after.outbox()) == 1


def test_a_new_plan_does_not_book_the_same_thing_again(v1, approvals):
    approvals.approve(BOOKING, "mona", 1, 1)
    v1.handle(sim.Event(id="E2", sender="erp_system", text="Stock count",
                        changes={"stock_kg": 8500}))
    assert v1.plan.version == 2 and v1.plan.option.id == "rebook"
    assert [a.kind for a in v1.plan.actions] == ["send_message"]
    assert len(approvals.outbox()) == 1


# --- Gap 2: old plans ---

def test_old_plan_cannot_be_approved(v1, approvals):
    v1.handle(sim.sesame().events[1])
    refused("old_plan", approvals.approve, BOOKING, "mona", 1, 1)
    refused("old_plan", approvals.approve, BOOKING, "mona", 2, 1)  # claiming the new version
    refused("old_plan", approvals.edit, MESSAGE, "mona", 1, 1, "x", "y")
    assert approvals.outbox() == []
    assert approvals.latest_plan("sesame")["plan"].version == 2


def test_versions_must_go_up_by_one(v1, approvals):
    with pytest.raises(ValueError):
        approvals.publish(v1.plan)


# --- Gap 5: Approve and Edit ---

def test_edit_is_sent_and_logged_with_the_reason(v1, approvals):
    old = approvals.latest_plan("sesame")["actions"]
    old = next(a["text"] for a in old if a["id"] == MESSAGE)
    assert approvals.edit(MESSAGE, "pete", 1, 1, "New words", "Too blunt") == 2
    entry = approvals.ledger()[-1]
    assert (entry["event"], entry["old_value"], entry["new_value"], entry["person"],
            entry["reason"]) == ("edited", old, "New words", "pete", "Too blunt")
    assert entry["time"]
    assert approvals.approve(MESSAGE, "pete", 1, 2) == "sent"
    assert approvals.outbox()[0]["text"] == "New words"


@pytest.mark.parametrize("reason", ["", "   "])
def test_edit_needs_a_reason(v1, approvals, reason):
    refused("reason_needed", approvals.edit, MESSAGE, "pete", 1, 1, "New words", reason)


def test_cannot_approve_text_you_have_not_seen(v1, approvals):
    approvals.edit(MESSAGE, "pete", 1, 1, "New words", "Too blunt")
    refused("text_changed", approvals.approve, MESSAGE, "mona", 1, 1)


def test_cannot_edit_after_sending_or_edit_a_booking(v1, approvals):
    approvals.approve(MESSAGE, "pete", 1, 1)
    refused("already_sent", approvals.edit, MESSAGE, "pete", 1, 1, "New", "Why")
    refused("only_messages_can_be_edited", approvals.edit, BOOKING, "mona", 1, 1, "New", "Why")


def test_log_cannot_be_changed(v1, approvals):
    for sql in ("UPDATE ledger SET person='x'", "DELETE FROM ledger"):
        with pytest.raises(sqlite3.IntegrityError, match="cannot be changed"):
            approvals.db.execute(sql)


# --- Gap 8: every role against every action ---

@pytest.mark.parametrize("person", [*RULES["people"], "stranger"])
@pytest.mark.parametrize("action, kind", [(MESSAGE, "send_message"), (BOOKING, "book_freight")])
def test_every_role_and_action(v1, approvals, person, action, kind):
    allowed = {("pete", "send_message"), ("mona", "send_message"), ("mona", "book_freight")}
    if (person, kind) in allowed:
        assert approvals.approve(action, person, 1, 1) == "sent"
        return
    refused("not_allowed", approvals.approve, action, person, 1, 1)
    refused("not_allowed", approvals.edit, action, person, 1, 1, "New", "Why")
    last = approvals.ledger()[-1]
    assert (last["event"], last["person"], last["reason"]) == ("refused", person, "not_allowed")
    assert approvals.outbox() == []
