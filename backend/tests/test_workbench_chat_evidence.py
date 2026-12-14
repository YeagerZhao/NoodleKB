"""D1a: selected candidates, exact PDF pages, and independent evidence spans."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from noodlekb.access import Actor, OWNER
from noodlekb.errors import KnowledgeError
from noodlekb.parsing.pdf import normalize_blocks
from noodlekb.workbench_chat_evidence import read_source_page, search_in_scope
from test_pdf_ingest import FIXTURES, FakeParser, complete
from test_read_access import app_for, create_client, grant

KEYS = ("file_id", "revision_id", "view_id")
A = ("file-a", "rev-a", "view-a")
B = ("file-b", "rev-b", "view-b")


def source_key(document):
    return tuple(document[key] for key in KEYS)


class Fixture:
    index_profile = SimpleNamespace(hash="fixed", tokenizer=None)
    answer_token_counter = None
    rows = [{"block_id": "table", "text": "Orchid Table 2 BLEU 41.8"},
            {"block_id": "body", "text": "Orchid section 6.1 BLEU 41.0"}]

    def __init__(self):
        self.calls = []

    def search(self, query, **kwargs):
        self.calls.append(("search", query, kwargs))
        return {"matches": [{**dict(zip(KEYS, A, strict=True)), "locator": {"page": 8, "block_id": row["block_id"]},
                             "chunk_id": row["block_id"], "text": row["text"]} for row in self.rows],
                "index_profile_hash": "fixed"}

    def read_revision(self, **kwargs):
        self.calls.append(("read", kwargs))
        return {**dict(zip(KEYS, A, strict=True)), "page": 8, "page_count": 11, "blocks": self.rows}


def test_model_free_search_and_same_page_citations(monkeypatch):
    service = Fixture()
    monkeypatch.setattr("noodlekb.qa_state.check_retrieval_scope", lambda *args: None)
    monkeypatch.setattr("noodlekb.qa_state._candidate_is_current", lambda *args: True)
    result = search_in_scope(service, Actor("reader"), (B, A, A), "Orchid")
    hits = result["evidence"]
    assert [hit["evidence_id"] for hit in hits] == ["E1", "E2"]
    assert [hit["locator"]["parts"][0]["block_id"] for hit in hits] == ["table", "body"]
    assert all(hit["locator"]["page"] == 8 and source_key(hit) == A for hit in hits)
    assert service.calls[0][2] == {"top_k": 5, "actor": Actor("reader", selected_retrieval=(A, B)),
                                   "mode": "lexical", "allow_cloud": False, "allow_rerank_cloud": False}
    assert len(service.calls) == 2  # Pinned page read reused by both independent spans.
    packed = search_in_scope(service, OWNER, (A,), "Orchid", budget=1)
    assert packed == {"evidence": [], "ranked_hit_count": 2, "budget_limited": True}


def test_pg_repeated_pdf_labels_leave_room_for_other_evidence(database, roots):
    class Slides(FakeParser):
        def download(self, url, page_count, policy):
            self._call("download", policy)
            return normalize_blocks([
                *[{"type": "text", "text": "Link distance minimum", "page_idx": 0} for _ in range(6)],
                {"type": "text", "text": "Link distance minimum", "page_idx": 1},
                {"type": "text", "text": "Link distance maximum", "page_idx": 1},
            ], page_count)

    with TestClient(app_for(database, roots)) as client:
        service = client.app.state.service
        (roots[0] / "slides.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
        doc = complete(service, Slides(), service.sync_pdf("slides.pdf", allow_cloud=True)["job_id"])
        service.index_documents()
        hits = search_in_scope(service, OWNER, (source_key(doc),), "Link distance")["evidence"]
        assert len(hits) == 3
        assert {(h["locator"]["page"], h["quote"]) for h in hits} == {
            (1, "Link distance minimum"), (2, "Link distance minimum"), (2, "Link distance maximum")}
        assert len(service.search("Link distance", mode="lexical")["matches"]) == 5

        from test_hybrid_search import SyntheticEmbeddings
        from noodlekb.rag_search import search_knowledge
        provider = SyntheticEmbeddings(service)
        provider.install()
        provider.vectors = {"maximum": (0.9, 0.1)}
        service.index_embeddings(allow_cloud=True)
        result, trace = search_knowledge(service, "Link distance")
        assert len(trace["matches"]) == 5
        pages = {hit["locator"]["page"] for hit in trace["matches"]}
        assert len(result["results"]) == len(pages)
        assert all(row["text"] == "Link distance minimum" for row in result["results"])


def test_rejects_empty_pre_scoped_or_unexpected_hits():
    service = Fixture()
    for actor, selected in ((OWNER, ()), (replace(OWNER, fixed_retrieval=A), (B,))):
        with pytest.raises(KnowledgeError) as error:
            search_in_scope(service, actor, selected, "Orchid")
        assert error.value.code == "WORKBENCH_SCOPE_INVALID"
    assert not service.calls
    with pytest.raises(KnowledgeError) as error:
        search_in_scope(service, OWNER, (B,), "Orchid")
    assert error.value.code == "ANSWER_EVIDENCE_CHANGED"
    assert [call[0] for call in service.calls] == ["search"]


def test_explicit_read_is_pinned_and_validates_page():
    service = Fixture()
    assert read_source_page(service, OWNER, (A,), A, 8)["blocks"][0]["locator"]["block_id"] == "table"
    assert service.calls[-1][1] == {**dict(zip(KEYS, A, strict=True)), "page": 8, "actor": OWNER}
    for sources, selected, page, code in (
        ((A,), B, 8, "WORKBENCH_SCOPE_INVALID"),
        ((A,), A, True, "INVALID_RANGE"),
        ((A,), A, 9, "ANSWER_EVIDENCE_CHANGED"),
    ):
        with pytest.raises(KnowledgeError) as error:
            read_source_page(service, OWNER, sources, selected, page)
        assert error.value.code == code


def test_pg_scope_before_ranking_and_stale_is_not_no_matches(database, roots, monkeypatch):
    with TestClient(app_for(database, roots)) as client:
        service = client.app.state.service
        items = []
        for name, words in (("a", "orchid red"), ("b", "orchid blue"), ("c", "orchid " * 20)):
            (roots[0] / f"{name}.md").write_text(f"# Fixture\n\n{words}\n", encoding="utf-8")
            items.append(service.sync_markdown(f"{name}.md"))
        a, b, c = map(source_key, items)
        service.index_documents()
        from noodlekb import bm25_retrieval
        original = bm25_retrieval.score_bm25
        candidates = []

        def observe(frequencies, terms):
            candidates.append(set(frequencies))
            return original(frequencies, terms)

        monkeypatch.setattr(bm25_retrieval, "score_bm25", observe)
        hits = search_in_scope(service, OWNER, (a, b), "orchid")["evidence"]
        assert {source_key(hit) for hit in hits} == {a, b}
        full = service.search("orchid")
        hidden = {row["chunk_id"] for row in full["matches"] if source_key(row) == c}
        assert hidden and candidates[0].isdisjoint(hidden)
        assert hidden <= candidates[1]
        (roots[0] / "a.md").write_text("# Fixture\n\norchid revised\n", encoding="utf-8")
        latest = source_key(service.sync_markdown("a.md"))
        with pytest.raises(KnowledgeError) as error:
            search_in_scope(service, OWNER, (latest,), "orchid")
        assert error.value.code == "WORKBENCH_INDEX_NOT_READY"
        service.index_documents()
        with pytest.raises(KnowledgeError) as error:
            search_in_scope(service, OWNER, (a, b), "orchid")
        assert error.value.code == "WORKBENCH_SCOPE_CHANGED"
        assert "revised" in search_in_scope(service, OWNER, (latest,), "orchid")["evidence"][0]["quote"]


def test_pg_fixed_pdf_page_after_new_revision_and_revocation(database, roots):
    with TestClient(app_for(database, roots)) as client:
        service = client.app.state.service
        path = roots[0] / "lecture.pdf"
        raw = (FIXTURES / "source/reading-guide.pdf").read_bytes()
        path.write_bytes(raw)

        class DistinctSpans(FakeParser):
            def download(self, url, page_count, policy):
                self._call("download", policy)
                return normalize_blocks([
                    {"type": "text", "text": "Orchid Table 2 BLEU 41.8", "page_idx": 0},
                    {"type": "text", "text": "Orchid section 6.1 BLEU 41.0", "page_idx": 0},
                ], page_count)

        old = complete(service, DistinctSpans(), service.sync_pdf("lecture.pdf", allow_cloud=True)["job_id"])
        old_key = source_key(old)
        create_client(client, "d1-reader")
        grant(client, "d1-reader", old)
        actor = Actor("d1-reader")
        service.index_documents()
        read = read_source_page(service, actor, (old_key,), old_key, 1)
        assert {block["quote"] for block in read["blocks"]} == {row["text"] for row in Fixture.rows}
        assert len({block["locator"]["block_id"] for block in read["blocks"]}) == 2
        path.write_bytes(raw + b"\n% revision two\n")
        new = service.sync_pdf("lecture.pdf", allow_cloud=False)
        assert new["revision_id"] != old["revision_id"]
        assert read_source_page(service, actor, (old_key,), old_key, 1) == read
        with pytest.raises(KnowledgeError) as error:
            search_in_scope(service, actor, (old_key,), "orchid")
        assert error.value.code == "WORKBENCH_SCOPE_CHANGED"
        grant(client, "d1-reader", old, allowed=False)
        with pytest.raises(KnowledgeError) as error:
            read_source_page(service, actor, (old_key,), old_key, 1)
        assert error.value.code == "FILE_NOT_FOUND"
