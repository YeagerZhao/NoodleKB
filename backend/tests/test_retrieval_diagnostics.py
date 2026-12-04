"""Fact coverage cannot hide parse gaps or invent absent historical ranks."""
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def diagnosis(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location("retrieval_diagnostic_test", scripts / "diagnose_retrieval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_parse_gap_still_counts_in_original_fact_denominator(diagnosis):
    reference = {"source_id": "a", "quote": "maximum margin", "locator": {"kind": "markdown_lines", "start_line": 1, "end_line": 1}}
    hit = {"file_id": "file-a", "text": "maximum margin", "locator": {"line_start": 1, "line_end": 1}}
    question = {"necessary_fact_groups": [
        {"alternatives": [reference]},
        {"alternatives": [reference | {"projection_status": "PARSE_GAP"}]},
    ]}
    result = diagnosis.coverage(question, [hit], {"file-a": "a"}, 5)
    assert result["group_ranks"] == [1, None]
    assert result["necessary_groups"] == 2 and result["recall"] == .5
    assert result["hit"] == 1 and result["complete"] is False


def test_no_fact_question_is_not_perfect_evidence_coverage(diagnosis):
    result = diagnosis.coverage({"necessary_fact_groups": []}, [], {}, 5)
    assert result["recall"] is None and result["complete"] is None


def test_saved_top_five_never_implies_historical_top_twenty(diagnosis, tmp_path):
    artifact = tmp_path / "history.json"
    artifact.write_text(json.dumps({"dataset_sha256": "dataset", "index_profile_hash": "profile",
                                   "mode": "vector", "questions": [{"id": "q", "hits": []}]}), encoding="utf-8")
    rows = diagnosis.history_rows([artifact], "dataset", "profile", SimpleNamespace())
    assert rows["q", "vector"]["saved_top_k"] == 5
    assert rows["q", "vector"]["top20_available"] is False
    assert rows["q", "vector"]["artifact_sha256"] == hashlib.sha256(artifact.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="differs"):
        diagnosis.history_rows([artifact], "other-dataset", "profile", SimpleNamespace())
