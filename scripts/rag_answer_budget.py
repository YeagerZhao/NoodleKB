"""Cumulative generation experiment accounting; no credentials or raw prompts in ledger."""
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit
import math

from noodlekb.answers import AnswerClient
if __package__:
    from .rag_experiment_state import atomic_json, digest, exclusive, read_json
else:
    from rag_experiment_state import atomic_json, digest, exclusive, read_json

LIMITS = {"attempts": 100, "yuan_estimate": 10.0}
# Official Flash peak USD prices; 8 CNY/USD is a conservative budget conversion, not an FX quote.
INPUT_YUAN_PER_MILLION, OUTPUT_YUAN_PER_MILLION = 2.4, 9.6


class AnswerBudget:
    def __init__(self, path):
        self.path = Path(path)

    def initialize(self):
        with exclusive(self.path):
            if self.path.exists():
                raise ValueError("generation_budget_exists")
            atomic_json(self.path, {"version": 1, "limits": LIMITS, "events": []})

    def state(self):
        state = read_json(self.path)
        if state.get("version") != 1 or state.get("limits") != LIMITS or not isinstance(state.get("events"), list):
            raise ValueError("generation_budget_invalid")
        for event in state["events"]:
            if event.get("status") not in {"pending", "ok", "failed"}:
                raise ValueError("generation_budget_invalid")
            value = event.get("yuan_estimate")
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("generation_budget_invalid")
        return state

    def reserve(self, *, fingerprint, estimate, phase, reserve_attempts=45, reserve_yuan=4.5):
        with exclusive(self.path):
            state = self.state()
            if (len(state["events"]) + 1 + reserve_attempts > LIMITS["attempts"]
                or sum(e["yuan_estimate"] for e in state["events"]) + estimate + reserve_yuan > LIMITS["yuan_estimate"]):
                raise ValueError("generation_budget_exhausted")
            number = len(state["events"])
            state["events"].append({"status": "pending", "fingerprint": fingerprint, "phase": phase,
                                    "preflight_yuan": estimate, "yuan_estimate": estimate, "usage": "unknown"})
            atomic_json(self.path, state)
            return number

    def finish(self, number, *, seconds, usage="unknown", error=None):
        with exclusive(self.path):
            state = self.state(); event = state["events"][number]
            if event["status"] != "pending":
                raise ValueError("generation_budget_completion_invalid")
            event.update(status="failed" if error else "ok", seconds=seconds, usage=usage, error=error)
            if isinstance(usage, dict):
                incoming, outgoing = usage.get("prompt_tokens"), usage.get("completion_tokens")
                if type(incoming) is int and incoming >= 0 and type(outgoing) is int and outgoing >= 0:
                    event["yuan_estimate"] = (incoming * INPUT_YUAN_PER_MILLION + outgoing * OUTPUT_YUAN_PER_MILLION) / 1_000_000
            atomic_json(self.path, state)

    def summary(self):
        events = self.state()["events"]
        return {"attempts": len(events), "failed": sum(e["status"] == "failed" for e in events),
                "yuan_estimate": sum(e["yuan_estimate"] for e in events),
                "usage_complete": all(isinstance(e["usage"], dict) and type(e["usage"].get("prompt_tokens")) is int
                                      and type(e["usage"].get("completion_tokens")) is int for e in events),
                "seconds": sum(e.get("seconds", 0) for e in events)}


class BudgetedAnswerClient(AnswerClient):
    def __init__(self, config, budget, *, phase, reserve_attempts=45, reserve_yuan=4.5, transport=None):
        if (config.provider_id != "deepseek" or config.model != "deepseek-flash"
                or urlsplit(config.base_url).hostname != "api.deepseek.com"):
            raise ValueError("generation_experiment_price_requires_official_flash")
        super().__init__(config, transport=transport)
        self.budget, self.phase = budget, phase
        self.reserve_attempts, self.reserve_yuan = reserve_attempts, reserve_yuan

    def generate(self, messages, *, before_send):
        event, started, result = None, None, None
        estimate = ((sum(len(m["content"].encode("utf-8")) for m in messages) + 128) * INPUT_YUAN_PER_MILLION
                    + self.config.max_output_tokens * OUTPUT_YUAN_PER_MILLION) / 1_000_000
        def permit():
            nonlocal event, started
            if before_send() is False:
                return False
            event = self.budget.reserve(fingerprint=digest({"profile": self.config.profile_hash, "messages": messages}),
                estimate=estimate, phase=self.phase, reserve_attempts=self.reserve_attempts, reserve_yuan=self.reserve_yuan)
            started = perf_counter()
            if before_send() is False:
                return False
            return True
        try:
            result = super().generate(messages, before_send=permit)
            return result
        finally:
            if event is not None:
                self.budget.finish(event, seconds=perf_counter()-started, usage=result.usage if result else "unknown",
                                   error=None if result else "generation_request_or_validation_failed")
