"""Production BM25 scope and preparation-cache cases in an isolated test DB."""

import pytest

from noodlekb import bm25_retrieval
from noodlekb.access import OWNER
from noodlekb.folder_sync import sync_folder
from noodlekb.indexing import index_documents
from test_lexical_search import lexical_service, put, reader


def candidates(service, query="needle", *, actor=OWNER, prefix=None, kind=None):
    return bm25_retrieval.bm25_candidates(service, query, prefix, kind, 20, actor)


def test_complete_authorized_pool_statistics_are_scoped(lexical_service, monkeypatch):
    service, knowledge = lexical_service
    visible = put(service, knowledge, "course/visible.md", "# Needle\nneedle allowed evidence.")
    nonmatching = put(service, knowledge, "course/nonmatching.md", "# Weather\nweather filler only.")
    hidden = put(service, knowledge, "course/hidden.md", "# Needle\n" + "needle private " * 100)
    outside = put(service, knowledge, "outside.md", "# Needle\nneedle outside the directory.")
    index_documents(service)
    access, actor = reader(service, visible)
    for saved in (nonmatching, outside):
        access.set_grant(actor.client_id, saved["file_id"], saved["revision_id"], saved["view_id"], True)
    recorded = []
    scoring = bm25_retrieval.score_bm25

    def capture(documents, terms):
        result = scoring(documents, terms)
        recorded.append(result[1])
        return result

    monkeypatch.setattr(bm25_retrieval, "score_bm25", capture)
    restricted = candidates(service, actor=actor, prefix="course/", kind="MARKDOWN")
    assert {hit["file_id"] for hit in restricted} == {visible["file_id"]}
    assert recorded[-1]["document_count"] == 2
    assert recorded[-1]["document_frequency"]["needle"] == 1
    candidates(service, prefix="course")
    assert recorded[-1]["document_count"] == 3
    assert recorded[-1]["document_frequency"]["needle"] == 2
    candidates(service, actor=actor)
    assert recorded[-1]["document_count"] == 3
    assert recorded[-1]["document_frequency"]["needle"] == 2
    candidates(service, actor=actor, kind="PDF")
    assert recorded[-1]["document_count"] == 0
    assert hidden["file_id"] not in {hit["file_id"] for hit in restricted}


def test_cache_reuses_preparation_but_revocation_and_disable_take_effect(lexical_service, monkeypatch):
    service, knowledge = lexical_service
    saved = put(service, knowledge, "visible.md", "# Needle\nneedle allowed evidence.")
    index_documents(service)
    access, actor = reader(service, saved)
    calls = []
    real_frequencies = bm25_retrieval.effective_frequencies

    def capture(*args):
        calls.append(True)
        return real_frequencies(*args)

    monkeypatch.setattr(bm25_retrieval, "effective_frequencies", capture)
    first = candidates(service, actor=actor)
    assert first and len(calls) == 1
    assert candidates(service, actor=actor) == first and len(calls) == 1
    access.set_grant(actor.client_id, saved["file_id"], saved["revision_id"], saved["view_id"], False)
    assert candidates(service, actor=actor) == []
    assert bm25_retrieval._cached_corpus.term_frequencies == {}
    access.set_grant(actor.client_id, saved["file_id"], saved["revision_id"], saved["view_id"], True)
    assert candidates(service, actor=actor) == first and len(calls) == 2
    access.set_enabled(actor.client_id, False)
    assert candidates(service, actor=actor) == []


def test_new_revision_replaces_cached_input_but_old_read_remains_pinned(lexical_service):
    service, knowledge = lexical_service
    old = put(service, knowledge, "guide.md", "# First\nneedle original evidence.")
    index_documents(service)
    first = candidates(service)
    assert first and first[0]["revision_id"] == old["revision_id"]
    old_fingerprint = bm25_retrieval._cached_corpus.fingerprint
    new = put(service, knowledge, "guide.md", "# New\nreplacement current evidence.")
    assert candidates(service) == []  # The new revision is not indexed yet.
    index_documents(service)
    assert candidates(service) == []
    replacement = candidates(service, "replacement")
    assert replacement and replacement[0]["revision_id"] == new["revision_id"]
    assert bm25_retrieval._cached_corpus.fingerprint != old_fingerprint
    assert "original" in service.read_revision(old["file_id"], revision_id=old["revision_id"], view_id=old["view_id"])["text"]


def test_moved_path_changes_tie_order_and_prefix_pool(lexical_service):
    service, knowledge = lexical_service
    first = put(service, knowledge, "a.md", "# Needle\nneedle identical evidence.")
    second = put(service, knowledge, "z.md", "# Needle\nneedle identical evidence.")
    index_documents(service)
    before = candidates(service)
    assert [hit["file_id"] for hit in before] == [first["file_id"], second["file_id"]]
    assert before[0]["score"] == pytest.approx(before[1]["score"])
    fingerprint = bm25_retrieval._cached_corpus.fingerprint
    (knowledge / "a.md").rename(knowledge / "zz.md")
    sync_folder(service)
    after = candidates(service)
    assert [hit["file_id"] for hit in after] == [second["file_id"], first["file_id"]]
    assert bm25_retrieval._cached_corpus.fingerprint != fingerprint
    assert candidates(service, prefix="a.md") == []
    assert {hit["file_id"] for hit in candidates(service, prefix="zz.md")} == {first["file_id"]}


def test_translated_terms_expand_the_same_local_or_pool(lexical_service):
    service, knowledge = lexical_service
    english = put(service, knowledge, "english.md", "# Classifier\nclassifier evidence.")
    chinese = put(service, knowledge, "chinese.md", "# 分类器\n分类器资料。")
    index_documents(service)
    assert {hit["file_id"] for hit in candidates(service, "classifier")} == {english["file_id"]}
    translated = bm25_retrieval.bm25_candidates(service, "classifier", None, None, 20, OWNER, translation="分类器")
    assert {hit["file_id"] for hit in translated} == {english["file_id"], chinese["file_id"]}


def test_identifier_at_term_cap_preserves_pg_phrase_admission(database, roots):
    from noodlekb.service import FileService
    from noodlekb.access import OWNER
    from noodlekb.bm25_retrieval import bm25_candidates
    service = FileService(database, *roots)
    service.start()
    try:
        saved = {}
        for name, body in [("both.md", "foo_bar"), ("one.md", "foo")]:
            (roots[0] / name).write_text("# Sample\n\n" + body, encoding="utf-8")
            saved[name] = service.sync_markdown(name)
        service.index_documents()
        terms = ["word" + chr(97+i//26) + chr(97+i%26) for i in range(63)]
        hits = bm25_candidates(service, " ".join(terms + ["foo_bar"]), None, None, 20, OWNER)
        assert [h["file_id"] for h in hits] == [saved["both.md"]["file_id"]]
    finally:
        service.stop()
