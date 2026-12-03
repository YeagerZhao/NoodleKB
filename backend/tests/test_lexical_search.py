from noodlekb import index_profiles
"""Real PostgreSQL cases for authorized lexical search and pinned evidence."""

from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noodlekb import indexing
from noodlekb.access import AccessService, Actor
from noodlekb.errors import KnowledgeError
from noodlekb.folder_sync import sync_folder
from noodlekb.indexing import index_documents
from noodlekb.models import FileRevision, KnowledgeChunk, ParseJob, ParsedView, SourceFile
from noodlekb.retrieval import search
from noodlekb.jobs import profile_hash
from noodlekb.parsing.mineru import MINERU_PROFILE
from noodlekb.service import FileService, PARSE_PROFILE_HASH
from test_pdf_ingest import FakeParser, complete, FIXTURES


@pytest.fixture
def lexical_service(database, roots):
    knowledge, data = roots
    service = FileService(database, knowledge, data)
    service.start()
    try:
        yield service, knowledge
    finally:
        service.stop()


def put(service, knowledge, path, body):
    target = knowledge / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8", newline="")
    return service.sync_markdown(path)


def reader(service, saved, name="reader"):
    access = AccessService(service, "test-only-owner-key-" * 2)
    access.create_client(name)
    access.set_grant(name, saved["file_id"], saved["revision_id"], saved["view_id"], True)
    return access, Actor(name)


def test_keyword_prefix_identifier_and_pinned_read(lexical_service):
    service, knowledge = lexical_service
    source = put(service, knowledge, "course/svm.md", "前言说明\r\n# 支持向量机\r\n\r\nSVM 使用支持向量确定分类边界。\r\n\r\n## 实现\r\nsync_markdown 登记版本。\r\n")
    put(service, knowledge, "course-other/hidden.md", "# Unrelated\nSVM copy.")
    assert search(service, "SVM")["matches"] == []  # Search never builds an index implicitly.
    built = index_documents(service)
    assert built["indexed_count"] == 2 and not built["errors"]
    matches = search(service, "ＳＶＭ", prefix="course")["matches"]
    assert matches and {row["file_id"] for row in matches} == {source["file_id"]}
    assert search(service, "SVM", prefix="cour")["matches"] == []
    assert search(service, "支持向量机", prefix="course")["matches"]
    assert search(service, "sync_markdown", prefix="course")["matches"]
    for match in matches:
        document = service.read_revision(**match["read_args"])
        assert match["revision_id"] == source["revision_id"] and match["view_id"] == source["view_id"]
        assert document["text"] == match["text"]
    assert index_documents(service)["unchanged_count"] == 2


def test_grants_before_ranking_revocation_and_fresh_output_check(lexical_service, monkeypatch):
    service, knowledge = lexical_service
    public = put(service, knowledge, "visible.md", "# SVM\nSVM permitted evidence.")
    hidden = put(service, knowledge, "hidden.md", "# SVM\n" + "SVM secret " * 30)
    index_documents(service)
    access, actor = reader(service, public)
    hits = search(service, "SVM", top_k=1, actor=actor)["matches"]
    assert [hit["file_id"] for hit in hits] == [public["file_id"]]
    assert hidden["file_id"] not in str(hits)
    original_read = service.read_revision

    def revoke_after_read(*args, **kwargs):
        result = original_read(*args, **kwargs)
        access.set_grant(actor.client_id, public["file_id"], public["revision_id"], public["view_id"], False)
        return result

    monkeypatch.setattr(service, "read_revision", revoke_after_read)
    assert search(service, "SVM", actor=actor)["matches"] == []
    monkeypatch.setattr(service, "read_revision", original_read)
    access.set_grant(actor.client_id, public["file_id"], public["revision_id"], public["view_id"], True)
    access.set_enabled(actor.client_id, False)
    assert search(service, "SVM", actor=actor)["matches"] == []


def test_current_revision_only_but_history_remains_readable(lexical_service):
    service, knowledge = lexical_service
    old = put(service, knowledge, "guide.md", "# Old\nSVM old evidence.")
    index_documents(service)
    access, actor = reader(service, old)
    new = put(service, knowledge, "guide.md", "# New\nSVM current evidence.")
    assert new["file_id"] == old["file_id"]
    assert search(service, "SVM")["matches"] == []
    assert index_documents(service)["indexed_count"] == 1
    assert search(service, "SVM", actor=actor)["matches"] == []
    assert "old evidence" in service.read_revision(old["file_id"], revision_id=old["revision_id"], actor=actor)["text"]
    access.set_grant(actor.client_id, new["file_id"], new["revision_id"], new["view_id"], True)
    assert {hit["revision_id"] for hit in search(service, "SVM", actor=actor)["matches"]} == {new["revision_id"]}


def test_view_grants_do_not_expand_after_reparse(lexical_service):
    service, knowledge = lexical_service
    old = put(service, knowledge, "guide.md", "# SVM\nFixed original bytes.")
    with service.job_transaction() as session:
        session.get(ParsedView, old["view_id"]).parse_profile_hash = "legacy-profile"
    index_documents(service)
    _, actor = reader(service, old)
    new = service.sync_markdown("guide.md")
    assert new["revision_id"] == old["revision_id"] and new["view_id"] != old["view_id"]
    # A newly selected view invalidates the current index immediately, even
    # though the original byte revision did not change. Old explicit reads remain.
    assert search(service, "SVM")["matches"] == []
    assert service.read_revision(old["file_id"], view_id=old["view_id"], actor=actor)["text"].startswith("# SVM")
    index_documents(service)
    assert search(service, "SVM", actor=actor)["matches"] == []
    assert service.read_revision(old["file_id"], view_id=old["view_id"], actor=actor)["text"].startswith("# SVM")


def test_move_reuses_chunks_and_withdrawal_or_bad_observation_excludes(lexical_service):
    service, knowledge = lexical_service
    saved = put(service, knowledge, "guide.md", "# SVM\nA retained source.")
    index_documents(service)
    before = [hit["chunk_id"] for hit in search(service, "SVM")["matches"]]
    (knowledge / "course").mkdir()
    (knowledge / "guide.md").rename(knowledge / "course/moved.md")
    sync_folder(service)
    assert index_documents(service)["unchanged_count"] == 1
    assert [hit["chunk_id"] for hit in search(service, "SVM", prefix="course")["matches"]] == before
    assert search(service, "SVM", prefix="guide.md")["matches"] == []
    (knowledge / "course/moved.md").write_bytes(b"\xff\xfe")
    sync_folder(service)
    assert search(service, "SVM")["matches"] == []
    assert service.read_revision(saved["file_id"], revision_id=saved["revision_id"])["text"].startswith("# SVM")
    (knowledge / "course/moved.md").unlink()
    sync_folder(service)
    assert search(service, "SVM")["matches"] == []


def test_source_change_during_build_cannot_publish_stale_chunks(lexical_service, monkeypatch):
    service, knowledge = lexical_service
    old = put(service, knowledge, "guide.md", "# SVM\nBefore build.")
    original = index_profiles.chunk_markdown

    def change_during_build(*args, **kwargs):
        specs = original(*args, **kwargs)
        put(service, knowledge, "guide.md", "# SVM\nAfter build started.")
        return specs

    monkeypatch.setattr(index_profiles, "chunk_markdown", change_during_build)
    result = index_documents(service)
    assert result["errors"][0]["code"] == "INDEX_INPUT_CHANGED"
    assert search(service, "SVM")["matches"] == []
    with Session(service.engine) as session:
        assert session.get(SourceFile, old["file_id"]).indexed_view_id is None
        assert session.scalar(select(func.count()).select_from(KnowledgeChunk)) == 0



def test_same_revision_reparse_during_build_cannot_republish_old_view(lexical_service, monkeypatch):
    service, knowledge = lexical_service
    old = put(service, knowledge, "guide.md", "# SVM\nBytes remain identical while the parser changes.")
    with service.job_transaction() as session:
        session.get(ParsedView, old["view_id"]).parse_profile_hash = "legacy-profile"
    original = index_profiles.chunk_markdown
    new_views = []

    def reparse_during_build(*args, **kwargs):
        specs = original(*args, **kwargs)
        new_views.append(service.sync_markdown("guide.md"))
        return specs

    monkeypatch.setattr(index_profiles, "chunk_markdown", reparse_during_build)
    result = index_documents(service)
    assert new_views[0]["revision_id"] == old["revision_id"]
    assert new_views[0]["view_id"] != old["view_id"]
    assert result["errors"][0]["code"] == "INDEX_INPUT_CHANGED"
    assert search(service, "SVM")["matches"] == []
    with Session(service.engine) as session:
        assert session.get(SourceFile, old["file_id"]).indexed_view_id is None
        assert session.scalar(select(func.count()).select_from(KnowledgeChunk)) == 0
    assert service.read_revision(old["file_id"], view_id=old["view_id"])["text"].startswith("# SVM")


def test_pdf_reparse_clears_old_index_without_removing_historical_view(lexical_service):
    service, knowledge = lexical_service
    (knowledge / "book.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    first = service.sync_pdf("book.pdf", allow_cloud=True)
    old = complete(service, FakeParser("oldmatrix"), first["job_id"])
    legacy_profile = dict(MINERU_PROFILE) | {"test_legacy": True}
    with service.job_transaction() as session:
        view = session.get(ParsedView, old["view_id"])
        job = session.get(ParseJob, old["job_id"])
        view.parse_profile_hash = job.parse_profile_hash = profile_hash(legacy_profile)
        job.profile = legacy_profile
    assert index_documents(service)["indexed_count"] == 1
    assert search(service, "oldmatrix")["matches"]
    pending = service.sync_pdf("book.pdf", allow_cloud=True)
    new = complete(service, FakeParser("newmatrix"), pending["job_id"])
    assert pending["revision_id"] == first["revision_id"]
    assert new["view_id"] != old["view_id"]
    assert search(service, "oldmatrix")["matches"] == []
    assert "oldmatrix" in service.read_revision(first["file_id"], view_id=old["view_id"], page=1)["text"]
    assert index_documents(service)["indexed_count"] == 1
    assert {hit["view_id"] for hit in search(service, "newmatrix")["matches"]} == {new["view_id"]}


def test_interrupted_reindex_rolls_back_old_chunks_and_pointer(lexical_service, monkeypatch):
    service, knowledge = lexical_service
    saved = put(service, knowledge, "guide.md", "# SVM\nOriginal index survives.")
    index_documents(service)
    before = search(service, "SVM")["matches"]
    with Session(service.engine) as session:
        profile = session.get(SourceFile, saved["file_id"]).indexed_profile_hash

    def fail_tokens(value):
        raise RuntimeError("simulated interruption after deleting old view chunks")

    # Attempt a new profile, then restore the active profile after the failed
    # rebuild. The previously published projection must remain readable.
    with monkeypatch.context() as context:
        context.setattr(index_profiles.IndexProfile, "hash", property(lambda self: "f" * 64))
        context.setattr(indexing, "lexical_tokens", fail_tokens)
        with pytest.raises(RuntimeError, match="simulated interruption"):
            index_documents(service)
    assert [hit["chunk_id"] for hit in search(service, "SVM")["matches"]] == [hit["chunk_id"] for hit in before]
    with Session(service.engine) as session:
        file = session.get(SourceFile, saved["file_id"])
        assert file.indexed_view_id == saved["view_id"] and file.indexed_profile_hash == profile


def test_pdf_saved_view_is_indexed_without_provider_reupload(lexical_service):
    service, knowledge = lexical_service
    (knowledge / "book.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    pending = service.sync_pdf("book.pdf", allow_cloud=True)
    parser = FakeParser("lexicalmatrix")
    ready = complete(service, parser, pending["job_id"])
    before_calls = list(parser.calls)
    result = index_documents(service)
    assert result["indexed_count"] == 1 and parser.calls == before_calls
    matches = search(service, "lexicalmatrix", kind="PDF", top_k=20)["matches"]
    assert matches and {hit["view_id"] for hit in matches} == {ready["view_id"]}
    for hit in matches:
        pinned = service.read_revision(**hit["read_args"])
        assert hit["locator"]["page"] == pinned["page"]
        assert any(block["block_id"] == hit["locator"]["block_id"] and block["text"] == hit["text"] for block in pinned["blocks"])


@pytest.mark.parametrize("kwargs", [
    {"query": ""}, {"query": "!!!"}, {"query": "x" * 513},
    {"query": "SVM", "top_k": 0}, {"query": "SVM", "top_k": True},
    {"query": "SVM", "prefix": "../secret"}, {"query": "SVM", "kind": "NOTE"},
])
def test_search_rejects_invalid_inputs_without_sql_interpolation(lexical_service, kwargs):
    service, _ = lexical_service
    with pytest.raises(KnowledgeError):
        search(service, **kwargs)


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_authorized_snapshot_failure_is_not_an_empty_top_k(lexical_service, damage):
    service, knowledge = lexical_service
    first = put(service, knowledge, "first.md", "# SVM\nSVM first evidence.")
    second = put(service, knowledge, "second.md", "# SVM\nSVM second evidence.")
    index_documents(service)
    access, actor = reader(service, first)
    access.set_grant(actor.client_id, second["file_id"], second["revision_id"], second["view_id"], True)
    top = search(service, "SVM", top_k=1, actor=actor)["matches"][0]
    with Session(service.engine) as session:
        reference = session.get(FileRevision, top["revision_id"]).snapshot_ref
    snapshot = service.data_root / reference
    if damage == "missing":
        snapshot.unlink()
    else:
        snapshot.write_bytes(b"damaged snapshot with private content")
    assert search(service, "unmatchedtoken", actor=actor)["matches"] == []
    with pytest.raises(KnowledgeError) as caught:
        search(service, "SVM", top_k=1, actor=actor)
    assert caught.value.code == "EVIDENCE_UNAVAILABLE" and caught.value.status == 503
    assert reference not in caught.value.message and "private content" not in caught.value.message


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_authorized_pdf_output_failure_is_explicit(lexical_service, damage):
    service, knowledge = lexical_service
    (knowledge / "book.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    pending = service.sync_pdf("book.pdf", allow_cloud=True)
    ready = complete(service, FakeParser("outputfailure"), pending["job_id"])
    index_documents(service)
    with Session(service.engine) as session:
        reference = session.get(ParsedView, ready["view_id"]).internal_output_ref
    output = service.data_root / reference
    if damage == "missing":
        output.unlink()
    else:
        output.write_bytes(b"{}")
    with pytest.raises(KnowledgeError) as caught:
        search(service, "outputfailure", top_k=1)
    assert caught.value.code == "EVIDENCE_UNAVAILABLE" and caught.value.status == 503
    assert reference not in caught.value.message


def test_index_text_mismatch_is_an_error(lexical_service):
    service, knowledge = lexical_service
    put(service, knowledge, "guide.md", "# SVM\nSVM original evidence.")
    index_documents(service)
    with service.job_transaction() as session:
        session.scalar(select(KnowledgeChunk)).text = "not the fixed source fragment"
    with pytest.raises(KnowledgeError) as caught:
        search(service, "SVM", top_k=1)
    assert caught.value.code == "INDEX_EVIDENCE_MISMATCH" and caught.value.status == 409
    assert "not the fixed source fragment" not in caught.value.message


@pytest.mark.parametrize("change", ["revoke", "withdraw", "revision"])
def test_read_error_rechecks_visibility_before_disclosing_failure(lexical_service, monkeypatch, change):
    service, knowledge = lexical_service
    saved = put(service, knowledge, "guide.md", "# SVM\nSVM private evidence.")
    index_documents(service)
    access, actor = reader(service, saved)

    def changed_before_failed_read(*args, **kwargs):
        if change == "revoke":
            access.set_grant(actor.client_id, saved["file_id"], saved["revision_id"], saved["view_id"], False)
        elif change == "withdraw":
            (knowledge / "guide.md").unlink()
            sync_folder(service)
        else:
            put(service, knowledge, "guide.md", "# New\nChanged original.")
        raise KnowledgeError("SNAPSHOT_MISSING", "private path and private evidence", 409)

    monkeypatch.setattr(service, "read_revision", changed_before_failed_read)
    assert search(service, "SVM", actor=actor)["matches"] == []


@pytest.mark.parametrize("had_index", [False, True])
def test_cross_directory_move_before_publish_rechecks_scope_and_preserves_old_index(lexical_service, monkeypatch, had_index):
    service, knowledge = lexical_service
    saved = put(service, knowledge, "course/guide.md", "# SVM\nSVM source keeps its identity.")
    if had_index:
        assert index_documents(service)["indexed_count"] == 1
    with Session(service.engine) as session:
        previous = list(session.scalars(select(KnowledgeChunk.chunk_id)))
    original = index_profiles.chunk_markdown

    def move_after_chunking(*args, **kwargs):
        specs = original(*args, **kwargs)
        (knowledge / "course-other").mkdir()
        (knowledge / "course/guide.md").rename(knowledge / "course-other/moved.md")
        sync_folder(service)
        return specs

    monkeypatch.setattr(index_profiles, "chunk_markdown", move_after_chunking)
    result = index_documents(service, prefix="course/")
    assert result["indexed_count"] == result["unchanged_count"] == 0
    assert result["errors"][0]["code"] == "INDEX_SCOPE_CHANGED"
    with Session(service.engine) as session:
        file = session.get(SourceFile, saved["file_id"])
        assert file.path_key == "course-other/moved.md" and file.observed_revision_id == saved["revision_id"]
        assert list(session.scalars(select(KnowledgeChunk.chunk_id))) == previous
        assert file.indexed_view_id == (saved["view_id"] if had_index else None)
    assert search(service, "SVM", prefix="course")["matches"] == []
    assert bool(search(service, "SVM", prefix="course-other")["matches"]) is had_index
