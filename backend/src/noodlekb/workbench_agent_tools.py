"""Shape business results for the workbench loop without exposing them to the model."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ToolResult:
    outcome: dict  # Full result for the workbench, including any citations and attachments.
    observation: dict  # Only this projection can be included in another model decision.
    plan: dict | None


def adapt_result(step, result, *, scope_size, related_notes) -> ToolResult:
    """Keep IDs, source bodies, paths and generated content out of observations."""
    action, mode = step["action"], step.get("mode")
    outcome = result.get("outcome", {"status": "organization"})
    status = outcome["status"]
    plan = result.get("plan")
    if ((action == "search_knowledge" or mode == "overview") and related_notes is not None
            and status in {"answered", "partial", "insufficient"}):
        outcome = dict(outcome, items=related_notes)

    observation = dict({k: v for k, v in step.items() if k not in {"instruction", "keywords"}}, status=status)
    if outcome.get("limitations"):
        observation["limitations"] = outcome["limitations"]
    if status == "insufficient" and outcome.get("reason") in {
        "no_evidence", "evidence_budget", "invalid_or_missing_citations", "model_found_no_support"
    }:
        observation["reason"] = outcome["reason"]
    if "supplement_cited" in outcome:
        observation["supplement_cited"] = outcome["supplement_cited"]
    retrieval = outcome.get("retrieval", {})
    if "status" in retrieval:
        receipt = dict(status=retrieval["status"], index_complete=retrieval.get("complete", False))
        if result.get("coverage"):
            receipt["questions"] = [dict(id=q["id"], status=q["status"]) for q in result["coverage"]]
        observation["retrieval"] = receipt

    if plan is not None:
        items = plan["items"]
        observation.update(count=len(items), moved=sum(
            item.get("operation", {}).get("state") == "COMPLETED" for item in items))
    elif mode == "filter" and status == "organization":
        observation["count"] = scope_size
    elif action == "find_items" and "items" in outcome:
        items = outcome["items"]
        observation.update(count=len(items["entries"]), has_more=items["has_more"])
    elif "note_content" in outcome:
        note = outcome["note_content"]
        observation.update(version=note["version"], truncated=note["truncated"])
    elif "matches" in outcome:
        observation["count"] = len(outcome["matches"])
    elif "evidence" in outcome:
        observation["citations"] = len(outcome["evidence"])
        observation["sources"] = len({e["file_id"] for e in outcome["evidence"]})
    return ToolResult(outcome, observation, plan)
