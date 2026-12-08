"""Deterministically set Section task boundaries before any writing call."""
from copy import deepcopy

from .generation_contracts import canonical_hash, rejected
from .generation_planning import SECTION_PLAN_VERSION, checked_section_plan, compiled_atoms

SECTION_TASK_POLICY_VERSION = "section-writing-budget-v1"


def _unique_block_key(original, occupied):
    suffix_number = 2
    while True:
        suffix = f"-{suffix_number}"
        candidate = original[:64 - len(suffix)] + suffix
        if candidate not in occupied:
            return candidate
        suffix_number += 1


def _group_task(section, tasks, source_order):
    first = tasks[0]
    if len(tasks) == 1:
        title = first["title"]
    elif len(tasks) == len(section["tasks"]):
        title = section["title"]
    else:
        combined = " / ".join(task["title"] for task in tasks)
        title = combined if len(combined) <= 256 else first["title"]

    primary = {unit for task in tasks for unit in task["primary_unit_ids"]}
    shared = {unit for task in tasks for unit in task["shared_unit_ids"]} - primary
    reserved = {block for task in tasks for block in task["block_keys"]}
    used, block_keys, mapping = set(), [], []
    for task in tasks:
        blocks = []
        for original in task["block_keys"]:
            key = original if original not in used else _unique_block_key(original, reserved | used)
            used.add(key)
            block_keys.append(key)
            blocks.append({"old_block_key": original, "new_block_key": key})
        mapping.append({"old_atom_key": task["atom_key"], "new_atom_key": first["atom_key"], "blocks": blocks})
    return {"atom_key": first["atom_key"], "title": title,
            "primary_unit_ids": sorted(primary, key=source_order.__getitem__),
            "shared_unit_ids": sorted(shared, key=source_order.__getitem__),
            "block_keys": block_keys}, mapping


def _compile_partition(section, groups, source_order):
    normalized = [_group_task(section, group, source_order) for group in groups]
    tasks = [task for task, _ in normalized]
    compiled = compiled_atoms({"version": SECTION_PLAN_VERSION, "sections": [section | {"tasks": tasks}]})
    return tasks, compiled, [mapping for _, mapping in normalized]


def _assess(assess_budget, task, material):
    result = assess_budget(task, material)
    if not isinstance(result, dict) or any(type(result.get(key)) is not bool for key in ("fits_input", "fits_output")):
        rejected("GENERATION_INVALID_SECTION_BUDGET", "任务预算评估须明确提供输入和输出是否容纳。")
    return deepcopy(result)


def _limits(budget):
    return {reason for flag, reason in (("fits_input", "input_budget"), ("fits_output", "output_budget"))
            if not budget[flag]}


def _greedy_groups(section, source_order, material, assess_budget, split_reasons):
    tasks = section["tasks"]
    groups, current = [], [tasks[0]]
    for index, task in enumerate(tasks[1:], start=1):
        candidate = [*current, task]
        # Include all siblings in the writing budget. At this point, later
        # source tasks still appear as individual declarations.
        provisional = [*groups, candidate, *([later] for later in tasks[index + 1:])]
        _, compiled, _ = _compile_partition(section, provisional, source_order)
        limits = _limits(_assess(assess_budget, compiled[len(groups)], material))
        if limits:
            split_reasons.update(limits)
            groups.append(current)
            current = [task]
        else:
            current = candidate
    return [*groups, current]


def _require_single_fits(section, task, exceeded):
    dimensions = "、".join(label for code, label in (
        ("input_budget", "输入"), ("output_budget", "输出")) if code in exceeded)
    rejected("GENERATION_SECTION_TASK_BUDGET_EXCEEDED",
             f"Section {section['section_key']} 的原任务 {task['atom_key']} 超出{dimensions}预算，不能继续按原任务边界拆分。")


def _prepare_section(section, source_order, material, assess_budget):
    groups = [section["tasks"]]
    tasks, compiled, mapping = _compile_partition(section, groups, source_order)
    whole_budget = _assess(assess_budget, compiled[0], material)
    split_reasons = _limits(whole_budget)
    budgets = [whole_budget]
    if split_reasons:
        if len(groups[0]) == 1:
            _require_single_fits(section, tasks[0], split_reasons)
        groups = _greedy_groups(section, source_order, material, assess_budget, split_reasons)
        while True:
            tasks, compiled, mapping = _compile_partition(section, groups, source_order)
            budgets = [_assess(assess_budget, task, material) for task in compiled]
            failed = [(index, _limits(budget)) for index, budget in enumerate(budgets) if _limits(budget)]
            if not failed:
                break
            # Grouping the remaining siblings may change the actual input.
            # Split a failing group only at its last original boundary.
            for index, exceeded in failed:
                if len(groups[index]) > 1:
                    split_reasons.update(exceeded)
                    groups[index:index + 1] = [groups[index][:-1], groups[index][-1:]]
                    break
            else:
                index, exceeded = failed[0]
                _require_single_fits(section, tasks[index], exceeded)

    reasons = sorted(split_reasons)
    return tasks, {"section_key": section["section_key"], "whole_section_budget": whole_budget,
                   "split_reasons": reasons, "groups": [
                       {"atom_key": task["atom_key"], "budget": budget,
                        "split_reasons": reasons, "mapping": group_map}
                       for task, budget, group_map in zip(tasks, budgets, mapping, strict=True)]}


def prepare_section_tasks(plan, material, assess_budget):
    """Return a checked plan and a deterministic budget/mapping record."""
    checked = checked_section_plan(plan, material)
    source_order = {unit["unit_id"]: index for index, unit in enumerate(material["units"])}
    records = []
    for section in checked["sections"]:
        tasks, record = _prepare_section(section, source_order, material, assess_budget)
        section["tasks"] = tasks
        records.append(record)
    final = checked_section_plan(checked, material)
    return final, {"policy_version": SECTION_TASK_POLICY_VERSION,
                   "original_plan_sha256": canonical_hash(plan), "final_plan_sha256": canonical_hash(final),
                   "sections": records}
