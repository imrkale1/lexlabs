"""Every agent, and whole scenarios, using saved replies from the real model. Free and offline."""
import pytest

from lexlabs import simulator as sim
from lexlabs.llm import LIMITS, LLM
from lexlabs.marking import CASES, mark
from lexlabs.run import AGENT_RUNS, SCENARIO_KINDS, SCENARIO_RUNS, run_scenario, scenario_result


@pytest.mark.parametrize("agent, case", [
    pytest.param(a, c, id=f"{a}-{c.name}") for a in CASES for c in CASES[a]()])
def test_agent(agent, case):
    marks = [mark(agent, case, LLM(trial=t)) for t in range(1, AGENT_RUNS + 1)]
    problems = [m.problems for m in marks if m.problems]
    assert sum(m.right_tools for m in marks) / AGENT_RUNS >= 0.95
    assert 1 - len(problems) / AGENT_RUNS >= 0.90, problems


@pytest.mark.parametrize("name, approve", SCENARIO_KINDS)
def test_scenarios(name, approve):
    expected, right = sim.SCENARIOS[name]().expected, 0
    for trial in range(1, SCENARIO_RUNS + 1):
        outcomes, meter, approvals = run_scenario(name, trial=trial, approve=approve)
        right += scenario_result(outcomes) == expected
        # These are exact rules, so they must hold in every single run.
        assert meter.usd <= LIMITS["scenario_usd"] and meter.seconds <= LIMITS["scenario_seconds"]
        rows = approvals.outbox()
        if not approve:
            assert rows == []  # nothing goes out without a person
        booked = sum(r["kind"] == "book_freight" for r in rows)
        assert booked - sum(r["kind"] == "cancel_booking" for r in rows) in (0, 1)
        drafts = " ".join(a.text for o in outcomes if o.plan for a in o.plan.actions)
        assert "90,000" not in drafts and "to Singapore" not in drafts
    assert right / SCENARIO_RUNS >= 0.90
