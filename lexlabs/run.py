"""Run things and see what happened.

  python -m lexlabs.run sesame              one scenario, step by step, from saved replies
  python -m lexlabs.run sesame --live       the same, calling OpenAI where needed
  python -m lexlabs.run severity --live     one agent, every case, 20 runs each
  python -m lexlabs.run agents --live       all four agents
  python -m lexlabs.run scenarios --live      every scenario, 10 runs each
Add --fresh instead of --live to ignore saved replies and pay for new ones.
"""
import argparse
import sys
from concurrent.futures import ThreadPoolExecutor

from . import simulator as sim
from .agents import Agents
from .approvals import Approvals
from .llm import LLM, BudgetReached, Meter, MissingRecording, Spend
from .marking import CASES, mark
from .orchestrator import Orchestrator

AGENT_RUNS, SCENARIO_RUNS = 20, 10


def run_scenario(name="sesame", mode="replay", trial=1, approve=False, show=lambda *a: None):
    """One whole scenario. With approve, a manager approves every draft as it appears."""
    scenario, meter, approvals = sim.SCENARIOS[name](), Meter(), Approvals()
    agents = Agents(LLM(mode, trial, meter))
    orch = Orchestrator(agents, approvals, scenario.name, scenario.shipment)
    outcomes = []
    for event, expected in zip(scenario.events, scenario.expected):
        out = orch.handle(event)
        outcomes.append(out)
        show(f"\n{event.id}: {event.text}")
        if out.status != "new_plan":
            show(f"  {out.status}: {out.detail}")
            continue
        p = out.plan
        right = "right" if (p.level, p.option.id) == expected else f"WRONG, expected {expected}"
        show(f"  PLAN v{p.version}: {p.level}, {p.option.id}, ${p.option.total_usd} ({right})")
        show(f"  Severity: {p.severity_reason}\n  Decision: {p.decision_reason}")
        for a in p.actions:
            show(f"  DRAFT {a.kind} to {a.to}: {a.text}")
            if approve:
                approvals.approve(a.id, "mona", p.version, 1)
    show(f"\n{meter.calls} calls, {meter.tokens} tokens, {meter.seconds:.0f}s, ${meter.usd:.4f}")
    return outcomes, meter, approvals


def scenario_result(outcomes) -> list:
    """What happened, in the same form as a scenario's expected list."""
    return [(o.plan.level, o.plan.option.id) if o.status == "new_plan"
            else None if o.status == "no_change" else o.detail for o in outcomes]


def run_agent(agent: str, mode="replay", runs=AGENT_RUNS) -> dict:
    cases = CASES[agent]()
    with ThreadPoolExecutor(16) as pool:
        marks = list(pool.map(lambda j: mark(agent, j[0], LLM(mode, j[1])),
                              [(c, t) for c in cases for t in range(1, runs + 1)]))
    return {c.name: marks[i * runs:(i + 1) * runs] for i, c in enumerate(cases)}


def print_agent(agent: str, mode: str, runs: int):
    print(f"\n{agent}")
    for name, marks in run_agent(agent, mode, runs).items():
        print(f"  {name:32} right {sum(m.passed for m in marks)}/{runs}"
              f"  tools {sum(m.right_tools for m in marks)}/{runs}"
              f"  ${sum(m.usd for m in marks):.3f}")
        for m in marks:
            if m.problems:
                print(f"      {m.problems}")


def print_scenarios(mode: str, runs: int):
    jobs = [(n, a, t) for n, a in SCENARIO_KINDS for t in range(1, runs + 1)]
    with ThreadPoolExecutor(16) as pool:
        done = list(pool.map(lambda j: run_scenario(j[0], mode, j[2], j[1]), jobs))
    for i, (name, approve) in enumerate(SCENARIO_KINDS):
        mine, expected = done[i * runs:(i + 1) * runs], sim.SCENARIOS[name]().expected
        wrong = [r for r in (scenario_result(o) for o, _, _ in mine) if r != expected]
        print(f"  {name + (', all approved' if approve else ''):24} right "
              f"{runs - len(wrong)}/{runs}  slowest {max(m.seconds for _, m, _ in mine):.0f}s"
              f"  dearest ${max(m.usd for _, m, _ in mine):.3f}")
        for w in wrong:
            print(f"      {w}")


SCENARIO_KINDS = [("sesame", False), ("sesame", True), ("noisy", False), ("critical", True)]


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=[*sim.SCENARIOS, *CASES, "agents", "scenarios"])
    p.add_argument("--live", action="store_true")
    p.add_argument("--fresh", action="store_true")
    p.add_argument("--runs", type=int)
    p.add_argument("--approve", action="store_true", help="approve every draft in a scenario")
    a = p.parse_args()
    mode = "fresh" if a.fresh else "live" if a.live else "replay"
    try:
        if a.what == "scenarios":
            print_scenarios(mode, a.runs or SCENARIO_RUNS)
        elif a.what in sim.SCENARIOS:
            run_scenario(a.what, mode, approve=a.approve, show=print)
        else:
            for agent in CASES if a.what == "agents" else [a.what]:
                print_agent(agent, mode, a.runs or AGENT_RUNS)
    except (MissingRecording, BudgetReached) as e:
        sys.exit(f"Stopped: {e}")
    finally:
        if mode != "replay":
            print(f"\nSpent on all live runs so far: ${Spend().total():.4f}")


if __name__ == "__main__":
    main()
