"""Network and transaction boundaries exercised without a database or real cloud."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy.sql.dml import Delete

from noodlekb.access import Actor
from noodlekb.embeddings import EmbeddingClient, EmbeddingConfig
from noodlekb.errors import KnowledgeError
from noodlekb.index_profiles import IndexProfile
from noodlekb.models import ChunkEmbedding, FileRevision, ParsedView, SourceFile
from noodlekb import vector_index


class MemorySession:
    def __init__(self, service):
        self.service = service

    def __enter__(self):
        self.service.open_sessions += 1
        return self

    def __exit__(self, *args):
        self.service.open_sessions -= 1

    def get(self, model, key):
        return {SourceFile: self.service.files, FileRevision: self.service.revisions,
                ParsedView: self.service.views}[model].get(key)

    def scalars(self, query):
        view_id = query._where_criteria[0].right.value
        return sorted((chunk for chunk in self.service.chunks.values() if chunk.view_id == view_id),
                      key=lambda chunk: (chunk.ordinal, chunk.chunk_id))

    def execute(self, query):
        if isinstance(query, Delete):
            for key in query._where_criteria[0].right.value:
                self.service.embeddings.pop(key, None)
            return None
        if next(iter(query.selected_columns)).table.name == "files":
            names = [column.name for column in query.selected_columns]
            return [tuple(getattr(file, name) for name in names)
                    for file in self.service.files.values() if file.withdrawn_at is None]
        keys = query._where_criteria[0].right.value
        return [(key, row.embedding_profile_hash, row.input_sha256)
                for key, row in self.service.embeddings.items() if key in keys]

    def add(self, row):
        assert isinstance(row, ChunkEmbedding)
        self.service.embeddings[row.chunk_id] = row

    def flush(self):
        if self.service.fail_flush:
            raise KnowledgeError("PUBLISH_FAILED", "synthetic failure", 503)


class MemoryService:
    def __init__(self):
        self.engine = self
        self.index_profile = IndexProfile()
        self.files, self.views, self.revisions, self.chunks, self.embeddings, self.lines = {}, {}, {}, {}, {}, {}
        self.open_sessions, self.in_write, self.fail_flush = 0, False, False
        self.running = True
        self.embedding_before_send = None

    def add_file(self, file_id="file", count=11):
        revision_id, view_id = file_id + "-revision", file_id + "-view"
        self.files[file_id] = SimpleNamespace(
            file_id=file_id, observed_revision_id=revision_id, indexed_view_id=view_id,
            indexed_profile_hash=self.index_profile.hash, status="READY", observation_error=None,
            withdrawn_at=None, path_key="docs/" + file_id + ".md", kind="MARKDOWN",
            vector_view_id=None, vector_profile_hash=None,
        )
        self.revisions[revision_id] = SimpleNamespace(revision_id=revision_id, file_id=file_id, content_sha256="snapshot")
        self.views[view_id] = SimpleNamespace(view_id=view_id, revision_id=revision_id, status="PARSED", title="Public sample")
        self.lines[revision_id] = []
        for number in range(count):
            key = f"{file_id}-chunk-{number:02}"
            text = f"Synthetic public content {number}.\n"
            self.lines[revision_id].append(text)
            self.chunks[key] = SimpleNamespace(
                chunk_id=key, revision_id=revision_id, view_id=view_id, ordinal=number, text=text,
                section_path=["Section"], locator={"line_start": number + 1, "line_end": number + 1},
                index_profile_hash=self.index_profile.hash,
            )
        return self.files[file_id]

    def _require_running(self):
        if not self.running:
            raise KnowledgeError("SERVICE_NOT_READY", "synthetic unavailable", 503)

    def _default_parsed_view(self, session, revision_id, kind):
        return next(view for view in self.views.values() if view.revision_id == revision_id)

    def _snapshot_bytes(self, revision):
        return "".join(self.lines[revision.revision_id]).encode()

    def read_revision(self, file_id, revision_id, view_id, actor):
        self._require_running()
        assert self.files[file_id].file_id == file_id and self.views[view_id].revision_id == revision_id
        return {"text": "".join(self.lines[revision_id])}

    @contextmanager
    def job_transaction(self):
        self._require_running()
        previous = deepcopy(self.embeddings)
        pointers = {key: (file.vector_view_id, file.vector_profile_hash) for key, file in self.files.items()}
        self.in_write = True
        try:
            with MemorySession(self) as session:
                yield session
        except Exception:
            self.embeddings = previous
            for key, (view_id, profile) in pointers.items():
                self.files[key].vector_view_id, self.files[key].vector_profile_hash = view_id, profile
            raise
        finally:
            self.in_write = False


@pytest.fixture
def setup(monkeypatch):
    service = MemoryService()
    file = service.add_file()
    calls = []
    after_send = []
    responses = []

    def handler(request):
        assert service.open_sessions == 0 and not service.in_write
        payload = json.loads(request.content)
        assert len(payload["input"]) <= 10
        assert all(text.startswith("Public sample\nSection\n") for text in payload["input"])
        calls.append(payload)
        if after_send:
            after_send.pop(0)()
        if responses:
            return responses.pop(0)
        return httpx.Response(200, json={
            "data": [{"index": number, "embedding": [1.0] * 1024} for number in range(len(payload["input"]))],
            "usage": {"total_tokens": len(payload["input"]), "provider_note": "ignored"},
        })

    service.embedding_client = EmbeddingClient(EmbeddingConfig(
        api_key="synthetic-secret", base_url="https://synthetic.invalid/v1",
        chunk_profile=service.index_profile.hash,
    ), transport=httpx.MockTransport(handler))
    monkeypatch.setattr(vector_index, "Session", MemorySession)
    return service, file, calls, after_send, responses


def seed_previous(service, file):
    file.vector_view_id, file.vector_profile_hash = file.indexed_view_id, "previous-profile"
    for chunk in service.chunks.values():
        service.embeddings[chunk.chunk_id] = SimpleNamespace(
            embedding_profile_hash="previous-profile", input_sha256="previous-input", embedding=[-1.0] * 1024,
        )


@pytest.mark.parametrize("options", [{}, {"allow_cloud": False}, {"allow_cloud": True, "actor": Actor("reader")}])
def test_authorization_refuses_before_every_network_call(setup, options):
    service, _, calls, _, _ = setup
    with pytest.raises(KnowledgeError) as caught:
        vector_index.index_embeddings(service, **options)
    assert caught.value.code == "EMBEDDING_NOT_AUTHORIZED"
    assert caught.value.status == 403 and calls == []


def test_config_and_profile_are_explicit(setup):
    service, _, calls, _, _ = setup
    client, service.embedding_client = service.embedding_client, None
    with pytest.raises(KnowledgeError, match="尚未配置") as caught:
        vector_index.index_embeddings(service, allow_cloud=True)
    assert caught.value.code == "EMBEDDING_NOT_CONFIGURED"
    service.embedding_client = client
    client.config = replace(client.config, chunk_profile="different")
    with pytest.raises(KnowledgeError) as caught:
        vector_index.index_embeddings(service, allow_cloud=True)
    assert caught.value.code == "EMBEDDING_PROFILE_MISMATCH" and calls == []


def test_whole_file_publish_then_zero_call_reuse(setup):
    service, file, calls, _, _ = setup
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert result["indexed_count"] == 1 and result["errors"] == []
    assert [len(call["input"]) for call in calls] == [10, 1]
    assert len(service.embeddings) == 11
    assert file.vector_view_id == file.indexed_view_id
    assert file.vector_profile_hash == service.embedding_client.config.profile_hash
    assert result["known_usage"] == {"total_tokens": 11} and result["usage_complete"]
    again = vector_index.index_embeddings(service, allow_cloud=True)
    assert again["unchanged_count"] == 1 and again["calls"] == [] and len(calls) == 2


def test_missing_or_changed_vector_prevents_whole_file_reuse(setup):
    service, _, calls, _, _ = setup
    vector_index.index_embeddings(service, allow_cloud=True)
    service.embeddings.pop("file-chunk-10")
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert result["indexed_count"] == 1 and len(calls) == 4 and len(service.embeddings) == 11
    service.embeddings["file-chunk-00"].input_sha256 = "changed"
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert result["indexed_count"] == 1 and len(calls) == 6


def test_lexical_profile_must_already_be_current(setup):
    service, file, calls, _, _ = setup
    file.indexed_profile_hash = "older-chunking"
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert result["skipped_count"] == 1 and result["errors"] == [] and calls == []


def test_later_file_revision_cannot_expand_initial_cloud_permission(setup):
    service, _, calls, after_send, _ = setup
    second = service.add_file("second", count=1)

    def revise_second():
        revision_id, view_id = "second-new-revision", "second-new-view"
        service.revisions[revision_id] = SimpleNamespace(
            revision_id=revision_id, file_id="second", content_sha256="new-snapshot",
        )
        service.views[view_id] = SimpleNamespace(
            view_id=view_id, revision_id=revision_id, status="PARSED", title="Public sample",
        )
        text = "Later revision requires fresh permission.\n"
        service.lines[revision_id] = [text]
        previous = service.chunks.pop("second-chunk-00")
        service.chunks["second-new-chunk"] = SimpleNamespace(
            **(vars(previous) | {"chunk_id": "second-new-chunk", "revision_id": revision_id,
                                 "view_id": view_id, "text": text}),
        )
        second.observed_revision_id, second.indexed_view_id = revision_id, view_id

    after_send.append(revise_second)
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert result["indexed_count"] == 1
    assert result["errors"] == [{"file_id": "second", "code": "INDEX_INPUT_CHANGED"}]
    assert len(calls) == 2 and second.vector_view_id is None
    assert not any("Later revision" in text for call in calls for text in call["input"])


@pytest.mark.parametrize("change,code", [
    (lambda service, file: setattr(file, "observed_revision_id", "new-revision"), "INDEX_INPUT_CHANGED"),
    (lambda service, file: setattr(file, "withdrawn_at", True), "INDEX_INPUT_CHANGED"),
    (lambda service, file: setattr(file, "path_key", "elsewhere/file.md"), "INDEX_SCOPE_CHANGED"),
    (lambda service, file: setattr(service.chunks["file-chunk-10"], "section_path", ["Changed"]), "INDEX_INPUT_CHANGED"),
    (lambda service, file: service.chunks.pop("file-chunk-10"), "INDEX_INPUT_CHANGED"),
    (lambda service, file: setattr(service.views[file.indexed_view_id], "status", "FAILED"), "INDEX_INPUT_CHANGED"),
    (lambda service, file: setattr(service.embedding_client, "config", replace(service.embedding_client.config, model="new")), "INDEX_INPUT_CHANGED"),
])
def test_changes_between_batches_stop_and_preserve_previous(setup, change, code):
    service, file, calls, after_send, _ = setup
    seed_previous(service, file)
    after_send.append(lambda: change(service, file))
    result = vector_index.index_embeddings(service, prefix="docs", allow_cloud=True)
    assert result["errors"] == [{"file_id": "file", "code": code}] and len(calls) == 1
    assert len(service.embeddings) == 11
    assert all(row.embedding_profile_hash == "previous-profile" for row in service.embeddings.values())
    assert file.vector_profile_hash == "previous-profile"


def test_change_after_last_response_cannot_publish(setup):
    service, file, calls, after_send, _ = setup
    seed_previous(service, file)
    after_send.extend([lambda: None, lambda: setattr(file, "withdrawn_at", True)])
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert len(calls) == 2 and result["errors"][0]["code"] == "INDEX_INPUT_CHANGED"
    assert file.vector_profile_hash == "previous-profile" and len(service.embeddings) == 11


def test_path_only_move_without_prefix_keeps_same_inputs(setup):
    service, file, calls, after_send, _ = setup
    after_send.append(lambda: setattr(file, "path_key", "renamed/file.md"))
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert result["indexed_count"] == 1 and result["errors"] == [] and len(calls) == 2
    assert not any("renamed/" in text for call in calls for text in call["input"])


def test_dimension_validation_belongs_to_adapter_and_preserves_previous(setup):
    service, file, calls, _, responses = setup
    seed_previous(service, file)
    responses.append(httpx.Response(200, json={"data": [{"index": index, "embedding": [1]} for index in range(10)]}))
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert len(calls) == 1 and result["errors"] == [{"file_id": "file", "code": "embedding_dimension_mismatch"}]
    assert not result["usage_complete"] and result["known_usage"] == {}
    assert file.vector_profile_hash == "previous-profile" and len(service.embeddings) == 11


def test_provider_failure_isolated_per_file(setup):
    service, _, calls, _, responses = setup
    service.add_file("second", count=1)
    # Exhaust both sends for the first file; the next file still gets a fresh request.
    responses.extend(httpx.Response(503, text="synthetic secret provider body") for _ in range(2))
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert result["indexed_count"] == 1 and len(calls) == 3
    assert calls[0] == calls[1]
    assert len(calls[2]["input"]) == 1
    assert result["errors"] == [{"file_id": "file", "code": "embedding_provider_http_error"}]
    assert "synthetic secret" not in repr(result)
    assert not result["usage_complete"] and result["known_usage"] == {"total_tokens": 1}


@pytest.mark.parametrize("hook", [lambda service: False, lambda service: setattr(service.files["file"], "withdrawn_at", True)])
def test_budget_guard_runs_at_send_and_cannot_bypass_input_checks(setup, hook):
    service, _, calls, _, _ = setup
    budget_calls = []

    def budget(purpose, texts):
        budget_calls.append((purpose, len(texts)))
        return hook(service)

    service.embedding_before_send = budget
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert calls == [] and result["calls"] == [] and budget_calls == [("document", 10)]
    assert result["errors"][0]["code"] in {"embedding_not_authorized", "INDEX_INPUT_CHANGED"}


def test_corrupt_fragment_is_an_error_with_zero_calls(setup):
    service, _, calls, _, _ = setup
    service.chunks["file-chunk-00"].text = "corrupted projection"
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert result["errors"] == [{"file_id": "file", "code": "INDEX_EVIDENCE_MISMATCH"}] and calls == []


def test_pinned_pdf_reopened_once_per_check_and_every_page_revalidated(setup):
    service, file, calls, after_send, _ = setup
    file.kind = "PDF"
    blocks, reads = [], []
    for number, chunk in enumerate(service.chunks.values()):
        page = number // 6 + 1
        chunk.locator = {"page": page, "block_id": chunk.chunk_id}
        blocks.append({"page": page, "block_id": chunk.chunk_id, "text": chunk.text})

    def read(file_id, revision_id, view_id, actor):
        reads.append((file_id, revision_id, view_id))
        return {"page_count": 2, "blocks": blocks}

    service.read_revision = read
    # A block still exists in the same document, but no longer on its pinned page.
    after_send.append(lambda: blocks[0].update(page=2))
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert result["errors"] == [{"file_id": "file", "code": "INDEX_EVIDENCE_MISMATCH"}]
    assert len(calls) == 1 and not service.embeddings
    assert reads == [("file", "file-revision", "file-view")] * 3


def test_markdown_anchor_preserves_crlf_and_rejects_out_of_bounds(setup):
    service, _, calls, _, _ = setup
    service.lines["file-revision"][0] = service.chunks["file-chunk-00"].text = "First.\r\n"
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert result["indexed_count"] == 1
    calls.clear()
    service.chunks["file-chunk-10"].locator["line_end"] = 12
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert result["errors"] == [{"file_id": "file", "code": "INDEX_EVIDENCE_MISMATCH"}] and not calls


def test_flush_failure_rolls_back_all_vectors_and_pointer(setup):
    service, file, _, _, _ = setup
    seed_previous(service, file)
    service.fail_flush = True
    result = vector_index.index_embeddings(service, allow_cloud=True)
    assert result["errors"] == [{"file_id": "file", "code": "PUBLISH_FAILED"}]
    assert file.vector_profile_hash == "previous-profile"
    assert len(service.embeddings) == 11 and all(row.embedding[0] == -1 for row in service.embeddings.values())


def test_service_unavailable_after_first_batch_raises_immediately(setup):
    service, _, calls, after_send, _ = setup
    after_send.append(lambda: setattr(service, "running", False))
    with pytest.raises(KnowledgeError) as caught:
        vector_index.index_embeddings(service, allow_cloud=True)
    assert caught.value.code == "SERVICE_NOT_READY" and len(calls) == 1
