"""Frozen page ownership must survive JSON object key reordering at publication."""
import json

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_atomic_outline import ATOMIC_OUTLINE_VERSION, checked_atomic_outline
from noodlekb.generation_atomic_parallel import compile_outline


def test_mixed_optional_heading_and_page_number_replay_without_relaxing_evidence():
    material = {"page_count": 2, "units": [
        {"unit_id": "p1-b1", "page": 1, "kind": "text", "text": "Learning content."},
        {"unit_id": "p2-b2", "page": 2, "kind": "heading", "text": "Optional"},
        {"unit_id": "p2-b3", "page": 2, "kind": "page_number", "text": "2"},
    ]}
    frozen = checked_atomic_outline({
        "version": ATOMIC_OUTLINE_VERSION, "title": "Notes",
        "atomics": [{"title": "Example", "question": "What happened?", "start_index": 0}],
    }, material, omissions={"p2-b3": "Layout", "p2-b2": "Explicit optional prose"})
    plan, _ = compile_outline(frozen, material)
    # JSONB preserves list order but can reorder object keys.
    persisted = json.loads(json.dumps(frozen, sort_keys=True))
    assert list(persisted["omissions"]) == ["p2-b2", "p2-b3"]
    omitted = persisted["page_allocation"][1]["omissions"]
    assert [item["unit_id"] for item in omitted] == ["p2-b3", "p2-b2"]
    assert compile_outline(persisted, material)[0] == plan

    omitted[0]["reason"] = "Altered reason"
    with pytest.raises(KnowledgeError) as rejected:
        compile_outline(persisted, material)
    assert rejected.value.code == "GENERATION_INVALID_PLAN"
