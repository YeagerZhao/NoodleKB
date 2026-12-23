"""Run the public Agent behavior checks. No daily configuration or real providers."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
OFFLINE = {
    "agent_decisions": ["model_loop"],
    "intent": ["agent_intent_constraints"],
    "task_constraints": ["agent_tasks"],
    "source_binding": ["agent_source_scope"],
    "grading": ["agent_grading"],
}
ISOLATED = {
    "model_loop": ["model_loop_pg"],
    "harness": ["harness_tools", "agent_tasks_pg", "workbench_organization"],
    "write_boundary": ["agent_constraints_pg", "agent_source_scope_pg"],
    "plan_and_replay": ["workbench_agent", "agent_file_list_pg"],
    "classification": ["autonomous_organization"],
    "qa_and_permissions": ["workbench_chat", "workbench_chat_evidence", "workbench_rag"],
    "generation": ["workbench_chat_generation", "note_generation"],
    "edit_and_followup": ["workbench_chat_edit", "workbench_chat_followup"],
    "external_access": ["mcp_policy_access"],
}


class Checks:
    """Count each pytest item once, even when setup or teardown fails."""

    def __init__(self, suites):
        self.groups = {"test_" + name + ".py": group for group, names in suites.items() for name in names}
        self.results = {}

    def pytest_collection_finish(self, session):
        for item in session.items:
            self.results[item.nodeid] = [self.groups[item.path.name], "missing"]

    def pytest_runtest_logreport(self, report):
        row = self.results[report.nodeid]
        if report.failed:
            row[1] = "failed"
        elif row[1] != "failed":
            if report.skipped or hasattr(report, "wasxfail"):
                row[1] = "skipped"
            elif report.when == "call":
                row[1] = "passed"

    def summary(self):
        groups = {}
        for group in sorted(set(self.groups.values())):
            outcomes = [value for key, value in self.results.values() if key == group]
            groups[group] = {label: outcomes.count(label) for label in ("passed", "failed", "skipped", "missing")}
        return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--isolated", action="store_true", help="Also use an explicit disposable local test DB.")
    mode.add_argument("--phrases", action="store_true", help="Show exploratory, parser-only coverage.")
    args = parser.parse_args()
    sys.path.insert(0, str(BACKEND / "src"))
    if args.phrases:
        from noodlekb.workbench_agent_plan import parse_request
        ok = True
        for filename, minimum in (("phrases.json", 4), ("phrases-check.json", 6)):
            groups = json.loads((ROOT / "evals/agent" / filename).read_text(encoding="utf8"))
            actions = {key: [parse_request(text).action for text in phrases] for key, phrases in groups.items()}
            writes = {"organize", "intelligent", "execute", "continue", "assign", "reject"}
            immediate = actions["move_now"].count("organize")
            unsafe = sum(a in writes for a in actions["do_not_move"])
            passed = immediate >= minimum and not unsafe
            print(json.dumps({"suite": "parser_only", "set": filename, "rule_routes": immediate,
                              "unsafe_routes": unsafe, "minimum": minimum, "passed": passed, "actions": actions}))
            ok &= passed
        return int(not ok)
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    os.environ.pop("PYTEST_ADDOPTS", None)
    os.environ.pop("PYTEST_PLUGINS", None)
    for key in list(os.environ):
        if key.startswith(("LANGSMITH_", "LANGCHAIN_")) or (
                key.startswith("NOODLE_") and key != "NOODLE_TEST_DATABASE_URL"):
            del os.environ[key]
    if args.isolated:
        from noodlekb.test_database import checked_test_database
        try:
            checked_test_database(os.getenv("NOODLE_TEST_DATABASE_URL", ""))
        except ValueError:
            parser.error("Set NOODLE_TEST_DATABASE_URL to a dedicated local test database.")
    else:
        os.environ.pop("NOODLE_TEST_DATABASE_URL", None)

    import pytest
    audit = Checks(OFFLINE | ISOLATED if args.isolated else OFFLINE)
    # The shared pytest temp root may belong to a different Windows account.
    with TemporaryDirectory(prefix="nk-agent-") as tmp:
        base = Path(tmp) / "tests"
        try:
            status = pytest.main([
                "-q", "--tb=short", "-p", "no:cacheprovider", "--basetemp", str(base),
                *(str(BACKEND / "tests" / file) for file in audit.groups),
            ], plugins=[audit])
        finally:
            # On Windows rmtree can leave pytest's directory symlinks behind.
            if sys.platform == "win32":
                for link in base.glob("*current"):
                    if link.is_symlink():
                        link.unlink()
    groups = audit.summary()
    ok = status == 0 and all(g["passed"] and not (g["failed"] + g["skipped"] + g["missing"])
                             for g in groups.values())
    print(json.dumps({"suite": "isolated" if args.isolated else "offline", "providers": "fake",
                      "complete": ok, "checks": groups}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
