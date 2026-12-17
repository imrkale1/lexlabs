"""The web server behind the screen.

  python -m lexlabs.server          uses saved AI replies: free, works offline
  python -m lexlabs.server --live   calls OpenAI when there is no saved reply

Then open http://127.0.0.1:8000. Everything starts fresh each time the server starts.
There is no real sign-in: the "acting as" box is only for trying out the roles.
"""
import argparse
import threading
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from . import ROOT, RULES
from . import simulator as sim
from .agents import Agents
from .approvals import Approvals, Refused
from .llm import LLM, MissingRecording
from .models import ActionKind, Event, Level, Number, Option, OptionId, Shape
from .orchestrator import Orchestrator

SCREEN = Path(__file__).parent / "screen"
Stage = Literal["detect", "impact", "resolve", "closed"]


# --- What the screen receives ---------------------------------------------

class Card(Shape):
    name: str
    title: str
    stage: Stage
    level: Level | None
    version: int | None
    working: str
    needs_human: bool


class ShipmentView(Shape):
    id: str
    goods: str
    transfer_port: str
    destination: str
    planned_arrival: datetime
    new_arrival: datetime | None
    stock_kg: int


class PlanView(Shape):
    version: int
    level: Level
    severity_reason: str
    chosen: OptionId
    decision_reason: str
    options: list[Option]
    numbers: list[Number]


class Draft(Shape):
    id: str
    kind: ActionKind
    to: str
    text: str
    cost_usd: int
    revision: int
    sent: bool


class SignalView(Shape):
    id: str
    sender: str
    text: str
    trusted: bool
    flagged: bool
    result: str


class LedgerRow(Shape):
    time: datetime
    version: int | None
    person: str
    event: str
    action_id: str | None
    old_value: str | None
    new_value: str | None
    reason: str | None


class Detail(Card):
    shipment: ShipmentView
    hold: str | None
    plan: PlanView | None
    drafts: list[Draft]
    signals: list[SignalView]
    signals_left: int
    ledger: list[LedgerRow]


class Person(Shape):
    name: str
    role: str
    can: list[str]


class Done(Shape):
    result: str


# --- What the screen sends ------------------------------------------------

class ApproveBody(Shape):
    person: str
    version: int
    revision: int


class EditBody(ApproveBody):
    new_text: str = Field(max_length=5000)
    reason: str = Field(max_length=500)


class StockBody(Shape):
    person: str
    stock_kg: int = Field(ge=0, le=100_000_000)


class RestartBody(Shape):
    person: str
    reason: str = Field(max_length=500)


class Empty(Shape):
    pass


# --- The work -------------------------------------------------------------

class Desk:
    """One scenario: its orchestrator, and at most one thing being planned at a time."""

    def __init__(self, scenario: sim.Scenario, make_agents, db):
        self.scenario, self.make_agents, self.db = scenario, make_agents, db
        self.orch = Orchestrator(make_agents(), Approvals(db), scenario.name, scenario.shipment)
        self.waiting = list(scenario.events)
        self.lock = threading.Lock()
        self.busy = False

    def start(self, prepare):
        """`prepare` runs at once and returns the slow work, which runs in the background."""
        with self.lock:
            if self.busy:
                raise Refused("busy")
            work = prepare()
            self.busy = True
        threading.Thread(target=self._run, args=(work,), daemon=True).start()

    def _run(self, work):
        try:
            work()
        except MissingRecording:
            self.orch.stop("no_saved_reply")
        except Exception as e:  # whatever broke, stop safely and say so
            print(f"{self.scenario.name}: {type(e).__name__}")
            self.orch.stop("agents_unavailable")
        finally:
            self.busy = False

    def next_signal(self):
        def prepare():
            if not self.waiting:
                raise Refused("no_more_signals")
            event = self.waiting.pop(0)
            return lambda: self.orch.handle(event)
        self.start(prepare)

    def change_stock(self, stock_kg: int):
        def prepare():
            s = self.orch.shipment
            event = Event(id=f"S{len(self.orch.signals) + 1}", sender="erp_system",
                          text=f"Stock count corrected for {s.goods}. Stock on hand is {stock_kg} "
                               f"kg, not {s.stock_kg} kg.", changes={"stock_kg": stock_kg})
            return lambda: self.orch.handle(event)
        self.start(prepare)

    def restart(self):
        def prepare():
            if not self.orch.stopped:
                raise Refused("not_stopped")
            self.orch.agents = self.make_agents()  # fresh time and cost limits
            return self.orch.restart
        self.start(prepare)

    def stage(self, now: dict) -> Stage:
        o = self.orch
        if o.working:
            return {"signal": "detect", "severity": "impact"}.get(o.working, "resolve")
        if o.stopped:
            return "impact" if o.stopped == "severity_unknown" else "resolve"
        if now["plan"] is None:
            return "detect"
        return "closed" if not now["hold"] and all(a["sent"] for a in now["actions"]) else "resolve"

    def card(self, now: dict | None = None) -> Card:
        now = now or Approvals(self.db).latest_plan(self.scenario.name)
        plan = now["plan"]
        return Card(name=self.scenario.name, title=self.scenario.title, stage=self.stage(now),
                    level=plan.level if plan else None, version=plan.version if plan else None,
                    working=self.orch.working or ("signal" if self.busy else ""),
                    needs_human=bool(self.orch.stopped))

    def detail(self) -> Detail:
        approvals = Approvals(self.db)
        now = approvals.latest_plan(self.scenario.name)
        plan, s = now["plan"], self.orch.shipment
        return Detail(
            **self.card(now).model_dump(), hold=now["hold"],
            shipment=ShipmentView(**{k: getattr(s, k) for k in ShipmentView.model_fields}),
            plan=plan and PlanView(chosen=plan.option.id, **{
                k: getattr(plan, k) for k in PlanView.model_fields if k != "chosen"}),
            drafts=[Draft(to=a["recipient"], **{k: a[k] for k in Draft.model_fields if k != "to"})
                    for a in now["actions"]],
            signals=[SignalView(id=x["event"].id, sender=x["event"].sender, text=x["event"].text,
                                trusted=x["event"].trusted, flagged=x["flagged"],
                                result=x["result"]) for x in list(self.orch.signals)],
            signals_left=len(self.waiting),
            ledger=[LedgerRow(**{k: r[k] for k in LedgerRow.model_fields})
                    for r in approvals.ledger() if r["scenario"] == self.scenario.name])


def create_app(make_agents, db, scenarios=None) -> FastAPI:
    app = FastAPI(title="LexLabs control tower")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    chosen = [make() for make in sim.SCENARIOS.values()] if scenarios is None else scenarios
    desks = {s.name: Desk(s, make_agents, db) for s in chosen}
    app.state.desks = desks

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith("/docs"):
            response.headers["Content-Security-Policy"] = "default-src 'self'"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Refused)
    async def refused(request: Request, e: Refused):
        status = {"not_allowed": 403, "no_such_action": 404, "no_such_scenario": 404}
        return JSONResponse({"code": e.code}, status.get(e.code, 409))

    def desk(name: str) -> Desk:
        if name not in desks:
            raise Refused("no_such_scenario")
        return desks[name]

    @app.get("/api/people")
    def people() -> list[Person]:
        """Who can be picked in the 'acting as' box, and what each may do."""
        return [Person(name=n, role=r, can=RULES["roles"][r]) for n, r in RULES["people"].items()]

    @app.get("/api/scenarios")
    def board() -> list[Card]:
        """Every shipment on the board."""
        return [d.card() for d in desks.values()]

    @app.get("/api/scenarios/{name}")
    def detail(name: str) -> Detail:
        """One shipment: its plan, drafts queue, signals and decision ledger."""
        return desk(name).detail()

    @app.post("/api/scenarios/{name}/next-signal")
    def next_signal(name: str, body: Empty) -> Done:
        """Let the next made-up signal arrive."""
        desk(name).next_signal()
        return Done(result="started")

    @app.post("/api/scenarios/{name}/stock")
    def change_stock(name: str, body: StockBody) -> Done:
        """Correct the stock on hand, and plan again if it matters."""
        d = desk(name)
        Approvals(db).check_role(body.person, "change_stock", name, f"{body.stock_kg} kg")
        d.change_stock(body.stock_kg)
        return Done(result="started")

    @app.post("/api/scenarios/{name}/restart")
    def restart(name: str, body: RestartBody) -> Done:
        """Plan again after the system stopped and asked a human."""
        d = desk(name)
        Approvals(db).check_role(body.person, "restart", name, body.reason)
        d.restart()
        return Done(result="started")

    @app.post("/api/actions/{action_id}/approve")
    def approve(action_id: str, body: ApproveBody) -> Done:
        """Approve one draft. This is the only way anything goes out."""
        return Done(result=Approvals(db).approve(action_id, body.person, body.version,
                                                 body.revision))

    @app.post("/api/actions/{action_id}/edit")
    def edit(action_id: str, body: EditBody) -> Done:
        """Change a drafted message, with a reason."""
        Approvals(db).edit(action_id, body.person, body.version, body.revision, body.new_text,
                           body.reason)
        return Done(result="edited")

    app.mount("/", StaticFiles(directory=SCREEN, html=True))
    return app


def main():
    import uvicorn
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--live", action="store_true")
    p.add_argument("--port", type=int, default=8000)
    a = p.parse_args()
    db = ROOT / "runs" / "screen.db"
    db.parent.mkdir(exist_ok=True)
    for old in db.parent.glob("screen.db*"):
        old.unlink()
    mode = "live" if a.live else "replay"
    print(f"AI replies: {mode}. Open http://127.0.0.1:{a.port}")
    uvicorn.run(create_app(lambda: Agents(LLM(mode)), db), host="127.0.0.1", port=a.port,
                log_level="warning")


if __name__ == "__main__":
    main()
