"""Versioned, pure writing/review/repair projections shared by both adapters."""
from collections import Counter
from copy import deepcopy
import re
from typing import Any

from pydantic import Field

from .errors import KnowledgeError
from .generation_contracts import Contract, Review, _parse, canonical_hash, rejected
from .generation_delivery import checked_delivery_atom
from .generation_planning import Id, UnitId, compiled_atoms
from .generation_render import _atomic_body

WORKFLOW_VERSION = "generation-workflow-v4-a1"
REVIEW_RULES = (
    "Review the planned learning goals, the clean draft, and confirmed missing drafts only. "
    "A citation alone does not satisfy a learning goal. Do not infer factual verification "
    "from fluent prose. Mark a concrete uncertainty as needs_source, not as a proven error. "
    "Do not require a citation for every extracted fragment or target a draft that does not exist. "
    "Use the exact atom_key and block_key shown in each draft label. Use rule_id "
    "missing_learning_goal for an absent must-cover point, needs_source for concrete uncertainty, "
    "and essential_condition for a missing premise. Do not treat style or omitted auxiliary citations "
    "as blockers; use auxiliary_citation or style for those findings. Return an empty evidence_ids list; no source IDs are available in this stage."
)


COMPARISON_POLICY = "comparison-evidence-v1"
FIGURE_BINDING_POLICY = "goal-figure-evidence-owner-v1"
LECTURE_FIGURE_POLICY = "lecture-learning-figures-v1"
LECTURE_FIGURE_RULES = (
    "For a lecture, choose required_figure_ids by the goal's must_cover points. "
    "Keep a figure when the learner needs its geometry, sequence, quantitative evidence or comparison "
    "to understand the point. Keep the necessary panels of a comparison together. "
    "The available figures are candidates; repeated examples, decoration and text already explained "
    "do not require an illustration. Prefer representative figures that teach a concept over "
    "repeating multiple similar intermediate steps on the same slide. An empty selection is valid for a textual goal. "
    "Use the source descriptions to decide; do not select by page number or a quota."
)
_COMPARISON = re.compile(r"\b(?:best|outperform\w*|state.of.the.art|ensemble|benchmark|rank\w*|BLEU)\b|最佳|最优|超过|领先|集成|排名|第一", re.I)

def comparison_review_rules(material):
    if material.get("comparison_policy") != COMPARISON_POLICY:
        return ""
    return (" For a ranking or comparative result with a missing or inconsistent task, metric, direction, "
            "comparison group (such as single model versus ensemble), or source scope, mark the concrete "
            "block needs_source and describe the missing qualifier. Do not mark a correctly qualified "
            "comparison or a simple numerical result as suspicious solely for containing a number.")


def atom_output_schema(contract, task, units):
    schema = contract.model_json_schema()
    allowed = sorted({u["unit_id"] for u in units})
    properties = schema.get("properties", {})
    properties["atom_key"]["enum"] = [task["atom_key"]]
    for component in schema.get("$defs", {}).values():
        props = component.get("properties", {})
        if "block_key" in props and "evidence_ids" in props:
            props["block_key"]["enum"] = list(task["block_keys"])
            props["evidence_ids"]["items"]["enum"] = allowed
            props["evidence_ids"]["uniqueItems"] = True
    return schema


def first_review_schema(bodies):
    schema = Review.model_json_schema()
    properties = schema["$defs"]["ReviewIssue"]["properties"]
    properties["atom_key"]["enum"] = [a["atom_key"] for a in bodies]
    properties["location"]["enum"] = sorted({b["block_key"] for a in bodies for b in a["blocks"]})
    properties["location"]["description"] = "Exact block_key only: never include the atom ID, a heading, or explanatory text."
    return schema


def checked_first_review(payload, bodies):
    report = _parse(Review, payload).model_dump()
    allowed = {a["atom_key"]: {b["block_key"] for b in a["blocks"]} for a in bodies}
    keys = report["checked_atom_keys"]
    if len(keys) != len(allowed) or set(keys) != set(allowed):
        rejected("GENERATION_INVALID_REVIEW", "Review must account for each draft.")
    for issue in report["issues"]:
        atom = issue["atom_key"]
        location = issue["location"]
        alternatives = allowed.get(atom, ())
        if location not in alternatives and location.startswith(atom + "/"):
            exact = location[len(atom)+1:].split(maxsplit=1)[0] if location[len(atom)+1:].strip() else ""
            if exact in alternatives:
                issue["location"] = exact
        if issue["location"] not in alternatives or issue["evidence_ids"]:
            rejected("GENERATION_INVALID_REVIEW", "First review may only cite known draft locations, not source IDs.")
    return report


def repair_targets(plan, bodies, report, *, limit=8, unit_limit=24, char_limit=24000):
    """Bound first-review leads; source reads stay in the same scoped task."""
    tasks = {t["atom_key"]: t for t in compiled_atoms(plan)}
    known = {(a["atom_key"], b["block_key"]): b for a in bodies for b in a["blocks"]}
    grouped = {}
    if report:
        actionable = {"needs_source", "missing_learning_goal", "factual_error", "essential_condition"}
        for issue in report["issues"]:
            key = issue["atom_key"], issue["location"]
            optional = issue["rule_id"] in {"auxiliary_citation", "style"}
            if key in known and not optional and (issue["rule_id"] in actionable or issue["severity"] == "blocker"):
                grouped.setdefault(key, []).append(issue)
    for atom in bodies:
        task = tasks[atom["atom_key"]]
        goal = task.get("goal")
        if not goal:
            continue
        for block in atom["blocks"]:
            key = atom["atom_key"], block["block_key"]
            prefix = goal["goal_id"] + "/" + block["block_key"] + ":"
            for gap in atom.get("gaps", []):
                if not gap.startswith(prefix) or len(gap[len(prefix):].strip()) < 12 or key in grouped:
                    continue
                grouped[key] = [{"rule_id": "needs_source", "severity": "warning", "atom_key": key[0],
                                 "location": key[1], "evidence_ids": [],
                                 "evidence": gap[len(prefix):].strip(), "suggestion": "Verify this reported gap."}]
                break
    targets = {}
    ordered = sorted(grouped.items(), key=lambda pair: not any(
        issue["severity"] == "blocker" for issue in pair[1]))
    for key, issues in ordered[:limit]:
        task = tasks[key[0]]
        allowed = task["evidence_ids"]
        active = [i for i in known[key]["evidence_ids"] if i in allowed]
        rank = list(dict.fromkeys(active + allowed))[:unit_limit]
        targets[key] = {"issues": issues, "evidence_ids": rank, "char_limit": char_limit,
                        "read_source": any(i["rule_id"] in {"needs_source", "factual_error",
                            "essential_condition", "missing_learning_goal"} or i["severity"] == "blocker" for i in issues)}
    return targets


class BlockPatch(Contract):
    atom_key: Id
    block_key: Id
    base_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    markdown: str = Field(min_length=1, max_length=100000)
    evidence_ids: list[UnitId] = Field(min_length=1, max_length=1000)


class BlockPatchBatch(Contract):
    # Keep malformed individual JSON items available for per-block rejection.
    patches: list[Any] = Field(default_factory=list, max_length=16)


def writing_scope(plan, task, reader_sections=None):
    """Only identify adjacent, explicit dependency, or overlapping sections."""
    sections = plan["sections"]
    index = next(i for i, s in enumerate(sections) if s["section_key"] == task["section_key"])
    evidence = set(task["evidence_ids"])
    related = []
    for i, section in enumerate(sections):
        key = section["section_key"]
        if i == index:
            continue
        relations = []
        if abs(i - index) == 1:
            relations.append("adjacent")
        if key in task["requires_sections"]:
            relations.append("prerequisite")
        if task["section_key"] in section["requires_sections"]:
            relations.append("dependent")
        if any(evidence.intersection(t["primary_unit_ids"] + t["shared_unit_ids"]) for t in section["tasks"]):
            relations.append("shared_boundary")
        if relations:
            related.append({"section_key": key, "title": section["title"], "question": section["question"],
                            "relations": relations})
    return {"section_context": {"title": task["section_title"], "question": task["question"],
                                "tasks": task["section_tasks"]},
            "reader_sections": (reader_sections or {}).get(task["atom_key"], {}),
            "related_sections": related, "writing_projection_version": WORKFLOW_VERSION}


def _clean_block(markdown):
    from .generation_reading_export import FENCE

    cleaned, fence = [], None
    for line in _atomic_body(markdown.strip()).splitlines():
        opening = FENCE.match(line)
        if opening:
            token = opening.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not line[len(token):].strip():
                fence = None
            cleaned.append(line)
        elif fence is not None or not re.fullmatch(
                r"\s*<!-- noodlekb-figure:(?:single|page):[\w-]+ -->\s*", line):
            cleaned.append(line)
    return "\n".join(cleaned)


def first_review_input(plan, bodies, material, failures=()):
    tasks = compiled_atoms(plan)
    by_key = {body["atom_key"]: body for body in bodies}
    titles = (material or {}).get("atomic_reader_sections", {})
    lines = ["# " + plan["title"]]
    for task in tasks:
        key = task["atom_key"]
        if key not in by_key:
            continue
        lines.extend(["", "## " + task["title"]])
        for block in by_key[key]["blocks"]:
            bk = block["block_key"]
            lines.extend(["", f"[{key}/{bk}]", "", _clean_block(block["markdown"])])
    missing_keys = {key for failure in failures for key in failure["atom_keys"]}
    return {
        "plan": {"title": plan["title"], "sections": [{
            "section_key": s["section_key"], "title": s["title"], "question": s["question"],
            **({"goal": {k: deepcopy(v) for k, v in s["goal"].items() if k in ("goal_id", "must_cover")}}
               if s.get("goal") else {}),
            "tasks": [{"atom_key": t["atom_key"], "title": t["title"],
                       "sections": [item["title"] for item in titles.get(t["atom_key"], {}).values()]}
                      for t in s["tasks"]]} for s in plan["sections"]],
            "omissions": list(dict.fromkeys(plan.get("omissions", {}).values()))},
        "markdown": "\n".join(lines).rstrip() + "\n",
        "missing_drafts": [{"atom_key": t["atom_key"], "title": t["title"]} for t in tasks
                           if t["atom_key"] in missing_keys and t["atom_key"] not in by_key],
    }


def patch_request(targets, bodies, material):
    """Use backend-approved targets and evidence, never model-provided read scope."""
    by_id = {u["unit_id"]: u for u in material["units"]}
    originals = {(a["atom_key"], b["block_key"]): b for a in bodies for b in a["blocks"]}
    result = []
    remaining = 48000
    for (atom, block), spec in targets.items():
        budget = min(remaining, spec.get("char_limit", 24000))
        units = []
        order = spec["evidence_ids"]
        original = originals[atom, block]
        if material.get("comparison_policy") == COMPARISON_POLICY and any(
                issue["rule_id"] in {"needs_source", "essential_condition", "factual_error"}
                for issue in spec["issues"]) and _COMPARISON.search(" ".join(
                    [original["markdown"], *(issue.get("evidence", "") for issue in spec["issues"])])):
            # Rank only already approved evidence. Do not fetch other pages or
            # trust any source ID suggested by the first review.
            active = set(original["evidence_ids"])
            def prioritize(unit_id):
                unit = by_id[unit_id]
                kind = unit.get("kind", "").casefold()
                table = "table" in kind or bool(re.search(r"\b(?:table|表)\s*\d", unit["text"][:250], re.I))
                return (not table, unit_id not in active)
            order = sorted(order, key=prioritize)
        for i in order if spec.get("read_source", True) else ():
            unit = by_id[i]
            cost = len(unit["text"])
            if cost > budget:
                continue
            units.append(deepcopy(unit))
            budget -= cost
            remaining -= cost
        result.append({"atom_key": atom, "block_key": block,
                       "base_sha256": canonical_hash(originals[atom, block]),
                       "original": deepcopy(originals[atom, block]), "issues": deepcopy(spec["issues"]),
                       "units": units})
    return result


def restrict_patch_evidence(targets, requests):
    return {(r["atom_key"], r["block_key"]): {
        "evidence_ids": list(dict.fromkeys(r["original"]["evidence_ids"] +
                                          [u["unit_id"] for u in r["units"]]))}
        for r in requests if (r["atom_key"], r["block_key"]) in targets}



def rebuild_frozen_blocks(originals, ledger):
    """Replay stored decisions only, without running the adoption logic again."""
    bodies = {a["atom_key"]: deepcopy(a) for a in originals}
    used = set()
    for row in ledger:
        if row["status"] != "adopted":
            continue
        key = row["atom_key"], row["block_key"]
        if key in used or key[0] not in bodies:
            rejected("GENERATION_INVALID_REPAIR", "Frozen patch identity does not match.")
        used.add(key)
        body = bodies[key[0]]
        index = next((i for i, b in enumerate(body["blocks"]) if b["block_key"] == key[1]), None)
        replacement = row["replacement"]
        if (index is None or canonical_hash(body["blocks"][index]) != row["original_sha256"]
                or replacement["block_key"] != key[1] or canonical_hash(replacement) != row["result_sha256"]):
            rejected("GENERATION_INVALID_REPAIR", "Frozen block bytes do not match.")
        body["blocks"][index] = deepcopy(replacement)
    return [bodies[a["atom_key"]] for a in originals]


def apply_patch_batch(plan, originals, material, targets, payloads):
    """Each rejection is local. A failed patch is never written before rollback."""
    tasks = {t["atom_key"]: t for t in compiled_atoms(plan)}
    bodies = {a["atom_key"]: deepcopy(a) for a in originals}
    keys = [(p.get("atom_key"), p.get("block_key")) if isinstance(p, dict)
            and isinstance(p.get("atom_key"), str) and isinstance(p.get("block_key"), str)
            else (None, None) for p in payloads]
    counts = Counter(keys)
    ledger = []
    for key, wire in zip(keys, payloads, strict=True):
        atom, block = key
        if key not in targets or counts[key] != 1:
            ledger.append({"atom_key": atom, "block_key": block, "status": "rejected",
                           "reason": "out_of_scope" if key not in targets else "duplicate"})
            continue
        body = bodies[atom]
        index = next(i for i, b in enumerate(body["blocks"]) if b["block_key"] == block)
        original_hash = canonical_hash(body["blocks"][index])
        row = {"atom_key": atom, "block_key": block, "original_sha256": original_hash}
        try:
            patch = _parse(BlockPatch, wire)
            if patch.base_sha256 != original_hash or not set(patch.evidence_ids) <= set(targets[key]["evidence_ids"]):
                rejected("GENERATION_INVALID_PATCH", "Patch base or evidence is outside the frozen request.")
            updated = {"block_key": block, "markdown": patch.markdown, "evidence_ids": patch.evidence_ids}
            candidate = deepcopy(body)
            candidate["blocks"][index] = updated
            checked_delivery_atom(candidate, tasks[atom], material)
        except KnowledgeError as exc:
            ledger.append(row | {"status": "rejected", "reason": exc.code})
            continue
        bodies[atom] = candidate
        ledger.append(row | {"status": "adopted", "result_sha256": canonical_hash(updated),
                             "replacement": updated})
    for atom, block in targets.keys() - counts.keys():
        ledger.append({"atom_key": atom, "block_key": block, "status": "rejected", "reason": "missing"})
    return [bodies[a["atom_key"]] for a in originals], sorted(
        ledger, key=lambda row: (row["atom_key"] or "", row["block_key"] or ""))
