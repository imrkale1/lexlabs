"""Approve and Edit. This is the only code that can put anything in the outbox.

The outbox is just a local table: nothing real is ever sent or booked.
"""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from . import RULES
from .models import Booking, Plan

TABLES = """
CREATE TABLE IF NOT EXISTS scenarios (scenario TEXT PRIMARY KEY, latest INTEGER NOT NULL, hold TEXT);
CREATE TABLE IF NOT EXISTS plans (scenario TEXT, version INTEGER, body TEXT NOT NULL,
    PRIMARY KEY (scenario, version));
CREATE TABLE IF NOT EXISTS actions (id TEXT PRIMARY KEY, scenario TEXT NOT NULL,
    version INTEGER NOT NULL, kind TEXT NOT NULL, recipient TEXT NOT NULL, text TEXT NOT NULL,
    cost_usd INTEGER NOT NULL, once_key TEXT NOT NULL,
    booking TEXT, revision INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS outbox (once_key TEXT UNIQUE NOT NULL, scenario TEXT NOT NULL, action_id TEXT NOT NULL,
    kind TEXT NOT NULL, recipient TEXT NOT NULL, text TEXT NOT NULL, cost_usd INTEGER NOT NULL,
    booking TEXT);
CREATE TABLE IF NOT EXISTS ledger (id INTEGER PRIMARY KEY, time TEXT NOT NULL, scenario TEXT,
    version INTEGER, action_id TEXT, person TEXT NOT NULL, event TEXT NOT NULL,
    old_value TEXT, new_value TEXT, reason TEXT);
CREATE TRIGGER IF NOT EXISTS ledger_no_update BEFORE UPDATE ON ledger
    BEGIN SELECT RAISE(ABORT, 'the ledger cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS ledger_no_delete BEFORE DELETE ON ledger
    BEGIN SELECT RAISE(ABORT, 'the ledger cannot be changed'); END;
"""


class Refused(Exception):
    """The request was not allowed. `code` says why."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Approvals:
    def __init__(self, path=":memory:"):
        # Threads: only one thing at a time ever uses one Approvals object (see server.py).
        self.db = sqlite3.connect(path, isolation_level=None, timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(TABLES)

    @contextmanager
    def _all_or_nothing(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def _log(self, person, event, scenario=None, version=None, action_id=None,
             old=None, new=None, reason=None):
        self.db.execute(
            "INSERT INTO ledger (time, scenario, version, action_id, person, event, old_value,"
            " new_value, reason) VALUES (?,?,?,?,?,?,?,?,?)",
            (datetime.now(timezone.utc).isoformat(), scenario, version, action_id, person, event,
             old, new, reason))

    # --- Used by the orchestrator ---------------------------------------

    def publish(self, plan: Plan) -> None:
        """Make this the latest plan. Versions must go up by exactly one."""
        with self._all_or_nothing():
            row = self.db.execute("SELECT latest FROM scenarios WHERE scenario=?",
                                  (plan.scenario,)).fetchone()
            if plan.version != (row["latest"] if row else 0) + 1:
                raise ValueError("plan versions must go up by one")
            self.db.execute("INSERT INTO scenarios VALUES (?,?,NULL) ON CONFLICT(scenario)"
                            " DO UPDATE SET latest=excluded.latest, hold=NULL",
                            (plan.scenario, plan.version))
            self.db.execute("INSERT INTO plans VALUES (?,?,?)",
                            (plan.scenario, plan.version, plan.model_dump_json()))
            for a in plan.actions:
                self.db.execute(
                    "INSERT INTO actions (id, scenario, version, kind, recipient, text, cost_usd,"
                    " once_key, booking) VALUES (?,?,?,?,?,?,?,?,?)",
                    (a.id, plan.scenario, plan.version, a.kind, a.to, a.text, a.cost_usd, a.once_key,
                     a.booking.model_dump_json() if a.booking else None))
            self._log("system", "plan_published", plan.scenario, plan.version)

    def hold(self, scenario: str, reason: str) -> None:
        """Stop all approvals until a newer plan is published."""
        with self._all_or_nothing():
            self.db.execute("INSERT INTO scenarios VALUES (?,0,?) ON CONFLICT(scenario)"
                            " DO UPDATE SET hold=excluded.hold", (scenario, reason))
            self._log("system", "on_hold", scenario, reason=reason)

    def note(self, scenario: str, text: str) -> None:
        with self._all_or_nothing():
            self._log("system", "note", scenario, new=text)

    def active_booking(self, scenario: str) -> Booking | None:
        """The booking that is live now: approved, and not cancelled since."""
        row = self.db.execute(
            "SELECT booking FROM outbox b WHERE scenario=? AND kind='book_freight' AND NOT EXISTS"
            " (SELECT 1 FROM outbox c WHERE c.once_key='cancel-' || b.once_key)"
            " ORDER BY rowid DESC", (scenario,)).fetchone()
        return Booking.model_validate_json(row["booking"]) if row else None

    def times_cancelled(self, scenario: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM outbox WHERE scenario=? AND"
                               " kind='cancel_booking'", (scenario,)).fetchone()[0]

    # --- Used by people --------------------------------------------------

    def latest_plan(self, scenario: str) -> dict:
        """The newest plan, its actions as they read now, and any hold, all from one moment."""
        self.db.execute("BEGIN")
        try:
            row = self.db.execute("SELECT * FROM scenarios WHERE scenario=?",
                                  (scenario,)).fetchone()
            latest = row["latest"] if row else 0
            plan = self.db.execute("SELECT body FROM plans WHERE scenario=? AND version=?",
                                   (scenario, latest)).fetchone()
            actions = self.db.execute(
                "SELECT a.*, o.once_key IS NOT NULL AS sent FROM actions a LEFT JOIN outbox o"
                " ON o.once_key=a.once_key WHERE a.scenario=? AND a.version=? ORDER BY a.rowid",
                (scenario, latest)).fetchall()
        finally:
            self.db.execute("COMMIT")
        return {"plan": Plan.model_validate_json(plan["body"]) if plan else None,
                "hold": row["hold"] if row else None, "actions": [dict(a) for a in actions]}

    def check_role(self, person: str, permission: str, scenario: str, reason: str) -> None:
        """For requests that are not about one draft. Both answers go in the ledger."""
        allowed = permission in RULES["roles"].get(RULES["people"].get(person), [])
        code = None if allowed else "not_allowed"
        if allowed and not reason.strip():
            code = "reason_needed"
        with self._all_or_nothing():
            self._log(person, "refused" if code else permission, scenario, reason=code or reason)
        if code:
            raise Refused(code)

    def _refusal(self, action, person: str, version: int, revision: int) -> str | None:
        if action is None:
            return "no_such_action"
        # The role is looked up here. The caller can't just claim one.
        if action["kind"] not in RULES["roles"].get(RULES["people"].get(person), []):
            return "not_allowed"
        scenario = self.db.execute("SELECT * FROM scenarios WHERE scenario=?",
                                (action["scenario"],)).fetchone()
        if not self._is_latest(scenario, action, version):
            return "old_plan"
        if scenario["hold"]:
            return "on_hold"
        if revision != action["revision"]:
            return "text_changed"
        if action["kind"] == "book_freight" and self._blocked_by_old_booking(action):
            return "cancel_old_booking_first"
        return None

    def _blocked_by_old_booking(self, action) -> bool:
        live = self.active_booking(action["scenario"])
        return live is not None and live.once_key != action["once_key"]

    @staticmethod
    def _is_latest(scenario, action, version: int) -> bool:
        return version == action["version"] == scenario["latest"]

    def _refuse(self, code, person, action_id, action, version):
        with self._all_or_nothing():
            self._log(person, "refused", action["scenario"] if action else None, version, action_id,
                      reason=code)
        raise Refused(code)

    def approve(self, action_id: str, person: str, version: int, revision: int) -> str:
        """Approve one action. Says 'sent', or 'already_sent' if it went out before."""
        with self._all_or_nothing():
            action = self.db.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
            code = self._refusal(action, person, version, revision)
            if code is None:
                # The UNIQUE key on once_key is what makes a second row impossible.
                added = self.db.execute(
                    "INSERT OR IGNORE INTO outbox VALUES (?,?,?,?,?,?,?,?)",
                    (action["once_key"], action["scenario"], action_id, action["kind"], action["recipient"],
                     action["text"], action["cost_usd"], action["booking"])).rowcount
                self._log(person, "approved" if added else "approved_again", action["scenario"],
                          version, action_id, new=action["text"])
        if code:
            self._refuse(code, person, action_id, action, version)
        return "sent" if added else "already_sent"

    def edit(self, action_id: str, person: str, version: int, revision: int, new_text: str,
             reason: str) -> int:
        """Change a message before it goes out. Needs a reason. Returns the new revision."""
        with self._all_or_nothing():
            action = self.db.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
            code = self._refusal(action, person, version, revision)
            if code is None:
                if action["kind"] != "send_message":
                    code = "only_messages_can_be_edited"
                elif not reason.strip():
                    code = "reason_needed"
                elif not new_text.strip():
                    code = "text_needed"
                elif self.db.execute("SELECT 1 FROM outbox WHERE once_key=?",
                                     (action["once_key"],)).fetchone():
                    code = "already_sent"
            if code is None:
                self.db.execute("UPDATE actions SET text=?, revision=revision+1 WHERE id=?",
                                (new_text, action_id))
                self._log(person, "edited", action["scenario"], version, action_id,
                          old=action["text"], new=new_text, reason=reason)
        if code:
            self._refuse(code, person, action_id, action, version)
        return revision + 1

    def outbox(self) -> list:
        """Everything that has gone out."""
        return [dict(r) for r in self.db.execute("SELECT * FROM outbox")]

    def ledger(self) -> list:
        """Every decision and refusal, oldest first."""
        return [dict(r) for r in self.db.execute("SELECT * FROM ledger ORDER BY id")]
