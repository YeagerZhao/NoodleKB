"""Shared, side-effect-free H2 protocol over checked Section evidence and drafts.

The caller is responsible for durable state, leases and authorization. This
module never reads files, calls a provider, or grants publication permission.
"""
from copy import deepcopy
from hashlib import sha256

from .generation_contracts import _parse, canonical_hash, checked_plan
from .generation_delivery import checked_delivery_atom
from .generation_planning import SECTION_PLAN_VERSION, SectionAtom, SectionLecturePlan, compiled_atoms
from .generation_quality import _check_candidate_report
from .generation_planning import GoalSectionLecturePlan
from .generation_workflow_v4 import (REVIEW_RULES, LECTURE_FIGURE_POLICY, LECTURE_FIGURE_RULES,
                                     BlockPatchBatch, apply_patch_batch, atom_output_schema,
                                     checked_first_review, first_review_schema,
                                     comparison_review_rules, first_review_input, patch_request, repair_targets,
                                     restrict_patch_evidence, writing_scope)
from .generation_render import render_note
from .generation_contracts import Review, rejected


H2_VERSION = "host-note-candidate-v1"
H2_VERSION_V4 = "host-note-candidate-v2"
V4_REPAIR_RULES = ("Verify only the concrete issues against the supplied same-source excerpts. "
                   "Return only the exact requested block patches and hashes; no new claims without "
                   "evidence and no second review. Each patch has only atom_key, block_key, base_sha256, "
                   "markdown and evidence_ids. If insufficient evidence, omit the patch.")


def _scope(material):
    return {key:material[key] for key in ("file_id","revision_id","view_id","material_hash")}


def _bodies(progress, plan):
    adopted = progress.get("atoms", {})
    return [deepcopy(adopted[x["atom_key"]]) for x in compiled_atoms(plan)]


def _review_input(material, plan, progress):
    atoms=_bodies(progress,plan)
    rendered=render_note(plan,atoms,material,advisory=True)
    return {
        "material":material,"plan":plan,
        "blocks":[{"atom_key":a["atom_key"],"blocks": [
            {"block_key":b["block_key"],"evidence_ids":b["evidence_ids"]} for b in a["blocks"]]} for a in atoms],
        "markdown":rendered["markdown"],
        "candidate_sha256":sha256(rendered["markdown"].encode("utf8")).hexdigest(),
    }


def next_candidate_step(material, progress):
    """Return the next deterministic input; limits and identity are enforced outside."""
    phase=progress.get("phase","plan")
    v4 = progress.get("protocol_version") == H2_VERSION_V4
    rules = None
    schema = None
    scoped = v4 and material.get("scoped_output_contract") == "scoped-output-v1"
    if phase=="complete":
        return None
    if phase=="plan":
        payload={"material":material}
        if scoped and material.get("lecture_figure_policy") == LECTURE_FIGURE_POLICY:
            rules = LECTURE_FIGURE_RULES
        kind, contract = "plan", GoalSectionLecturePlan if v4 else SectionLecturePlan
    else:
        plan=checked_plan(progress["plan"],material)
        if plan.get("version") != SECTION_PLAN_VERSION:
            rejected("HOST_INVALID_STAGE","宿主候选仅支持固定 Section 格式。")
        if phase=="draft":
            existing=progress.get("atoms",{})
            missing=[x for x in compiled_atoms(plan) if x["atom_key"] not in existing]
            if not missing:
                rejected("HOST_INVALID_STAGE","没有尚未起草的 Section。")
            task=missing[0]
            ids=set(task["evidence_ids"])
            payload={"task":task, "source":_scope(material),
                     "units":[u for u in material["units"] if u["unit_id"] in ids]}
            if v4:
                payload.update(writing_scope(plan, task))
                rules = ("Write a concise independent Chinese study note only for the fixed goal. "
                         "Use only supplied primary and shared evidence, preserve conditions and terminology, "
                         "and return exact task blocks. Related headings define boundaries, not evidence. "
                         "Format a specific gap as goal_id/block_key: precise missing fact.")
            if scoped:
                schema = atom_output_schema(SectionAtom,task,payload["units"])
                required = set((task.get("goal") or {}).get("required_figure_ids", []))
                figures = [{"visual_id":v["visual_id"],"kind":v["type"],"caption":v.get("caption","")}
                           for v in material.get("visuals",[]) if v["visual_id"] in required and v["visual_id"] in ids]
                if figures:
                    payload["required_figures_for_this_task"] = figures
                    from .generation_figure_assets import PROMPT
                    rules += " " + PROMPT
            kind, contract = "draft", SectionAtom
        elif phase=="review":
            payload = (first_review_input(plan, _bodies(progress, plan), material)
                       if v4 else _review_input(material, plan, progress))
            rules = (REVIEW_RULES + comparison_review_rules(material) + " Use rule_id needs_source for concrete uncertainty. "
                     "Return empty evidence_ids.") if v4 else None
            if scoped:
                schema = first_review_schema(_bodies(progress,plan))
                rules += " Copy location as exactly one block_key from the schema; no headings or prose."
            kind, contract = "review", Review
        elif phase == "local_verify_repair" and v4:
            bodies = _bodies(progress, plan)
            targets = repair_targets(plan, bodies, progress["review"])
            payload = {"review_sha256": canonical_hash(progress["review"]),
                       "original_sha256": canonical_hash(bodies),
                       "targets": patch_request(targets, bodies, material)}
            kind, contract, rules = "local_verify_repair", BlockPatchBatch, V4_REPAIR_RULES
        else:
            rejected("HOST_INVALID_STAGE","未知宿主候选阶段。")
    step={"protocol_version":H2_VERSION_V4 if v4 else H2_VERSION,
          "kind":kind,"source":_scope(material), "input":payload,
          "output_schema":schema if schema is not None else contract.model_json_schema()}
    if rules:
        step["rules"] = rules
    return step|{"input_sha256":canonical_hash(step)}


def adopt_candidate_step(material, progress, expected_hash, response):
    """Validate only the current step. Caller atomically persists updated progress."""
    step=next_candidate_step(material,progress)
    if step is None or step["input_sha256"]!=expected_hash:
        rejected("HOST_INVALID_STAGE","宿主结果与当前冻结输入不匹配。")
    phase=step["kind"]
    v4 = step["protocol_version"] == H2_VERSION_V4
    if phase=="plan":
        response = _parse(GoalSectionLecturePlan if v4 else SectionLecturePlan, response).model_dump()
        plan=checked_plan(response,material)
        if v4 and material.get("scoped_output_contract") == "scoped-output-v1":
            from .generation_atomic_parallel import _bind_required_figures
            _bind_required_figures(plan["sections"])
            plan=checked_plan(plan,material)
        if plan.get("version")!=SECTION_PLAN_VERSION:
            rejected("HOST_INVALID_STAGE","宿主候选仅支持固定 Section 格式。")
        return progress|{"plan":plan,"atoms":{},"phase":"draft"}
    if phase=="draft":
        task=step["input"]["task"]
        atom=checked_delivery_atom(response,task,material)
        atoms=progress["atoms"]|{atom["atom_key"]:atom}
        return progress|{"atoms":atoms,
                         "phase":"review" if len(atoms)==len(compiled_atoms(progress["plan"])) else "draft"}
    atoms=_bodies(progress,progress["plan"])
    if v4:
        if phase == "review":
            report = checked_first_review(response, atoms)
            targets = repair_targets(progress["plan"], atoms, report)
            progress = progress | {"review": report, "review_input_sha256": expected_hash,
                                   "review_has_blockers": not report["passed"] or any(
                                       i["severity"] == "blocker" for i in report["issues"])}
            if targets:
                return progress | {"phase": "local_verify_repair"}
        else:
            batch = _parse(BlockPatchBatch, response)
            selected = repair_targets(progress["plan"], atoms, progress["review"])
            scope = restrict_patch_evidence(selected, step["input"]["targets"])
            originals = atoms
            original_sha256 = canonical_hash(originals)
            atoms, ledger = apply_patch_batch(progress["plan"], originals, material, scope, batch.patches)
            changed = {before["atom_key"]: before for before, after in zip(originals, atoms, strict=True)
                       if before != after}
            progress = progress | {"atoms": {a["atom_key"]: a for a in atoms},
                                   "repair": {"input_sha256": expected_hash, "original_sha256": original_sha256,
                                              "original_atoms": changed, "ledger": ledger,
                                              "ledger_sha256": canonical_hash(ledger)}}
        digest = canonical_hash({"source": _scope(material), "plan": progress["plan"], "atoms": atoms})
        return progress | {"phase": "complete", "candidate_sha256": digest}
    checked,error=_check_candidate_report(response,atoms,material)
    return progress|{"phase":"complete","review":checked,
                     "review_has_blockers":error is not None,
                     "candidate_sha256":step["input"]["candidate_sha256"]}


def render_host_delivery(service, material, current):
    """Render from the accepted drafts and immutable locally held assets only."""
    atoms = _bodies(current, current["plan"])
    rendered = render_note(current["plan"], atoms, material, advisory=True)
    if not (policy := current.get("delivery_policy")):
        return rendered
    from .generation_illustrations import attach_illustrations
    from .generation_reading_export import apply_reader_policy

    rendered = attach_illustrations(service, policy, current, rendered, material, atoms)
    return apply_reader_policy(rendered, policy)


def freeze_host_delivery(service, material, current):
    """Attach only existing authorized local crops. Never call MinerU from MCP."""
    from .generation_figure_assets import POLICY, freeze_assets
    from .generation_reading_export import READER_POLICY

    atoms = _bodies(current, current["plan"])
    rendered = render_note(current["plan"], atoms, material, advisory=True)
    policy = {"illustration_policy": POLICY, "reader_policy": READER_POLICY}
    assets = freeze_assets(service, None, {}, rendered, material, atoms, policy=POLICY)
    current = current | {"delivery_policy": policy, "illustration_assets": assets,
                         "reviewed_markdown_sha256": current["candidate_sha256"]}
    final = render_host_delivery(service, material, current)
    return current | {"candidate_sha256": sha256(final["markdown"].encode("utf8")).hexdigest()}
