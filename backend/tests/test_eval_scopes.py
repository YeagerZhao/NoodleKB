"""Scoped evaluation checks using only authored public documents and local fakes."""

import hashlib
import json
import os
from pathlib import Path
import secrets
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from noodlekb.access import AccessService, Actor
from noodlekb.errors import KnowledgeError
from noodlekb.service import FileService
from test_hybrid_eval import runner


FIXTURES = Path(__file__).resolve().parents[2] / "evals/fixtures/g2-scopes"


def scope_entry(scope_id, client_id=None, prefix=None, grants=()):
    return {"scope_id": scope_id, "client_id": client_id, "prefix": prefix, "grants": list(grants)}


def scope_manifest(tmp_path, module, *entries):
    raw = json.dumps({"scopes": entries}).encode()
    (tmp_path / "scopes.json").write_bytes(raw)
    dataset = {"scope_file": "scopes.json", "scope_sha256": hashlib.sha256(raw).hexdigest()}
    return module.scopes.load_scope_manifest(tmp_path, dataset)


def frozen_args(tmp_path, runtime, entry, questions):
    def write(name, raw):
        (tmp_path / name).write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    dataset = {"schema": "scoped-v2", "status": "frozen", "scope_file": "scopes.json", "runtime_file": "runtime.json",
               "scope_sha256": write("scopes.json", json.dumps({"scopes": [entry]}).encode()),
               "runtime_sha256": write("runtime.json", json.dumps(runtime).encode()),
               "question_files": {"dev": "dev.json"}, "question_sha256": {"dev": write("dev.json", questions)}}
    path = tmp_path / "dataset.json"
    write(path.name, json.dumps(dataset).encode())
    return SimpleNamespace(dataset=path, output=tmp_path / "report.json", split="dev", tokenizer=None,
                           chunk_mode="v2", mode="lexical", allow_cloud=False, budget=None)


def question(scope_id, expected, *, answerable=True, groups=None):
    references = [
        {"source_id": "b", "quote": "Juniper Bridge was painted teal", "locator": {"kind": "markdown", "start_line": 3, "end_line": 3}},
    ]
    if groups is None:
        groups = [{"alternatives": references}]
    return {"id": "q", "split": "dev", "category": "fixture", "question": "What color is Juniper Bridge?",
            "scope_id": scope_id, "expected_eligible_source_ids": expected,
            "necessary_fact_groups": groups, "answerable": answerable}


@pytest.mark.parametrize("extra", [{"actor": "owner"}, {"is_owner": True}, {"token": "synthetic-placeholder"},
                                   {"prefix": "B/answer.md"}, {"query_filter": {"source_id": "b"}}])
def test_scoped_question_rejects_scope_overrides(tmp_path, extra):
    module = runner()
    manifest = scope_manifest(tmp_path, module, scope_entry("all"))
    with pytest.raises(ValueError, match="scope"):
        module.scopes.validate_scoped_question(question("all", ["b"]) | extra, manifest)


def test_scope_manifest_and_question_must_match_frozen_declarations(tmp_path):
    module = runner()
    manifest = scope_manifest(tmp_path, module, scope_entry("all"))
    with pytest.raises(ValueError, match="scope"):
        module.scopes.validate_scoped_question(question("missing", ["b"]), manifest)
    with pytest.raises(ValueError, match="scope"):
        module.scopes.load_scope_manifest(tmp_path, {"scope_file": "scopes.json", "scope_sha256": "0" * 64})
    with pytest.raises(ValueError, match="scope"):
        scope_manifest(tmp_path, module, scope_entry("all"), scope_entry("all"))


@pytest.mark.parametrize("duplicate_in", ["dataset", "question"])
def test_scoped_runner_rejects_duplicate_keys_before_database_setup(tmp_path, monkeypatch, duplicate_in):
    module = runner()
    monkeypatch.setattr(module, "checked_test_database", lambda *_: pytest.fail("Database setup was reached"))
    args = frozen_args(tmp_path, {"sources": []}, scope_entry("all"),
                       b'{"questions":[{"scope_id":"outside","scope_id":"all"}]}')
    if duplicate_in == "dataset":
        args.dataset.write_bytes(args.dataset.read_bytes()[:-1] + b',"scope_file":"scopes.json"}')
    with pytest.raises(ValueError, match="duplicate JSON keys"):
        module.run(args)


def test_score_readback_uses_authenticated_actor_and_propagates_errors():
    module = runner()
    actor = Actor("fixture-reader")
    identity = ("f-b", "r-b", "v-b")
    prepared = module.scopes.PreparedScope(actor, "B", frozenset({identity}), frozenset({"b"}))
    locator = {"line_start": 3, "line_end": 3}
    read_args = dict(zip(("file_id", "revision_id", "view_id"), identity)) | locator
    hit = read_args | {"read_args": read_args, "locator": locator, "text": "Juniper bridge is teal."}

    def search(query, **kwargs):
        assert kwargs == {"prefix": "B", "top_k": 5, "mode": "lexical", "allow_cloud": False, "actor": actor}
        return {"matches": [hit], "actual_mode": "lexical"}

    def read_revision(**kwargs):
        assert kwargs == read_args | {"actor": actor}
        raise KnowledgeError("FILE_NOT_FOUND", "synthetic failure", 404)

    with pytest.raises(KnowledgeError, match="synthetic failure"):
        module.score_question(SimpleNamespace(search=search, read_revision=read_revision),
                              question("b-reader", ["b"]), {"f-b": "b"}, "lexical", False, scope=prepared)
    hit["read_args"] = read_args | {"revision_id": "ungranted-revision"}
    with pytest.raises(ValueError, match="scope"):
        module.score_question(SimpleNamespace(search=search, read_revision=read_revision),
                              question("b-reader", ["b"]), {"f-b": "b"}, "lexical", False, scope=prepared)


def test_partial_scope_retains_all_gold_groups_and_counts_parse_gaps():
    module = runner()
    groups = [
        {"alternatives": [{"source_id": "a", "projection_status": "PARSE_GAP"}]},
        {"alternatives": [{"source_id": "b"}]},
    ]
    prepared = module.scopes.PreparedScope(Actor("fixture-reader"), "A", frozenset(), frozenset({"a"}))
    service = SimpleNamespace(search=lambda *a, **kw: {"matches": [], "actual_mode": "lexical"})
    row = module.score_question(service, question("a-reader", ["a"], answerable=False, groups=groups),
                                {"f-a": "a", "f-b": "b"}, "lexical", False, scope=prepared)
    assert row["group_ranks"] == [None, None]
    assert row["necessary_groups"] == 2
    assert row["in_scope_groups"] == 1 and row["inaccessible_groups"] == 1
    assert row["recall_at_5"] == 0 and row["scope_insufficient"] is True
    assert module.summarize([row])["recall_at_5"] is None


def test_public_scope_fixture_uses_real_auth_and_fixed_revisions(database, roots, tmp_path):
    module = runner()
    service = FileService(database, *roots)
    service.start()
    try:
        sources = [install_fixture(service, relative, source_id)
                   for relative, source_id in [("A/distractor.md", "a"), ("B/answer.md", "b")]]
        runtime = {"sources": sources}
        assert not service.index_documents()["errors"]
        module.validate_frozen_sources(service, runtime, lexical=True)
        ids = {source["file_id"]: source["source_id"] for source in sources}
        grants = [{key: source[key] for key in ("file_id", "revision_id", "view_id")} for source in sources]
        access = AccessService(service, "synthetic-owner-local-only")
        token = access.create_client("fixture-reader")["token"]
        access.set_grant("fixture-reader", **grants[0], allowed=True)
        credentials = {"fixture-reader": token}
        provider_calls = []
        service.embedding_client = SimpleNamespace(embed=lambda *a, **kw: provider_calls.append(1))

        def score(entry, expected, answerable=True):
            declared = scope_manifest(tmp_path, module, entry)
            scopes = module.scopes.prepare_scopes(service, runtime, declared, access, access.owner_key, credentials)
            item = question(entry["scope_id"], expected, answerable=answerable)
            return module.score_question(service, item, ids, "lexical", False, scope=scopes[entry["scope_id"]])

        owner = score(scope_entry("owner"), ["a", "b"])
        found = next(hit for hit in owner["hits"] if hit["file_id"] == grants[1]["file_id"])
        assert owner["all_groups_found"] and owner["readback_ok"]
        assert score(scope_entry("owner-a", prefix="A"), ["a"], False)["scope_insufficient"]
        with pytest.raises(ValueError, match="scope|directory"):
            score(scope_entry("owner-file", prefix="B/answer.md"), ["b"])

        a_only = scope_entry("client-a", "fixture-reader", grants=[grants[0]])
        assert score(a_only, ["a"], False)["scope_insufficient"]
        actor = access.authenticate(token)
        with pytest.raises(KnowledgeError) as denied:
            service.read_revision(**found["read_args"], actor=actor)
        assert denied.value.code == "FILE_NOT_FOUND"

        access.set_grant("fixture-reader", **grants[1], allowed=True)
        client_b = score(scope_entry("client-ab", "fixture-reader", grants=grants), ["a", "b"])
        fixed = next(hit["read_args"] for hit in client_b["hits"] if hit["file_id"] == grants[1]["file_id"])
        assert client_b["all_groups_found"] and fixed == found["read_args"]
        access.set_grant("fixture-reader", **grants[1], allowed=False)
        assert score(a_only, ["a"], False)["scope_insufficient"]
        with pytest.raises(KnowledgeError) as revoked:
            service.read_revision(**fixed, actor=actor)
        assert revoked.value.code == "FILE_NOT_FOUND"
        with pytest.raises(ValueError, match="scope"):
            score(scope_entry("stale-client-ab", "fixture-reader", grants=grants), ["a", "b"])
        credentials["fixture-reader"] = access.owner_key
        with pytest.raises(ValueError, match="scope"):
            score(a_only, ["a"], False)
        assert provider_calls == []
    finally:
        service.stop()


def test_scoped_runner_reads_public_fixture_in_isolated_schema(monkeypatch, tmp_path):
    if not os.environ.get("NOODLE_TEST_DATABASE_URL"):
        pytest.skip("Set NOODLE_TEST_DATABASE_URL to run real PostgreSQL integration tests.")
    module = runner()
    with runner("evaluate_lexical").evaluation_service() as (service, knowledge):
        sources = [install_fixture(service, "A/distractor.md", "a"), install_fixture(service, "B/answer.md", "b")]
        grant_b = {key: sources[1][key] for key in ("file_id", "revision_id", "view_id")}
        owner_key = secrets.token_urlsafe(32)
        access = AccessService(service, owner_key)
        client_id = "fixture-b-reader"
        token = access.create_client(client_id)["token"]
        access.set_grant(client_id, **grant_b, allowed=True)
        monkeypatch.setenv("NOODLE_EVAL_OWNER_KEY", owner_key)
        monkeypatch.setenv("NOODLE_EVAL_CLIENT_TOKENS", json.dumps({client_id: token}))
        with service.engine.connect() as connection:
            schema = connection.scalar(text("SELECT current_schema()"))
        runtime = {"schema": schema, "knowledge_root": str(knowledge), "data_root": str(service.data_root),
                   "sources": sources}
        args = frozen_args(tmp_path, runtime, scope_entry("b-reader", client_id, "B", [grant_b]),
                           json.dumps({"questions": [question("b-reader", ["b"])]}).encode())
        service.stop()  # The runner takes the same library's connection lock through a separate engine.

        result = module.run(args)
        assert result["schema"] == "scoped-v2" and result["source_count"] == 2
        row, = result["questions"]
        assert row["scope_id"] == "b-reader" and row["all_groups_found"] and row["readback_ok"]
        assert {hit["file_id"] for hit in row["hits"]} == {grant_b["file_id"]}
        assert json.loads(args.output.read_bytes()) == result


def install_fixture(service, relative, source_id):
    content = (FIXTURES / relative).read_bytes()
    target = service.knowledge_root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    saved = service.sync_markdown(relative)
    return {key: saved[key] for key in ("file_id", "revision_id", "view_id")} | {
        "source_id": source_id, "relative_path": relative, "source_sha256": hashlib.sha256(content).hexdigest(),
    }
