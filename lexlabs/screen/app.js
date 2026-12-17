// The screen. It only shows what the backend says: every rule is checked again on the backend.
// All text goes in as plain text, never as HTML, because some of it comes from outside.

const $ = (id) => document.getElementById(id);
const STAGES = {detect: "Detect", impact: "Impact", resolve: "Resolve", closed: "Closed"};
const OPTIONS = {wait: "Wait", rebook: "Rebook", air_bridge: "Air-bridge", stock_move: "Stock-move"};
const KINDS = {send_message: "Message", book_freight: "Booking", cancel_booking: "Cancellation"};
const AGENTS = {signal: "Reading the signal", severity: "Working out the severity",
  decision: "Pricing the options", remediation: "Writing the drafts"};
const SENDERS = {carrier_system: "Carrier", erp_system: "ERP", supplier_email: "Supplier email"};
const RESULTS = {new_plan: "Made a new plan", no_change: "No change to the plan",
  needs_human: "Needs a person", waiting_for_human: "Saved, waiting for a person",
  working: "Being read"};
const NUMBERS = {delay_days: "Days late", days_of_cover: "Days of cover",
  arrives_in_days: "Arrives in", shortage_days: "Days short", freight_usd: "Freight",
  cancel_fee_usd: "Cancel fee", total_usd: "Total cost"};
const PROBLEMS = {
  old_plan: "That plan is out of date, so nothing was sent. This is the latest one.",
  on_hold: "Approvals are paused while the plan is being updated. Nothing was sent.",
  text_changed: "Someone changed this text. Read it again before you approve it.",
  not_allowed: "Your role can't do that.",
  cancel_old_booking_first: "Approve the cancellation first. Two bookings can't be live at once.",
  reason_needed: "Please say why you are changing it.",
  text_needed: "The message can't be empty.",
  already_sent: "This has already gone out, so it can't be changed.",
  busy: "The agents are already working on this one.",
  no_more_signals: "There are no more signals in this scenario.",
  not_stopped: "This shipment isn't waiting for a person."};
const STOPPED = {
  severity_unknown: "The new arrival date isn't known, so the severity can't be set.",
  too_many_versions: "The plan has changed too many times.",
  bad_drafts: "The drafts were missing or repeated.",
  no_saved_reply: "There is no saved AI reply for this situation. Start the server with --live.",
  agents_unavailable: "The agents could not be reached."};

let contract, people = [], picked = null, shipment = null, cards = null;
let offline = false, editing = null, asked = 0, shown = 0, lastDrawn = "";

// --- Talking to the backend ---------------------------------------------

class Refused extends Error {}

/** Keep only the fields in the contract, so the screen can't quietly rely on anything else. */
function pick(data, paths, where = "") {
  if (data === null) return null;
  if (Array.isArray(data)) {
    const inner = paths.map((p) => p.replace(/^\[\]\.?/, ""));
    return data.map((x) => inner.every((p) => p === "") ? x : pick(x, inner, `${where}[]`));
  }
  const groups = {};
  for (const path of paths) {
    const [, name, rest] = path.match(/^([^.[]+)\.?(.*)$/);
    (groups[name] ??= []).push(rest);
  }
  return Object.fromEntries(Object.entries(groups).map(([name, rest]) => {
    if (!(name in data)) throw new Error(`The backend no longer sends ${where}.${name}`);
    return [name, rest[0] === "" ? data[name] : pick(data[name], rest, `${where}.${name}`)];
  }));
}

async function call(capability, names = {}, body) {
  const [method, template] = capability.split(" ");
  const use = contract[capability];
  const path = template.replace(/\{(\w+)\}/g, (_, n) => encodeURIComponent(names[n]));
  const response = await fetch(path, {
    method, signal: AbortSignal.timeout(10000),
    ...(body && {headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})});
  const data = await response.json();
  if (!response.ok) {
    if (data.code) throw new Refused(data.code);
    throw new Error(`The server answered ${response.status}`);
  }
  return pick(data, use.reads);
}

/** Load everything again. Answers that arrive late, after a newer one, are ignored. */
async function refresh() {
  const mine = ++asked, name = picked;
  try {
    const newCards = await call("GET /api/scenarios");
    const want = newCards.some((c) => c.name === name) ? name : newCards[0]?.name ?? null;
    const newShipment = want && await call("GET /api/scenarios/{name}", {name: want});
    if (mine < shown || name !== picked) return;
    shown = mine;
    const before = shipment;
    [cards, shipment, picked, offline] = [newCards, newShipment, want, false];
    if (before && name === want) planChanged(before, newShipment);
  } catch (e) {
    if (mine < shown) return;
    shown = mine;
    offline = true;
    console.error(e);
  }
  draw();
}

function planChanged(before, now) {
  if (before.plan?.version === now.plan?.version && !(now.hold && !before.hold)) return;
  $("source").close();
  if (editing) {
    closeEditor();
    say("The plan changed while you were editing. Your edit was not saved.");
  } else if (before.plan && now.plan.version > before.plan.version) {
    // Add to what is already there: it may say why an approval was refused.
    say(`${$("notice").textContent} Plan updated to v${now.plan.version}.`.trim());
  }
}

/** Do one thing for the user, say how it went, then show the latest. */
async function act(button, capability, names, body, done) {
  button.disabled = true;
  try {
    const {result} = await call(capability, names, body);
    say(result === "already_sent" ? "This had already gone out. It was not sent again." : done);
  } catch (e) {
    say(e instanceof Refused ? PROBLEMS[e.message] ?? `Not done: ${e.message}`
      : "The server didn't answer, so this may not have worked. Check before you try again.");
  }
  lastDrawn = "";
  await refresh();
}

let noticeTimer;
function say(text) {
  $("notice").textContent = text;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { $("notice").textContent = ""; }, 7000);
}

// --- Drawing -------------------------------------------------------------

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v === true) node.setAttribute(k, "");
    else if (v !== false && v != null) node.setAttribute(k, v);
  }
  node.append(...children.flat(Infinity).filter((c) => c != null && c !== false));
  return node;
}
const panel = (title, ...children) => el("section", {class: "panel"}, el("h2", {}, title), children);
const me = () => people.find((p) => p.name === $("person").value);
const can = (what) => me()?.can.includes(what) ?? false;
const date = (iso) => iso ? iso.slice(0, 10) : "not known";

function format(name, value) {
  if (name.endsWith("_usd")) return `$${value.toLocaleString("en-US")}`;
  const n = value.toLocaleString("en-US");
  return name.endsWith("_days") ? `${n} ${value === 1 ? "day" : "days"}` : n;
}

/** A number you can click to see where it came from. */
function number(name, plan) {
  const found = plan.numbers.find((n) => n.name === name);
  const short = name.split(".").pop();
  if (!found) return el("span", {class: "bad-text"}, "no source");
  return el("button", {class: "number", "data-key": `number-${name}`, "data-number": name,
    onclick: () => {
      const option = name.includes(".") ? `${OPTIONS[name.split(".")[0]]}: ` : "";
      $("source-title").textContent = option + NUMBERS[short];
      $("source-value").textContent = format(short, found.value);
      $("source-text").textContent = found.source;
      $("source-plan").textContent = `v${plan.version}`;
      $("source").showModal();
    }}, format(short, found.value));
}

function drawBoard() {
  if (!cards.length) {
    return [el("p", {id: "empty"}, "No shipments on the board. Everything is up to date.")];
  }
  return Object.entries(STAGES).map(([stage, title]) => {
    const mine = cards.filter((c) => c.stage === stage);
    return el("div", {class: `column${mine.length ? " full" : ""}`, "data-stage": stage},
      el("h2", {}, title),
      mine.map((c) => el("button", {class: "card", "data-key": `card-${c.name}`,
        "data-card": c.name, "aria-pressed": String(c.name === picked),
        onclick: () => { picked = c.name; shipment = null; closeEditor(); draw(); refresh(); }},
      el("strong", {}, c.title),
      c.level && el("span", {}, el("span", {class: `level ${c.level}`}, `${c.level} severity`)),
      el("span", {class: "soft"}, c.needs_human ? "Needs a person"
        : c.working ? `${AGENTS[c.working]}…` : c.version ? `Plan v${c.version}` : "On schedule"))));
  });
}

function drawPlan(s) {
  const p = s.plan;
  if (!p) return panel("Plan", el("p", {class: "soft"}, s.working ? "The first plan is being made."
    : "No plan yet. Nothing has gone wrong with this shipment so far."));
  const columns = ["arrives_in_days", "shortage_days", "freight_usd", "cancel_fee_usd", "total_usd"];
  return panel(`Plan v${p.version}`,
    el("p", {}, el("span", {class: `level ${p.level}`, id: "level"}, `${p.level} severity. `),
      p.severity_reason),
    el("dl", {class: "facts"}, ["delay_days", "days_of_cover", `${p.chosen}.total_usd`].map((n) =>
      el("div", {}, el("dt", {}, NUMBERS[n.split(".").pop()]), el("dd", {}, number(n, p))))),
    el("p", {}, el("strong", {id: "chosen"}, `${OPTIONS[p.chosen]}. `), p.decision_reason),
    el("div", {class: "scroll", tabindex: "0", role: "region", "aria-label": "Options"},
      el("table", {}, el("thead", {}, el("tr", {}, el("th", {scope: "col"}, "Option"),
        columns.map((c) => el("th", {scope: "col"}, NUMBERS[c])))),
      el("tbody", {}, p.options.map((o) => el("tr", {class: o.id === p.chosen ? "chosen" : ""},
        el("th", {scope: "row"}, OPTIONS[o.id], o.details && el("div", {class: "soft"}, o.details)),
        columns.map((c) => el("td", {}, number(`${o.id}.${c}`, p)))))))));
}

function drawDrafts(s) {
  const version = s.plan?.version;
  const blocked = offline || s.hold || s.working;
  return panel("Drafts queue",
    !s.drafts.length && el("p", {class: "soft"}, "No drafts."),
    s.drafts.map((d) => el("article", {class: "item", "data-draft": d.id},
      el("h3", {}, `${KINDS[d.kind]} to ${d.to}`,
        d.kind !== "send_message" && ` (${format("cost_usd", d.cost_usd)})`),
      el("p", {}, d.text),
      d.sent ? el("strong", {}, "Approved and sent") : el("div", {class: "row"},
        el("button", {class: "main", "data-key": `approve-${d.id}`,
          disabled: Boolean(blocked) || !can(d.kind),
          onclick: (e) => act(e.target, "POST /api/actions/{action_id}/approve", {action_id: d.id},
            {person: me().name, version, revision: d.revision}, "Approved and sent.")}, "Approve"),
        d.kind === "send_message" && el("button", {"data-key": `edit-${d.id}`,
          disabled: Boolean(blocked) || !can(d.kind),
          onclick: () => openEditor(d, version)}, "Edit"),
        !can(d.kind) && el("span", {class: "soft"}, `A ${me()?.role ?? "visitor"} can't approve this.`)))));
}

function drawSignals(s) {
  const busy = offline || Boolean(s.working);
  const stock = el("input", {id: "stock", type: "number", min: 0, max: 100000000, step: 1,
    required: true, value: s.shipment.stock_kg});
  return panel("Signals",
    !s.signals.length && el("p", {class: "soft"}, "No signals yet."),
    s.signals.toReversed().map((x) => el("article", {class: "item", "data-signal": x.id},
      el("h3", {}, SENDERS[x.sender] ?? x.sender, !x.trusted && " (not verified)"),
      el("p", {}, x.text),
      x.flagged && el("p", {class: "flag"}, "Check this: it tries to give the system orders."),
      el("span", {class: "soft"}, RESULTS[x.result] ?? x.result))),
    el("div", {class: "item"},
      el("button", {"data-key": "next", disabled: busy || !s.signals_left,
        onclick: (e) => act(e.target, "POST /api/scenarios/{name}/next-signal", {name: picked}, {},
          "A new signal arrived.")}, `Next signal (${s.signals_left} left)`),
      el("form", {class: "stock", onsubmit: (e) => {
        e.preventDefault();
        act(e.submitter, "POST /api/scenarios/{name}/stock", {name: picked},
          {person: me().name, stock_kg: stock.valueAsNumber}, "Stock updated.");
      }}, el("label", {}, "Stock on hand (kg)", stock),
      el("button", {"data-key": "stock", disabled: busy || !can("change_stock")}, "Update"))));
}

function drawStopped(s) {
  if (!s.needs_human) {
    return s.hold || s.working ? el("p", {class: "banner", id: "paused"},
      `${AGENTS[s.working] ?? "Updating the plan"}… ${s.hold ? "Approvals are paused." : ""}`) : null;
  }
  const reason = el("input", {id: "restart-reason", required: true, maxlength: 500,
    autocomplete: "off"});
  return el("div", {class: "banner bad", id: "stopped"},
    el("p", {}, el("strong", {}, "This needs a person. "),
      STOPPED[s.hold] ?? `The agents stopped: ${s.hold}.`, " Nothing can be approved until it is planned again."),
    el("form", {class: "row", onsubmit: (e) => {
      e.preventDefault();
      act(e.submitter, "POST /api/scenarios/{name}/restart", {name: picked},
        {person: me().name, reason: reason.value}, "Planning again.");
    }}, el("label", {}, "Reason ", reason),
    el("button", {"data-key": "restart", disabled: offline || Boolean(s.working) || !can("restart")},
      "Plan again"), !can("restart") && el("span", {}, "Only a manager can do this.")));
}

function drawLedger(s) {
  return panel("Decision ledger", el("div", {id: "ledger", tabindex: "0", role: "region",
    "aria-label": "Decision ledger entries"},
  !s.ledger.length && el("p", {class: "soft"}, "Nothing yet."),
  s.ledger.toReversed().map((r) => el("div", {class: "item"},
    el("div", {}, el("strong", {}, r.event.replaceAll("_", " ")), ` by ${r.person}`,
      r.version != null && `, plan v${r.version}`),
    r.event === "edited" && el("p", {}, `Before: ${r.old_value}\nAfter: ${r.new_value}`),
    r.event === "note" && el("p", {}, r.new_value),
    r.reason && el("p", {}, `Reason: ${r.reason.replaceAll("_", " ")}`),
    el("span", {class: "soft"}, new Date(r.time).toLocaleTimeString(), r.action_id && ` · ${r.action_id}`)))));
}

function drawDetail() {
  const s = shipment, x = s.shipment;
  return [el("h2", {}, s.title),
    el("p", {class: "soft"}, `${x.id}, ${x.goods}, via ${x.transfer_port} to ${x.destination}. `
      + `Planned arrival ${date(x.planned_arrival)}, now ${date(x.new_arrival)}.`),
    drawStopped(s),
    el("div", {class: "grid"}, el("div", {}, drawPlan(s), drawDrafts(s)),
      el("div", {}, drawSignals(s), drawLedger(s)))];
}

function draw() {
  // Redraw only when something changed, so typing and focus are not disturbed.
  const now = JSON.stringify([cards, shipment, picked, offline, $("person").value]);
  if (now === lastDrawn) return;
  lastDrawn = now;
  $("problem").hidden = !offline;
  $("problem").textContent = cards
    ? "Can't reach the server. What you see may be out of date, so approvals are switched off."
    : "Can't load the shipments. This does not mean everything is fine. Trying again…";
  $("loading").hidden = Boolean(cards) || offline;
  $("board").hidden = $("detail").hidden = !cards;
  if (!cards) return;
  const focused = document.activeElement?.dataset?.key;
  const typed = ["stock", "restart-reason"].map((id) => [id, $(id) === document.activeElement, $(id)?.value]);
  $("board").replaceChildren(...drawBoard());
  $("detail").replaceChildren(...(shipment ? drawDetail() : []).filter(Boolean));
  $("detail").hidden = !shipment;
  for (const [id, active, value] of typed) if (active && $(id)) { $(id).value = value; $(id).focus(); }
  if (focused) document.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus();
}

// --- Editing a draft -------------------------------------------------------

function openEditor(draft, version) {
  editing = {draft, version};
  $("edit-text").value = draft.text;
  $("edit-reason").value = $("edit-problem").textContent = "";
  $("editor").showModal();
}
function closeEditor() { editing = null; $("editor").close(); }

$("edit-cancel").addEventListener("click", closeEditor);
$("editor").addEventListener("cancel", () => { editing = null; });
$("edit-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const {draft, version} = editing;
  e.submitter.disabled = true;
  try {
    await call("POST /api/actions/{action_id}/edit", {action_id: draft.id},
      {person: me().name, version, revision: draft.revision, new_text: $("edit-text").value,
        reason: $("edit-reason").value});
    closeEditor();
    say("Edit saved. It still needs approval.");
  } catch (err) {
    $("edit-problem").textContent = err instanceof Refused
      ? PROBLEMS[err.message] ?? err.message : "The server didn't answer. Your edit is still here.";
  }
  e.submitter.disabled = false;
  await refresh();
});

// --- Start -----------------------------------------------------------------

$("person").addEventListener("change", draw);

async function start() {
  try {
    contract ??= await (await fetch("contract.json", {signal: AbortSignal.timeout(10000)})).json();
    people = await call("GET /api/people");
    $("person").replaceChildren(...people.map((p) =>
      el("option", {value: p.name}, `${p.name} (${p.role})`)));
    $("person").disabled = false;
    await refresh();
  } catch (e) {
    console.error(e);
    offline = true;
    draw();
  }
  setTimeout(people.length ? loop : start, 1000);
}
async function loop() {
  await refresh();
  setTimeout(loop, 1000);
}
start();
