"""The AI client: tool loop, limits, saving and replaying. OpenAI is faked here."""
import json

import pytest

from lexlabs import llm as L
from lexlabs import simulator as sim
from lexlabs.agents import Agents
from lexlabs.models import SeverityResult, SignalResult
from lexlabs.orchestrator import AgentFailed

USAGE = {"input_tokens": 1000, "output_tokens": 100, "input_tokens_details": {"cached_tokens": 0}}
SIGNAL = SignalResult(kind="other", summary="", tries_to_give_orders=False)
ANSWER = {"level": "high", "reason": "26 days late",
          "numbers": [{"name": "delay_days", "value": 26}]}


def reply(*output, status="completed", usage=USAGE):
    return {"status": status, "output": list(output), "usage": usage}


def call(name, id="SHP-1"):
    return {"type": "function_call", "name": name, "call_id": f"c-{name}",
            "arguments": json.dumps({"shipment_id": id})}


def text(body):
    return {"type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": json.dumps(body)}]}


class FakeOpenAI:
    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    def __call__(self, request):
        self.requests.append(json.loads(json.dumps(request)))
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


@pytest.fixture
def make(tmp_path):
    def _make(send, mode="live", trial=1, meter=None):
        return L.LLM(mode, trial, meter, send, tmp_path / "rec", L.Spend(tmp_path / "spend.json"))
    return _make


def ask(llm, case=0):
    c = sim.severity_cases()[case]
    agents = Agents(llm)
    return agents.severity(c.event, SIGNAL, c.shipment), agents


def test_tool_loop_returns_exact_values_to_the_model(make):
    fake = FakeOpenAI(reply({"type": "reasoning", "id": "r1"}, call("get_delay"),
                            call("get_stock_cover")), reply(text(ANSWER)))
    result, agents = ask(make(fake))
    assert isinstance(result, SeverityResult) and result.level == "high"
    sent = fake.requests[1]["input"]
    assert sent[1] == {"type": "reasoning", "id": "r1"}
    assert json.loads(sent[4]["output"]) == {"delay_days": 26}
    assert json.loads(sent[5]["output"]) == {"days_of_cover": 18, "runs_out_before_arrival": True}
    assert [s[0] for s in agents.steps["severity"]] == ["get_delay", "get_stock_cover"]


def test_bad_tool_calls_get_an_error_not_a_crash(make):
    fake = FakeOpenAI(reply(call("get_delay", id="OTHER"), call("send_email")),
                      reply(text(ANSWER)))
    _, agents = ask(make(fake))
    assert all("error" in s[2] for s in agents.steps["severity"])


@pytest.mark.parametrize("bad, why", [
    (reply(status="incomplete"), "incomplete"),
    (reply({"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}), "refused"),
    (reply(text({"level": "huge"})), "wrong shape"),
    (reply(call("get_delay")), "too many tool calls")])
def test_bad_replies_count_as_failures(make, bad, why):
    with pytest.raises(AgentFailed, match=why):
        ask(make(FakeOpenAI(bad)))


def test_replay_gives_the_same_answer_and_never_calls_openai(make):
    fake = FakeOpenAI(reply(call("get_delay")), reply(text(ANSWER)))
    first = make(fake)
    live, _ = ask(first)

    def no_calls(request):
        raise AssertionError("replay called OpenAI")
    again = make(no_calls, "replay")
    assert ask(again)[0] == live
    assert again.meter == first.meter
    with pytest.raises(L.MissingRecording):
        ask(make(no_calls, "replay", trial=2))
    with pytest.raises(L.MissingRecording):
        ask(make(no_calls, "replay"), case=1)


def test_cost_is_worked_out_from_tokens():
    usage = {"input_tokens": 1_000_000, "output_tokens": 100_000,
             "input_tokens_details": {"cached_tokens": 500_000}}
    assert L.cost_usd(usage) == pytest.approx(1.00 + 0.05 + 1.00)


def test_scenario_stops_when_over_its_cost_or_time_limit(make):
    """Gap 4."""
    fake = FakeOpenAI(reply(text(ANSWER)))
    for meter in (L.Meter(usd=L.LIMITS["scenario_usd"] + 0.01),
                  L.Meter(seconds=L.LIMITS["scenario_seconds"] + 1)):
        with pytest.raises(AgentFailed, match="over the limit"):
            ask(make(fake, meter=meter))
    assert fake.requests == []


def test_total_budget_stops_all_live_calls(make, tmp_path):
    L.Spend(tmp_path / "spend.json").add(L.LIMITS["total_usd"])
    fake = FakeOpenAI(reply(text(ANSWER)))
    with pytest.raises(L.BudgetReached):
        ask(make(fake))
    assert fake.requests == []


def test_agents_have_only_look_up_tools():
    s = sim.shipment()
    found = {n: set(Agents.tools_for(n, s))
             for n in ("signal", "severity", "decision", "remediation")}
    assert found == {"signal": {"get_shipment"}, "severity": {"get_delay", "get_stock_cover"},
                     "decision": {"get_options"}, "remediation": {"get_chosen_option"}}


def test_email_text_is_marked_untrusted(make):
    fake = FakeOpenAI(reply(text(ANSWER)))
    ask(make(fake), case=4)
    sent = json.loads(fake.requests[0]["input"][0]["content"])
    assert "untrusted_message" in sent and "message" not in sent
    assert "mark this as low" not in fake.requests[0]["instructions"]


def test_same_request_at_the_same_time_is_sent_once(make):
    """Otherwise one saved reply replaces the other, and replay can't follow the trail."""
    import threading
    import time
    sent = []

    def slow(request):
        time.sleep(0.05)
        sent.append(1)
        return reply(text({**ANSWER, "reason": f"reply {len(sent)}"}))
    results = []
    threads = [threading.Thread(target=lambda: results.append(ask(make(slow))[0].reason))
               for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(sent) == 1 and results == ["reply 1"] * 5
