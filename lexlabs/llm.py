"""The only file that calls OpenAI.

Every reply is saved, tied to the exact request and the run number. Three modes:
  replay  use saved replies only, and never call OpenAI
  live    use a saved reply if there is one, otherwise call OpenAI and save the reply
  fresh   always call OpenAI, and replace the saved reply
"""
import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ValidationError

from . import ROOT, RULES
from .orchestrator import AgentFailed

AI, LIMITS = RULES["ai"], RULES["limits"]
RECORDINGS = ROOT / "tests" / "recordings"
KEEP = ("model", "status", "incomplete_details", "output", "usage")  # what we save of a reply
SPEND_FILE = ROOT / "runs" / "spend.json"


class MissingRecording(Exception):
    """Replay mode has no saved reply for this exact request and run."""


class BudgetReached(Exception):
    """All live runs together have reached the spending limit."""


def cost_usd(usage: dict) -> float:
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0
    return ((usage["input_tokens"] - cached) * AI["price_in"] + cached * AI["price_cached_in"]
            + usage["output_tokens"] * AI["price_out"]) / 1_000_000


@dataclass
class Meter:
    """Adds up the time and cost of one scenario."""
    seconds: float = 0
    usd: float = 0
    calls: int = 0
    tokens: int = 0

    def check(self):
        if self.seconds > LIMITS["scenario_seconds"] or self.usd > LIMITS["scenario_usd"]:
            raise AgentFailed(f"over the limit: {self.seconds:.0f}s, ${self.usd:.2f}")

    def add(self, seconds: float, usage: dict):
        self.seconds += seconds
        self.usd += cost_usd(usage)
        self.tokens += usage["input_tokens"] + usage["output_tokens"]
        self.calls += 1


class Spend:
    """What all live calls have cost so far, kept in a file between runs."""
    lock = threading.Lock()

    def __init__(self, path: Path = SPEND_FILE):
        self.path = path

    def total(self) -> float:
        return json.loads(self.path.read_text())["usd"] if self.path.exists() else 0.0

    def add(self, usd: float):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"usd": self.total() + usd}))

    def check(self):
        with self.lock:
            if self.total() >= LIMITS["total_usd"]:
                raise BudgetReached(f"${self.total():.2f} spent, limit ${LIMITS['total_usd']}")


_path_locks: dict[Path, threading.Lock] = {}
_path_locks_lock = threading.Lock()


def _lock_for(path: Path) -> threading.Lock:
    """Two scenarios can make the same request at once. The second waits and uses the saved reply."""
    with _path_locks_lock:
        return _path_locks.setdefault(path, threading.Lock())


_client = None
_client_lock = threading.Lock()


def send_to_openai(request: dict) -> dict:
    global _client
    with _client_lock:
        if _client is None:
            from dotenv import load_dotenv
            from openai import OpenAI
            load_dotenv(ROOT / ".env")
            _client = OpenAI(timeout=120)
    return _client.responses.create(**request).model_dump(mode="json", exclude_none=True)


@dataclass
class Tool:
    about: str
    run: object  # takes the shipment id, returns something JSON can hold


@dataclass
class Answer:
    result: BaseModel
    steps: list = field(default_factory=list)  # [(tool name, arguments, what it returned)]


class LLM:
    def __init__(self, mode="replay", trial=1, meter=None, send=send_to_openai,
                 folder: Path = RECORDINGS, spend: Spend | None = None):
        if mode not in ("replay", "live", "fresh"):
            raise ValueError(mode)
        self.mode, self.trial, self.send, self.folder = mode, trial, send, folder
        self.meter, self.spend = meter or Meter(), spend or Spend()

    def _call(self, agent: str, request: dict) -> dict:
        self.meter.check()
        key = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()[:20]
        path = self.folder / f"{agent}-{key}-run{self.trial}.json"
        with _lock_for(path):
            if self.mode != "fresh" and path.exists():
                saved = json.loads(path.read_text())
            elif self.mode == "replay":
                raise MissingRecording(f"{path.name}: the prompt, model or data changed. "
                                       "Make new recordings with --live.")
            else:
                self.spend.check()
                start = time.monotonic()
                response = self.send(request)
                saved = {"seconds": round(time.monotonic() - start, 3),
                         "response": {k: response[k] for k in KEEP if k in response}}
                self.spend.add(cost_usd(response["usage"]))
                self.folder.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(saved))
        self.meter.add(saved["seconds"], saved["response"]["usage"])
        return saved["response"]

    def ask(self, agent: str, instructions: str, message: str, shape: type[BaseModel],
            tools: dict[str, Tool]) -> Answer:
        """Let the model use its tools until it answers in the given shape."""
        hiscenario = [{"role": "user", "content": message}]
        steps = []
        while True:
            request = {
                "model": AI["model"], "instructions": instructions, "input": hiscenario,
                "reasoning": {"effort": AI["effort"]},
                "max_output_tokens": AI["max_output_tokens"],
                # Keep nothing at OpenAI, so we carry the model's reasoning ourselves.
                "store": False, "include": ["reasoning.encrypted_content"],
                "text": {"format": {"type": "json_schema", "name": shape.__name__,
                                    "strict": True, "schema": shape.model_json_schema()}},
                "tools": [{"type": "function", "name": name, "description": t.about,
                           "strict": True,
                           "parameters": {"type": "object",
                                          "properties": {"shipment_id": {"type": "string"}},
                                          "required": ["shipment_id"],
                                          "additionalProperties": False}}
                          for name, t in tools.items()],
            }
            response = self._call(agent, request)
            if response.get("status") != "completed":
                raise AgentFailed(f"{agent}: reply was {response.get('status')}")
            calls = [o for o in response["output"] if o["type"] == "function_call"]
            if not calls:
                return Answer(self._read(agent, response, shape), steps)
            hiscenario = hiscenario + response["output"]
            for call in calls:
                if len(steps) >= LIMITS["max_tool_calls"]:
                    raise AgentFailed(f"{agent}: too many tool calls")
                output = self._run_tool(tools, call)
                steps.append((call["name"], call["arguments"], output))
                hiscenario.append({"type": "function_call_output", "call_id": call["call_id"],
                                "output": json.dumps(output)})

    @staticmethod
    def _run_tool(tools: dict[str, Tool], call: dict):
        try:
            return tools[call["name"]].run(json.loads(call["arguments"])["shipment_id"])
        except (KeyError, ValueError) as e:
            return {"error": f"bad tool call: {e}"}

    @staticmethod
    def _read(agent: str, response: dict, shape: type[BaseModel]) -> BaseModel:
        parts = [p for o in response["output"] if o["type"] == "message" for p in o["content"]]
        if any(p["type"] == "refusal" for p in parts):
            raise AgentFailed(f"{agent}: the model refused")
        text = "".join(p["text"] for p in parts if p["type"] == "output_text")
        try:
            return shape.model_validate_json(text)
        except ValidationError as e:
            raise AgentFailed(f"{agent}: answer had the wrong shape") from e
