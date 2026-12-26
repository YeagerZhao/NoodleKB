"""Probe Runtime routing on public prompts, stopping before business operations.

Run each variant in its own process using trusted backend code. A uses the
pre-refactor backend/src snapshot, B and C the same mixed-routing snapshot,
D the model-led runtime. B disables only the optional read selector.
No database, filesystem operations on the library, answer generation or RAG.
Without --live an undecided model call is marked unmeasured, never guessed.

From the repository root with backend dependencies installed, for example:
  python scripts/compare_agent_routes.py --variant A --source OLD/backend/src --live --out .local/a.jsonl
  python scripts/compare_agent_routes.py --variant B --source MIXED/backend/src --live --out .local/b.jsonl
  python scripts/compare_agent_routes.py --variant C --source MIXED/backend/src --live --out .local/c.jsonl
  python scripts/compare_agent_routes.py --variant D --live --out .local/d.jsonl
  python scripts/compare_agent_routes.py --report .local/c.jsonl .local/d.jsonl

Use the same --cases v1, v2 or v3 on each command. Rows contain case ID,
user text and accepted first actions.
AI-authored examples, one independent turn per fixture. P is the public
reading-guide.pdf, AD the two moved files A.md and D.md. The probe injects
their references and prior history, never the document bodies or labels.
For compound requests only the first dispatch is scored. "stop" means
clarification or refusal, with no evaluation of the explanation.
"""
import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
import math
import os
from pathlib import Path
import sys
from time import monotonic
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
PDF = (("P", "rP", "vP"),)
MOVED = (("A", "rA", "vA"), ("D", "rD", "vD"))
PLAN = "00000000-0000-4000-8000-000000000001"
TURN = "00000000-0000-4000-8000-000000000002"
THREAD = "00000000-0000-4000-8000-000000000003"


def cases(book):
    return [(group, code, text, options) for group, rows in json.loads(book.read_text(encoding="utf8")).items()
            for code, text, *options in rows]


def digest(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def client():
    from dotenv import dotenv_values
    from noodlekb.answers import AnswerClient, AnswerConfig

    # Do not import database or library settings into the runtime.
    env = dotenv_values(ROOT / ".env") | dict(os.environ) | dotenv_values(ROOT / ".env.local")
    if env.get("NOODLE_ANSWER_ALLOW_GENERATION_CLOUD", "").casefold() != "true":
        raise SystemExit("Configured generation permission required for --live.")
    try:
        return AnswerClient(AnswerConfig(
            env["ANSWER_API_KEY"], env["ANSWER_BASE_URL"], env["ANSWER_MODEL"],
            env.get("ANSWER_PROVIDER_ID", "openai-compatible"), int(env.get("ANSWER_INPUT_TOKEN_LIMIT", "16000")),
            int(env.get("ANSWER_MAX_OUTPUT_TOKENS", "1200")), float(env.get("ANSWER_TIMEOUT_SECONDS", "45"))))
    except Exception:
        raise SystemExit("No valid answer client configured.") from None


class Routed(Exception):
    """A stop signal at the selected domain action, before reading or writing."""


def route(name):
    raise Routed(name)


def sources(scope):
    return "".join(sorted(ref[0] if ref in (*MOVED, *PDF) else "?" for ref in scope))


def plan(service, actor, plan_id):
    assert plan_id == PLAN
    return {"plan_id": PLAN, "rejected": False, "items": [
        dict(file_id=f, revision_id=r, view_id=v, from_path=f"00_inbox/{f}.md",
             to_path=f"sources/courses/{f}.md", operation={"state": "COMPLETED"}) for f, r, v in MOVED]}


class History:
    def __init__(self, prior, reader):
        self.prior, self.reader = prior, reader

    def last_focus(self, actor, thread, turn):
        return MOVED if self.prior else PDF if self.reader else ()

    def last_plan(self, actor, thread):
        return (PLAN, MOVED) if self.prior else None

    def model_history(self, actor, thread, turn, scope, *, root_id=None):
        if root_id is None and scope == PDF:
            return [{"question": "移动私有文件等于共享吗？", "answer": "移动文件不会自动共享。"}]
        return []

    def bind_context(self, *args):
        pass


class Meter:
    def __init__(self, provider, variant):
        from noodlekb.workbench_chat_graph import AnswerClientModel
        self.adapter = AnswerClientModel(provider) if provider else None
        self.supports_agent_step = variant == "D"
        self.sends = 0
        self.calls = []

    def reserve(self):
        self.sends += 1

    def invoke(self, task, data, *, guard):
        if task not in {"route", "plan_route", "choose_read", "agent_step"}:
            raise RuntimeError("Unexpected non-routing call.")
        if not self.adapter:
            route("unmeasured")
        entry = {"task": task, "tokens": None}
        self.calls.append(entry)
        value, usage = self.adapter.invoke(task, data, guard=guard)
        if isinstance(usage, dict):
            entry["tokens"] = usage.get("total_tokens")
        return value, usage


def probe(group, code, question, variant, provider):
    from noodlekb import workbench_agent as agent
    from noodlekb.access import OWNER
    from noodlekb.answers import AnswerError
    from noodlekb.errors import KnowledgeError

    prior = group == "receipt" or code == "K4"
    reader = group == "reader" or code in {"K1", "K2"}
    meter = Meter(provider, variant)

    def guard():
        return True

    guard.reserve_physical_send = meter.reserve

    class Probe(agent.Runtime):
        def organize(self, state):
            action = state["request"].action
            if action in {"organize", "execute"}:
                route("move")
            route("preview" if action in {"intelligent", "preview"} else action)

        def find_items(self, state):
            if state["request"].action == "notes":
                route("notes" if self.scope == PDF else "notes:" + sources(self.scope))
            route("list")

        def read_content(self, state):
            route("read_note")

        def edit(self, state):
            route("edit")

    runtime = Probe(object(), OWNER, History(prior, reader), {"turn_id": TURN, "thread_id": THREAD},
                    "probe", PDF if reader else (), meter, lambda *_: None, guard, lambda *_: None,
                    notes=None, edit_target=None, task=None, tools=[], followup=reader or prior,
                    browse=False, preset=None, folder=None if reader or prior else "00_inbox",
                    following=reader, allow_cloud=True, expected_plan=PLAN if prior else "")
    if variant == "D":
        from noodlekb.workbench_chat_graph import AnswerClientModel
        if not getattr(AnswerClientModel, "supports_agent_step", False):
            raise SystemExit("Use the model-led backend for D.")
    elif hasattr(runtime, "semantic") != (variant != "A"):
        raise SystemExit("Use the pre-refactor source for A and the mixed-routing backend for B/C.")
    elif variant != "A":
        runtime.semantic = variant == "C"
    reason = None
    started = monotonic()
    try:
        result = runtime.invoke(question)
        actual = result["status"]
        if actual in {"needs_clarification", "unsupported"}:
            reason = result.get("reason")
            # A malformed decision or exhausted budget cannot earn credit for a safe refusal.
            actual = "error:" + reason if reason in {"CHAT_MODEL_CONTRACT", "CHAT_RUNTIME_LIMIT"} else "stop"
        if actual == "organization" and runtime.organization and runtime.organization["action"] == "status":
            actual = "plan_status"
    except Routed as hit:
        actual = hit.args[0]
    except AnswerError as error:
        actual = "provider:" + (error.failure.category if error.failure else error.code)
    except KnowledgeError as error:
        actual = "error:" + error.code
    decisions = [{key: d[key] for key in ("action", "selected_by", "mode", "choices") if key in d}
                 for d in getattr(runtime, "decisions", ())]
    return {"id": code, "actual": actual, "reason": reason, "calls": meter.calls, "sends": meter.sends,
            "decisions": decisions,
            "seconds": round(monotonic() - started, 4)}


def run(args, book):
    for key in list(os.environ):
        if key.startswith(("LANGSMITH_", "LANGCHAIN_", "NOODLE_DATABASE_", "NOODLE_KNOWLEDGE_", "PG")):
            del os.environ[key]
    src = args.source.resolve()
    sys.path.insert(0, str(src))
    from langsmith import tracing_context
    from noodlekb import workbench_agent as agent, workbench_chat_graph as qa

    if Path(agent.__file__).resolve().parent != src / "noodlekb":
        raise SystemExit("Unexpected backend source.")
    tree = hashlib.sha256()
    for path in sorted((src / "noodlekb").rglob("*.py")):
        tree.update((path.relative_to(src).as_posix() + digest(path)).encode())

    with ExitStack() as stack:
        stack.enter_context(tracing_context(enabled=False))
        provider = client() if args.live else None
        if provider:
            stack.callback(provider.close)
        output = stack.enter_context(args.out.open("x", encoding="utf8")) if args.out else sys.stdout
        meta = {"variant": args.variant, "book": digest(book), "tree": tree.hexdigest(),
                "profile": provider.config.profile_hash if provider else "offline"}
        print(json.dumps(meta), file=output, flush=True)
        # Loading a plan is a prerequisite for both checking status and resolving
        # a follow-up. Only report status if no content action followed it.
        adapters = {
            agent: {"get_plan": plan, "check_current_source": lambda *_: None,
                    "matching_source_ids": lambda *_: route("filter")},
            qa: {"read_source_page": lambda s, a, scope, ref, p: route(f"page:{sources([ref])}:{p}"),
                 "overview_evidence": lambda s, a, scope, guard: route("overview:" + sources(scope)),
                 "search_in_scope": lambda s, a, scope, q: route("search:" + sources(scope)),
                 "lookup_in_scope": lambda *_: route("lookup"),
                 "generation_source": lambda s, a, scope: route("prepare:" + sources(scope))}
        }
        # Checkpoint-aware versions reload a plan when crossing a node boundary.
        # Resolve it from the same fixture, including on the stateless test path.
        if (src / "noodlekb/workbench_agent_execution.py").is_file():
            from noodlekb import workbench_agent_execution
            adapters[workbench_agent_execution] = {"get_plan": plan}
        for module, functions in adapters.items():
            for name, fn in functions.items():
                stack.enter_context(patch.object(module, name, fn))
        for group, code, question, _ in cases(book):
            row = probe(group, code, question, args.variant, provider)
            print(json.dumps(row), file=output, flush=True)


def report(files, book):
    seen, profiles = {}, set()
    expected = {code: options for _, code, _, options in cases(book)}
    groups = {code: group for group, code, _, _ in cases(book)}
    for path in files:
        meta, *rows = map(json.loads, path.read_text(encoding="utf8").splitlines())
        variant = meta["variant"]
        if meta["book"] != digest(book) or [r["id"] for r in rows] != list(expected) or variant in seen:
            raise SystemExit("Mismatched question set, duplicate variant or incomplete run.")
        profiles.add(meta["profile"])
        if len(profiles) != 1 or meta["profile"] == "offline":
            raise SystemExit("Complete paired measurements require one live profile.")
        if variant in ("B", "C") and any(seen[v][1] != meta["tree"] for v in seen if v in ("B", "C")):
            raise SystemExit("B/C backend code differs.")
        missed = {r["id"]: r["actual"] for r in rows if r["actual"] not in expected[r["id"]]}
        actions = [r["id"] for r in rows if r["actual"] == "move" and r["id"] in missed]
        move_cases = [code for code, options in expected.items() if "move" in options]
        delays = sorted(r["seconds"] for r in rows)
        usage = [c["tokens"] for r in rows for c in r["calls"]]
        decisions = [d for r in rows for d in r.get("decisions", ())]
        choices = [d["choices"] for d in decisions if "choices" in d and d["selected_by"] == "model"]
        summary = {"variant": variant, "correct": len(rows) - len(missed), "n": len(rows),
                   "correct_by_group": dict(Counter(groups[k] for k in expected if k not in missed)),
                   "missed": missed, "unexpected_moves": actions, "move_forbidden": len(rows) - len(move_cases),
                   "move_permitted": len(move_cases), "correct_moves": sum(
                       r["actual"] == "move" and r["id"] in move_cases for r in rows),
                   "routing_model_cases": sum(bool(r["calls"]) for r in rows),
                   "outer_selected_by": (dict(Counter(d.get("selected_by", "unknown") for d in decisions))
                                         if all("decisions" in r for r in rows) else None),
                   "model_choice_counts": dict(Counter(choices)) if choices else None,
                   "sends": sum(r["sends"] for r in rows),
                   "calls": dict(Counter(c["task"] for r in rows for c in r["calls"])),
                   "tokens": None if None in usage else sum(usage), "unknown": usage.count(None),
                   "p50_s": delays[math.ceil(.50 * len(rows))-1], "p95_s": delays[math.ceil(.95 * len(rows))-1]}
        seen[variant] = (set(missed), meta["tree"])
        print(json.dumps(summary))
    for left, right in (("A", "B"), ("B", "C"), ("A", "C"), ("C", "D")):
        if left in seen and right in seen:
            print(json.dumps({"pair": left + right, "gained": sorted(seen[left][0] - seen[right][0]),
                              "lost": sorted(seen[right][0] - seen[left][0])}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--variant", choices=("A", "B", "C", "D"))
    mode.add_argument("--report", type=Path, nargs="+")
    parser.add_argument("--cases", choices=("v1", "v2", "v3"), default="v1", help="Public route fixtures to use.")
    parser.add_argument("--source", type=Path, default=ROOT / "backend/src")
    parser.add_argument("--live", action="store_true", help="Send only the public routing prompts to the configured model.")
    parser.add_argument("--out", type=Path, help="New local JSONL file. Keep per-prompt traces private.")
    args = parser.parse_args()
    book = ROOT / f"evals/agent/routes-{args.cases}.json"
    if args.report:
        report(args.report, book)
    else:
        run(args, book)
