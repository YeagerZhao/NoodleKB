"""Evaluate a frozen local dataset in its explicitly owned test schema.

This runner never parses/uploads PDFs or creates a database. Prepare and verify
fixed source views first. Private datasets/results belong in an ignored folder.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
from time import perf_counter
import unicodedata

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from noodlekb.embeddings import EmbeddingClient, EmbeddingConfig
from noodlekb.errors import KnowledgeError
from noodlekb.index_profiles import IndexProfile, ReferenceTokenizer
from noodlekb.models import ChunkEmbedding, FileRevision, KnowledgeChunk, ParsedView, SourceFile
from noodlekb.retrieval import _fragment_matches
from noodlekb.service import FileService
from noodlekb.test_database import checked_test_database

if __package__:
    from . import rag_eval_scopes as scopes
else:
    import rag_eval_scopes as scopes


class BudgetedEmbeddingClient(EmbeddingClient):
    """Experiment-only accounting, persisted even after a failed live request."""
    def __init__(self, config, budget_path, *, transport=None):
        super().__init__(config, transport=transport)
        self.budget_path = budget_path

    def embed(self, *args, **kwargs):
        started, response = perf_counter(), None
        try:
            response = super().embed(*args, **kwargs)
            return response
        finally:
            state = json.loads(self.budget_path.read_text(encoding="utf-8"))
            state["elapsed_seconds"] += perf_counter() - started
            raw_usage = response.usage if response is not None else "unknown"
            usage = {k: v for k, v in raw_usage.items() if k in {"prompt_tokens", "total_tokens"} and type(v) is int and v >= 0} if isinstance(raw_usage, dict) else {}
            usage = usage or "unknown"
            if isinstance(usage, dict):
                tokens = usage.get("prompt_tokens", usage.get("total_tokens"))
                if type(tokens) is int and tokens >= 0:
                    state["prompt_tokens"] += tokens
                    state["cost_cny_estimate"] = state["prompt_tokens"] * 0.0005 / 1000
                else:
                    state["usage_complete"] = False
            else:
                state["usage_complete"] = False
            state.setdefault("events", []).append({"request_count_after": state["request_count"],
                "purpose": kwargs.get("purpose", "document"),
                "input_count": len(args[0]) if args else 0,
                "profile_hash": self.config.profile_hash,
                "usage": usage, "elapsed_seconds": perf_counter() - started,
                "success": response is not None})
            self.budget_path.write_text(json.dumps(state), encoding="utf-8")


def validate_question_scope(question, source_ids=None):
    expected = question.get("expected_scope", {})
    if (scopes.V1_SCOPE_OVERRIDES & question.keys() or not isinstance(expected, dict)
            or expected.keys() - scopes.V1_SCOPE_FIELDS
            or question.get("query_prefix") not in (None, "") or expected.get("query_filter") is not None):
        raise ValueError("Evaluation scope forbids an undeclared query prefix/filter")
    if "search_source_ids" in expected:
        declared = expected["search_source_ids"]
        if not scopes.unique_source_ids(declared) or (source_ids is not None and set(declared) != set(source_ids)):
            raise ValueError("Question scope does not match the complete frozen corpus")


def validate_frozen_sources(service, runtime, *, lexical=False, vector=False):
    """All sources stay active and fixed; a skipped distractor is not acceptable."""
    expected = {item["file_id"]: item for item in runtime["sources"]}
    with Session(service.engine) as session:
        if set(session.scalars(select(SourceFile.file_id))) != set(expected):
            raise ValueError("Frozen corpus contains unexpected/missing identities")
        for file_id, source in expected.items():
            file = session.get(SourceFile, file_id)
            revision = session.get(FileRevision, source["revision_id"])
            view = session.get(ParsedView, source["view_id"])
            if (file.withdrawn_at is not None or file.observation_error or file.status not in {"PARSED", "READY"}
                    or file.observed_revision_id != source["revision_id"] or revision is None
                    or revision.file_id != file_id or revision.content_sha256 != source["source_sha256"]
                    or view is None or view.revision_id != revision.revision_id or view.status != "PARSED"
                    or service._default_parsed_view(session, revision.revision_id, file.kind).view_id != view.view_id):
                raise ValueError("Frozen source revision/view/status changed")
            if lexical or vector:
                chunks = list(session.scalars(select(KnowledgeChunk).where(KnowledgeChunk.view_id == view.view_id)))
                if (not chunks or file.indexed_view_id != view.view_id or file.indexed_profile_hash != service.index_profile.hash
                        or any(c.index_profile_hash != service.index_profile.hash or c.revision_id != revision.revision_id for c in chunks)):
                    raise ValueError("Frozen lexical corpus is incomplete")
                if vector:
                    profile = service.embedding_client.config.profile_hash
                    rows = list(session.scalars(select(ChunkEmbedding).where(ChunkEmbedding.chunk_id.in_([c.chunk_id for c in chunks]))))
                    if (file.vector_view_id != view.view_id or file.vector_profile_hash != profile
                            or {r.chunk_id for r in rows} != {c.chunk_id for c in chunks}
                            or any(r.embedding_profile_hash != profile for r in rows)):
                        raise ValueError("Frozen vector corpus is incomplete")
    for source in expected.values():
        document = service.read_revision(source["file_id"], revision_id=source["revision_id"], view_id=source["view_id"])
        if document["content_sha256"] != source["source_sha256"]:
            raise ValueError("Frozen snapshot content changed")


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def supported(hit, source_id, reference):
    if source_id != reference["source_id"] or reference.get("projection_status") == "PARSE_GAP":
        return False
    locator = reference["locator"]
    if locator["kind"] == "pdf_page":
        if hit["locator"].get("page") != locator.get("physical_page", locator.get("page")):
            return False
    elif not (hit["locator"].get("line_start", 10**9) <= locator["start_line"]
              and hit["locator"].get("line_end", -1) >= locator["end_line"]):
        return False
    fragments = reference.get("canonical_fragments") or [reference.get("canonical_quote", reference["quote"])]
    return all(normalized(fragment) in normalized(hit["text"]) for fragment in fragments)


def score_question(service, question, source_ids, mode, allow_cloud, *, scope=None):
    search_scope = {"prefix": None}
    read_scope = {}
    if scope is None:
        validate_question_scope(question, source_ids.values())
        in_scope = [True] * len(question["necessary_fact_groups"])
    else:
        in_scope = scopes.audit_question(question, scope, set(source_ids.values()))
        search_scope = {"prefix": scope.prefix, "actor": scope.actor}
        read_scope = {"actor": scope.actor}
    started = perf_counter()
    result = service.search(question["question"], top_k=5, mode=mode, allow_cloud=allow_cloud, **search_scope)
    hits = result["matches"]
    for hit in hits:
        if scope is not None:
            identity = scopes.validate_hit(hit, scope)
        document = service.read_revision(**hit["read_args"], **read_scope)
        if scope is not None and tuple(document.get(key) for key in scopes.IDENTITY) != identity:
            raise ValueError("Evaluation scope readback returned the wrong file, revision or view")
        if not _fragment_matches(document, hit["locator"], hit["text"]):
            raise ValueError("Returned evidence cannot be reconstructed")
    ranks = []
    for group in question["necessary_fact_groups"]:
        ranks.append(next((i for i, hit in enumerate(hits, 1)
                           if any(supported(hit, source_ids[hit["file_id"]], ref)
                                  for ref in group["alternatives"])), None))
    first = min((x for x in ranks if x is not None), default=None)
    count = sum(x is not None for x in ranks)
    eligible_groups = sum(in_scope)
    row = {"id": question["id"], "split": question["split"], "category": question["category"],
            "answerable": question["answerable"], "group_ranks": ranks,
            "necessary_groups": len(ranks), "covered_groups": count,
            "recall_at_5": count / eligible_groups if eligible_groups else None,
            "hit_at_5": int(first is not None) if eligible_groups else None,
            "mrr_at_5": 1.0 / first if first else (0.0 if eligible_groups else None),
            "all_groups_found": count == len(ranks) if ranks else None,
            "returned_count": len(hits), "readback_ok": True,
            "elapsed_ms": (perf_counter() - started) * 1000,
            "actual_mode": result["actual_mode"], "vector": result.get("vector"),
            "hits": hits}
    if scope is not None:
        row.update(scope_id=question["scope_id"], in_scope_groups=eligible_groups,
                   inaccessible_groups=len(ranks) - eligible_groups, scope_insufficient=eligible_groups < len(ranks))
    return row


def summarize(rows):
    answered = [x for x in rows if x["answerable"]]
    def mean(key):
        return statistics.mean(x[key] for x in answered) if answered else None
    timings = [x["elapsed_ms"] for x in rows]
    return {"question_count": len(rows), "answerable_count": len(answered),
            "recall_at_5": mean("recall_at_5"), "hit_at_5": mean("hit_at_5"), "mrr_at_5": mean("mrr_at_5"),
            "all_evidence_rate": mean("all_groups_found"),
            "latency_ms": {"median": statistics.median(timings) if timings else None,
                           "min": min(timings) if timings else None, "max": max(timings) if timings else None},
            "no_answer_candidates": [{"id": x["id"], "returned_count": x["returned_count"]}
                                      for x in rows if not x["answerable"]]}


def run(args):
    dataset_path = Path(args.dataset).resolve()
    dataset_bytes = dataset_path.read_bytes()
    dataset = json.loads(dataset_bytes, object_pairs_hook=scopes.unique_object)
    if dataset.get("status") != "frozen":
        raise ValueError("Freeze dataset and source identities before evaluation")
    scoped = dataset.get("schema") == scopes.SCOPED_SCHEMA
    if not scoped and dataset.keys() & {"scope_file", "scope_sha256"}:
        raise ValueError("Evaluation scope manifests require the scoped-v2 dataset schema")
    declared = scopes.load_scope_manifest(dataset_path.parent, dataset) if scoped else None
    runtime_bytes = (dataset_path.parent / dataset["runtime_file"]).read_bytes()
    if hashlib.sha256(runtime_bytes).hexdigest() != dataset["runtime_sha256"]:
        raise ValueError("Frozen runtime identity manifest changed")
    runtime = json.loads(runtime_bytes.decode("utf-8"))
    questions = []
    for split in (["dev", "heldout"] if args.split == "all" else [args.split]):
        raw = (dataset_path.parent / dataset["question_files"][split]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != dataset["question_sha256"][split]:
            raise ValueError("Frozen question fingerprint changed")
        questions.extend(json.loads(raw, object_pairs_hook=scopes.unique_object)["questions"])
    source_ids = [item["source_id"] for item in runtime["sources"]]
    for question in questions:
        if scoped:
            scopes.validate_scoped_question(question, declared)
        else:
            validate_question_scope(question, source_ids)
    if len({q["id"] for q in questions}) != len(questions):
        raise ValueError("Duplicate question identities")
    if not re.fullmatch(r"g2eval_[0-9a-f]{32}", runtime["schema"]):
        raise ValueError("Only a generated isolated evaluation schema is supported")
    configuration = checked_test_database(os.environ.get("NOODLE_TEST_DATABASE_URL", ""))
    engine = create_engine(configuration.url, connect_args=configuration.connect_args(runtime["schema"]))
    tokenizer = ReferenceTokenizer(Path(args.tokenizer), args.tokenizer_sha256) if args.tokenizer else None
    profile = IndexProfile(args.chunk_mode, tokenizer)
    embedding = None
    budget_path = Path(args.budget) if args.budget else None
    if args.mode != "lexical":
        if budget_path is None or not budget_path.is_file():
            raise ValueError("Live evaluation requires a cumulative local budget record")
        if not args.allow_cloud:
            raise ValueError("Cloud evaluation requires --allow-cloud")
        embedding = BudgetedEmbeddingClient(EmbeddingConfig(
            os.environ["EMBEDDING_API_KEY"], os.environ["EMBEDDING_BASE_URL"],
            provider_id=os.environ.get("EMBEDDING_PROVIDER_ID", "dashscope"),
            model=os.environ.get("EMBEDDING_MODEL", "text-embedding-v4"),
            input_version="title-section-body-v1", chunk_profile=profile.hash), budget_path)
    service = FileService(engine, Path(runtime["knowledge_root"]), Path(runtime["data_root"]),
                          index_profile=profile, embedding_client=embedding, allow_query_cloud=args.allow_cloud)
    service.start()
    try:
        validate_frozen_sources(service, runtime)
        for source in runtime["sources"]:
            raw = (Path(runtime["knowledge_root"]) / source["relative_path"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != source["source_sha256"]:
                raise ValueError("Frozen source fingerprint changed")
        prepared = scopes.prepare_from_environment(service, runtime, declared, os.environ) if scoped else {}
        if scoped:
            corpus_ids = set(source_ids)
            for question in questions:
                scopes.audit_question(question, prepared[question["scope_id"]], corpus_ids)
        budget_path = Path(args.budget) if args.budget else None
        if args.mode != "lexical" and budget_path is None:
            raise ValueError("Live evaluation requires a cumulative local budget record")
        def before_send(purpose, texts):
            state = json.loads(budget_path.read_text(encoding="utf-8"))
            tokens = sum((tokenizer.count(x) if tokenizer else len(x.encode("utf-8"))) + 1 for x in texts)
            inputs = len(texts) if purpose == "document" else 0
            estimate = state.get("estimated_tokens", state.get("prompt_tokens", 0)) + tokens
            if (state["request_count"] >= 120 or state["elapsed_seconds"] >= 900
                    or state.get("document_inputs", 0) + inputs > 300 or estimate * 0.0005 / 1000 > 5):
                raise ValueError("Cumulative live evaluation budget exhausted")
            state.setdefault("usage_complete", True)
            state["request_count"] += 1
            state["estimated_tokens"] = estimate
            state["document_inputs"] = state.get("document_inputs", 0) + inputs
            budget_path.write_text(json.dumps(state), encoding="utf-8")
            return True
        if budget_path:
            service.embedding_before_send = before_send
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        build = None
        def record_build():
            target.with_suffix(".build.json").write_text(json.dumps({"index_build": indexed, "vector_build": build,
                "profile_hash": profile.hash}, ensure_ascii=False, indent=2), encoding="utf-8")
        indexed = service.index_documents()
        record_build()
        if indexed["errors"] or indexed["skipped_count"] or indexed["indexed_count"] + indexed["unchanged_count"] != len(runtime["sources"]):
            raise ValueError("Frozen corpus did not finish lexical indexing")
        validate_frozen_sources(service, runtime, lexical=True)
        if embedding:
            build = service.index_embeddings(allow_cloud=True)
            record_build()
            if build["errors"] or build["skipped_count"] or build["indexed_count"] + build["unchanged_count"] != len(runtime["sources"]):
                raise ValueError("Frozen corpus did not finish vector indexing")
            validate_frozen_sources(service, runtime, lexical=True, vector=True)
        aliases = {x["file_id"]: x["source_id"] for x in runtime["sources"]}
        rows = []
        for question in questions:
            try:
                scope = prepared[question["scope_id"]] if scoped else None
                rows.append(score_question(service, question, aliases, args.mode, args.allow_cloud, scope=scope))
            except KnowledgeError as error:
                partial = {"complete": False, "mode": args.mode, "split": args.split,
                           "failed_question_id": question["id"], "error_code": error.code,
                           "completed_questions": rows, "index_profile_hash": profile.hash}
                target = Path(args.output).with_suffix(".partial.json")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(partial, ensure_ascii=False, indent=2), encoding="utf-8")
                raise
        validate_frozen_sources(service, runtime, lexical=True, vector=embedding is not None)
        if scoped and scopes.prepare_from_environment(service, runtime, declared, os.environ) != prepared:
            raise ValueError("Evaluation scope changed during scoring")
        output = {"schema": scopes.SCOPED_SCHEMA if scoped else scopes.V1_SCHEMA,
                  "dataset_sha256": hashlib.sha256(dataset_bytes).hexdigest(),
                  "source_count": len(runtime["sources"]), "chunk_profile": profile.definition,
                  "index_profile_hash": profile.hash, "mode": args.mode, "split": args.split,
                  "vector_profile_hash": embedding.config.profile_hash if embedding else None,
                  "index_build": indexed, "vector_build": build, "summary": summarize(rows),
                  "questions": rows, "timing_scope": "search plus fixed evidence readback; excludes indexing"}
        if scoped:
            output["scope_sha256"] = dataset["scope_sha256"]
        target = Path(args.output);target.parent.mkdir(parents=True,exist_ok=True)
        target.write_text(json.dumps(output,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print(json.dumps({"mode":args.mode,"split":args.split,"summary":output["summary"]},ensure_ascii=False))
        return output
    finally:
        try:
            service.close()
        finally:
            engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True);parser.add_argument("--output", required=True)
    parser.add_argument("--mode",choices=["lexical","vector","hybrid"],default="lexical")
    parser.add_argument("--split",choices=["dev","heldout","all"],default="dev")
    parser.add_argument("--chunk-mode",choices=["v2","structured-token-v1"],default="v2")
    parser.add_argument("--tokenizer");parser.add_argument("--tokenizer-sha256",default="")
    parser.add_argument("--allow-cloud",action="store_true");parser.add_argument("--budget")
    try:
        run(parser.parse_args())
    except KnowledgeError as error:
        print(json.dumps({"evaluation_complete": False, "error_code": error.code}))
        raise SystemExit(1) from None

if __name__ == "__main__":
    main()
