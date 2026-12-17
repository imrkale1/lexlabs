"""L3: what a person sees and can do, tested by clicking through a real browser."""
import re
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from conftest import FakeAgents
from playwright.sync_api import expect, sync_playwright

from lexlabs import RULES
from lexlabs import simulator as sim
from lexlabs.agents import Agents
from lexlabs.approvals import Approvals
from lexlabs.llm import LLM
from lexlabs.models import DraftResult, Event, Message
from lexlabs.server import create_app


class Screen:
    """A running server with a browser page open on it."""

    def __init__(self, context, db, make_agents, scenarios):
        self.context, self.db = context, db
        self.app = create_app(make_agents, db, scenarios)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.server = uvicorn.Server(uvicorn.Config(self.app, port=port, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        while not self.server.started:
            time.sleep(0.01)
        self.page = self.new_page()

    def new_page(self):
        page = self.context.new_page()
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        return page

    def open(self, person="mona", page=None):
        page = page or self.page
        page.goto(self.url)
        page.get_by_label("Acting as").select_option(person)
        return page

    def signal(self, version=None, page=None):
        page = page or self.page
        page.get_by_role("button", name="Next signal").click()
        if version:
            expect(page.get_by_role("heading", name=f"Plan v{version}", exact=True)).to_be_visible()
            expect(page.locator("#paused")).to_have_count(0)

    def outbox(self):
        return Approvals(self.db).outbox()

    def stop(self):
        self.server.should_exit = True
        self.thread.join(5)


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def start(browser, tmp_path):
    opened, context = [], browser.new_context(viewport={"width": 1280, "height": 900})
    context.set_default_timeout(8000)

    def _start(make_agents=FakeAgents, scenarios=None):
        opened.append(Screen(context, tmp_path / f"{len(opened)}.db", make_agents,
                             [sim.sesame()] if scenarios is None else scenarios))
        return opened[-1]
    yield _start
    errors = [e for s in opened for e in s.page.errors]
    context.close()
    [s.stop() for s in opened]
    assert errors == []


@pytest.fixture
def v1(start):
    s = start()
    s.open()
    s.signal(1)
    return s


def draft(page, kind):
    return page.locator("[data-draft]").filter(has=page.get_by_role("heading", name=kind))


def stage_of(page):
    return page.locator("[data-stage]").filter(has=page.locator("[data-card=sesame]"))


# --- The whole story ---

def test_sesame_from_detect_to_closed_with_saved_ai_replies(start):
    """The real model's replies, the real backend, and a manager approving every draft."""
    s = start(lambda: Agents(LLM("replay")))
    page = s.open()
    expect(stage_of(page)).to_have_attribute("data-stage", "detect")
    for version, (level, option) in enumerate(sim.sesame().expected, 1):
        s.signal(version)
        expect(page.locator("#level")).to_have_text(f"{level} severity. ")
        names = {"rebook": "Rebook", "stock_move": "Stock-move", "wait": "Wait",
                 "air_bridge": "Air-bridge"}
        expect(page.locator("#chosen")).to_have_text(f"{names[option]}. ")
        expect(stage_of(page)).to_have_attribute("data-stage", "resolve")
        for n in range(page.locator("[data-draft]").count()):
            page.locator("[data-draft]").nth(n).get_by_role("button", name="Approve").click()
            expect(page.get_by_text("Approved and sent", exact=True)).to_have_count(n + 1)
        expect(stage_of(page)).to_have_attribute("data-stage", "closed")
    kinds = [r["kind"] for r in s.outbox() if r["kind"] != "send_message"]
    assert kinds == ["book_freight", "cancel_booking", "book_freight", "cancel_booking",
                     "book_freight"]


# --- Gap 6: every number explained ---

def test_every_number_shows_its_own_source_and_plan_version(v1):
    page = v1.page
    v1.signal(2)
    plan = Approvals(v1.db).latest_plan("sesame")["plan"]
    truth = {n.name: n for n in plan.numbers}
    buttons = page.locator("[data-number]")
    names = [buttons.nth(i).get_attribute("data-number") for i in range(buttons.count())]
    assert set(names) == set(truth) and len(names) == 3 + 5 * len(plan.options)
    for i, name in enumerate(names):
        on_page = buttons.nth(i).inner_text()
        buttons.nth(i).click()
        assert int(re.sub(r"\D", "", on_page)) == truth[name].value
        expect(page.locator("#source-value")).to_have_text(on_page)
        expect(page.locator("#source-text")).to_have_text(truth[name].source)
        expect(page.locator("#source-plan")).to_have_text("v2")
        page.get_by_role("button", name="Close").click()


# --- Gap 2: old plans ---

def test_slow_screen_cannot_approve_an_old_plan(v1):
    """One person's screen is stuck on v1 while v2 arrives."""
    stuck = v1.open(page=v1.new_page())
    expect(stuck.get_by_role("heading", name="Plan v1")).to_be_visible()
    held = threading.Event()
    stuck.route("**/api/scenarios*", lambda r: r.abort() if held.is_set() else r.continue_())
    stuck.route("**/api/scenarios/**", lambda r: r.abort() if held.is_set() else r.continue_())
    # Freeze the page's own clock so it can't poll, then let v2 arrive.
    stuck.evaluate("window.setTimeout = () => 0")
    stuck.wait_for_timeout(1500)
    v1.signal(2)
    expect(stuck.get_by_role("heading", name="Plan v1")).to_be_visible()
    draft(stuck, "Booking").get_by_role("button", name="Approve").click()
    expect(stuck.locator("#notice")).to_contain_text("out of date")
    expect(stuck.get_by_role("heading", name="Plan v2")).to_be_visible()
    assert v1.outbox() == []


def test_a_late_answer_never_brings_back_an_old_plan(v1):
    """An answer about v1 arrives after v2 is already on screen."""
    page = v1.page
    old = httpx.get(f"{v1.url}/api/scenarios/sesame").json()
    v1.signal(2)
    waiting = []
    page.route("**/api/scenarios/sesame", lambda r: waiting.append(r), times=1)
    page.wait_for_timeout(1500)
    assert len(waiting) == 1
    # The page is waiting for that one answer, so make it ask again in another way.
    page.locator("[data-card=sesame]").click()
    expect(page.get_by_role("heading", name="Plan v2")).to_be_visible()
    waiting[0].fulfill(json=old)
    page.wait_for_timeout(300)
    expect(page.get_by_role("heading", name="Plan v2")).to_be_visible()


def test_editor_closes_when_the_plan_changes(v1):
    draft(v1.page, "Message").get_by_role("button", name="Edit").click()
    v1.app.state.desks["sesame"].next_signal()
    expect(v1.page.locator("#editor")).to_be_hidden()
    expect(v1.page.locator("#notice")).to_contain_text("Your edit was not saved")


class SlowAgents(FakeAgents):
    """Waits in the severity agent until the test says go."""
    go = None

    def severity(self, *a):
        SlowAgents.go.wait(10)
        return super().severity(*a)


def test_approvals_pause_while_the_agents_work(start):
    SlowAgents.go = threading.Event()
    SlowAgents.go.set()
    s = start(SlowAgents)
    page = s.open()
    s.signal(1)
    SlowAgents.go.clear()
    s.signal()
    expect(page.locator("#paused")).to_contain_text("Approvals are paused")
    expect(stage_of(page)).to_have_attribute("data-stage", "impact")
    for button in page.get_by_role("button", name="Approve").all():
        expect(button).to_be_disabled()
    SlowAgents.go.set()
    expect(page.get_by_role("heading", name="Plan v2")).to_be_visible()
    expect(draft(page, "Booking").get_by_role("button", name="Approve")).to_be_enabled()


# --- Gap 1: duplicates ---

def test_double_click_sends_once(v1):
    draft(v1.page, "Booking").get_by_role("button", name="Approve").dblclick()
    expect(draft(v1.page, "Booking")).to_contain_text("Approved and sent")
    assert len(v1.outbox()) == 1


def test_lost_answer_is_not_shown_as_success(v1):
    """The approval works but the answer gets lost. Trying again must not send twice."""
    page = v1.page

    def lose(route):
        route.fetch()
        route.abort()
    page.route("**/approve", lose, times=1)
    draft(page, "Booking").get_by_role("button", name="Approve").click()
    expect(page.locator("#notice")).to_contain_text("may not have worked")
    expect(draft(page, "Booking")).to_contain_text("Approved and sent")  # found out by asking
    assert len(v1.outbox()) == 1


# --- Gap 5: Approve and Edit ---

def test_edit_needs_a_reason_and_is_what_goes_out(v1):
    page, mine = v1.page, draft(v1.page, "Message")
    before = mine.locator("p").inner_text()
    mine.get_by_role("button", name="Edit").click()
    page.get_by_label("Message").fill("Please hold the container.")
    page.get_by_role("button", name="Save edit").click()
    expect(page.locator("#edit-problem")).to_have_text("Please say why you are changing it.")
    page.get_by_label("Why are you changing it?").fill("Too long")
    page.get_by_role("button", name="Save edit").click()
    expect(page.locator("#editor")).to_be_hidden()
    expect(mine).to_contain_text("Please hold the container.")
    ledger = page.locator("#ledger")
    expect(ledger).to_contain_text(f"Before: {before}")
    expect(ledger).to_contain_text("After: Please hold the container.")
    expect(ledger).to_contain_text("Reason: Too long")
    mine.get_by_role("button", name="Approve").click()
    expect(mine).to_contain_text("Approved and sent")
    assert [r["text"] for r in v1.outbox()] == ["Please hold the container."]


def test_someone_else_edited_the_text_first(v1):
    page = v1.page
    page.evaluate("window.setTimeout = () => 0")
    page.wait_for_timeout(1500)
    Approvals(v1.db).edit("sesame-v1-message-1", "pete", 1, 1, "Changed by Pete", "Better")
    draft(page, "Message").get_by_role("button", name="Approve").click()
    expect(page.locator("#notice")).to_contain_text("Someone changed this text")
    expect(draft(page, "Message")).to_contain_text("Changed by Pete")
    assert v1.outbox() == []


# --- Gap 8: who may do what ---

@pytest.mark.parametrize("person, message, booking, stock", [
    ("vera", False, False, False), ("pete", True, False, True), ("mona", True, True, True)])
def test_buttons_follow_the_role_and_the_backend_checks_again(v1, person, message, booking, stock):
    page = v1.page
    page.get_by_label("Acting as").select_option(person)
    for kind, allowed in (("Message", message), ("Booking", booking)):
        button = draft(page, kind).get_by_role("button", name="Approve")
        expect(button).to_be_enabled() if allowed else expect(button).to_be_disabled()
    update = page.get_by_role("button", name="Update")
    expect(update).to_be_enabled() if stock else expect(update).to_be_disabled()
    if not booking:
        r = httpx.post(f"{v1.url}/api/actions/sesame-v1-booking/approve",
                       json={"person": person, "version": 1, "revision": 1})
        assert (r.status_code, r.json()) == (403, {"code": "not_allowed"})
    if not stock:
        r = httpx.post(f"{v1.url}/api/scenarios/sesame/stock",
                       json={"person": person, "stock_kg": 1})
        assert r.status_code == 403
    if person != "mona":
        r = httpx.post(f"{v1.url}/api/scenarios/sesame/restart",
                       json={"person": person, "reason": "x"})
        assert r.status_code == 403
    assert v1.outbox() == []


# --- Gap 7: loading, empty, errors and layout ---

def test_loading_then_empty(start):
    s = start(scenarios=[])
    go = threading.Event()
    held = []
    s.page.route("**/api/scenarios", lambda r: r.continue_() if go.is_set() else held.append(r))
    s.page.goto(s.url)
    expect(s.page.get_by_text("Loading shipments…")).to_be_visible()
    expect(s.page.locator("#empty")).to_have_count(0)
    go.set()
    [r.continue_() for r in held]
    expect(s.page.locator("#empty")).to_be_visible()
    expect(s.page.locator("#loading")).to_be_hidden()


@pytest.mark.parametrize("break_it", [
    lambda r: r.abort(), lambda r: r.fulfill(status=500, body="oops"),
    lambda r: r.fulfill(json=[{"unexpected": 1}])], ids=["no answer", "error", "wrong shape"])
def test_error_at_the_start_never_looks_like_no_problems(start, break_it):
    s = start()
    s.page.route("**/api/**", break_it)
    s.page.goto(s.url)
    expect(s.page.get_by_role("alert").first).to_contain_text("does not mean everything is fine")
    expect(s.page.locator("#empty")).to_have_count(0)
    s.page.unroute("**/api/**")
    expect(s.page.locator("[data-card=sesame]")).to_be_visible()  # recovers by itself


def test_error_later_keeps_the_plan_but_switches_off_approvals(v1):
    page = v1.page
    page.route("**/api/**", lambda r: r.abort())
    expect(page.locator("#problem")).to_contain_text("may be out of date")
    expect(page.get_by_role("heading", name="Plan v1")).to_be_visible()
    for button in page.get_by_role("button", name="Approve").all():
        expect(button).to_be_disabled()
    page.unroute("**/api/**")
    expect(page.locator("#problem")).to_be_hidden()
    expect(draft(page, "Booking").get_by_role("button", name="Approve")).to_be_enabled()


class LongWords(FakeAgents):
    def remediation(self, *a):
        return DraftResult(messages=[Message(to="forwarder", text="Verylongword" * 40)])


@pytest.mark.parametrize("width", [360, 768, 1280])
def test_long_names_and_big_numbers_fit(start, width):
    big = sim.sesame()
    big.title = "Sesame" * 20
    big.shipment = big.shipment.model_copy(update={
        "goods": "Extraordinarily-long-goods-name-" * 4, "stock_kg": 900_000_000,
        "daily_use_kg": 50_000_000, "other_site_stock_kg": 0})
    s = start(LongWords, [big])
    s.page.set_viewport_size({"width": width, "height": 800})
    page = s.open()
    s.signal(1)
    expect(page.locator("[data-number='air_bridge.total_usd']").first).to_contain_text("$2,400,000,000")
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    cut = page.evaluate("""[...document.querySelectorAll('.panel, .card')]
        .filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.className)""")
    assert cut == []
    split = page.evaluate("""[...document.querySelectorAll('td .number')]
        .filter(e => e.getClientRects().length > 1).length""")
    assert split == 0, "a number is split over two lines"


# --- Signals and changes ---

def test_changing_the_stock_changes_the_plan(v1):
    page = v1.page
    page.get_by_label("Stock on hand (kg)").fill("20000")
    page.get_by_role("button", name="Update").click()
    expect(page.get_by_role("heading", name="Plan v2")).to_be_visible()
    expect(page.locator("[data-number=days_of_cover]")).to_have_text("40")
    expect(page.locator("#chosen")).to_have_text("Wait. ")


def test_typing_is_not_disturbed_by_updates(v1):
    box = v1.page.get_by_label("Stock on hand (kg)")
    box.fill("123")
    Approvals(v1.db).note("sesame", "Something new in the ledger")
    expect(v1.page.locator("#ledger")).to_contain_text("Something new in the ledger")
    expect(box).to_have_value("123")
    expect(box).to_be_focused()


class SpotsOrders(FakeAgents):
    def signal(self, event, shipment):
        r = super().signal(event, shipment)
        return r.model_copy(update={"tries_to_give_orders": "cancel everything" in event.text})


def test_suspicious_email_is_flagged_and_changes_nothing(start):
    s = start(SpotsOrders, [sim.noisy()])
    page = s.open()
    s.signal(1)
    s.signal()
    expect(page.locator("[data-signal=N1]")).to_contain_text("No change to the plan")
    s.signal()
    mail = page.locator("[data-signal=N2]")
    expect(mail).to_contain_text("not verified")
    expect(mail).to_contain_text("tries to give the system orders")
    expect(mail).to_contain_text("No change to the plan")
    expect(page.get_by_role("heading", name="Plan v1")).to_be_visible()


def test_text_from_outside_is_never_run_as_code(start):
    attack = "<img src=x onerror=\"document.title='hacked'\"><script>document.title='hacked'</script>"
    bad = sim.sesame()
    bad.events = [Event(id="X", sender="supplier_email", text=attack)]
    s = start(scenarios=[bad])
    page = s.open()
    s.signal()
    expect(page.locator("[data-signal=X] p").first).to_have_text(attack)
    assert page.title() == "LexLabs control tower"
    assert page.locator("[data-signal=X] img").count() == 0


def test_stops_for_a_person_and_a_manager_can_restart(start):
    lost = sim.sesame()
    lost.events = [Event(id="L", sender="carrier_system", text="No date known",
                         changes={"new_arrival": None})]
    s = start(scenarios=[lost])
    page = s.open("pete")
    s.signal()
    expect(page.locator("#stopped")).to_contain_text("new arrival date isn't known")
    expect(stage_of(page)).to_have_attribute("data-stage", "impact")
    expect(page.locator("[data-card=sesame]")).to_contain_text("Needs a person")
    page.get_by_label("Reason").fill("The carrier gave us a date")
    expect(page.get_by_role("button", name="Plan again")).to_be_disabled()
    page.get_by_label("Acting as").select_option("mona")
    orch = s.app.state.desks["sesame"].orch
    orch.shipment = orch.shipment.model_copy(update={"new_arrival": sim.PLANNED +
                                                     sim.timedelta(days=26)})
    orch.last_event = Event(id="L2", sender="carrier_system", text="Date known")
    page.get_by_label("Reason").fill("The carrier gave us a date")
    page.get_by_role("button", name="Plan again").click()
    expect(page.get_by_role("heading", name="Plan v1")).to_be_visible()
    expect(page.locator("#stopped")).to_have_count(0)
    expect(page.locator("#ledger")).to_contain_text("The carrier gave us a date")


def test_agents_breaking_stops_safely_instead_of_hanging(start):
    class Broken(FakeAgents):
        def decision(self, *a):
            raise ConnectionError("no network")
    s = start(Broken)
    page = s.open()
    s.signal()
    expect(page.locator("#stopped")).to_contain_text("could not be reached")


def test_people_list_matches_the_rules(v1):
    people = httpx.get(f"{v1.url}/api/people").json()
    assert {p["name"]: p["can"] for p in people} == {
        n: RULES["roles"][r] for n, r in RULES["people"].items()}


def test_other_websites_cannot_use_the_server(v1):
    r = httpx.get(f"{v1.url}/api/people", headers={"Host": "evil.example"})
    assert r.status_code == 400
