"""Finite, transparent ranking experiments over an existing frozen development corpus.

No indexing, schema writes, retries, sealed-question loading, or production configuration changes.
Run with backend's Python and PYTHONPATH=backend/src. All outputs must remain under .local.
"""
import argparse
import hashlib
import math
from numbers import Real
import os
from pathlib import Path
import re
from time import perf_counter

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from noodlekb.access import OWNER
from noodlekb.embeddings import EmbeddingConfig
from noodlekb.index_profiles import IndexProfile, ReferenceTokenizer
from noodlekb.models import ChunkEmbedding, SourceFile
from noodlekb.retrieval import _candidate_is_current, _fragment_matches, _read_args, lexical_candidates
from noodlekb.service import FileService
from noodlekb.test_database import checked_test_database
if __package__:
    from . import evaluate_hybrid as evaluator, rag_eval_scopes as scopes, rag_lexical as lexical
    from .rag_experiment_state import Budget, VectorCache, atomic_json, digest, read_json, text_digest, valid_vector
    from .rag_experiment_providers import ExperimentEmbedding, ExperimentRerank, RerankConfig
else:
    import evaluate_hybrid as evaluator
    import rag_eval_scopes as scopes
    import rag_lexical as lexical
    from rag_experiment_state import Budget, VectorCache, atomic_json, digest, read_json, text_digest, valid_vector
    from rag_experiment_providers import ExperimentEmbedding, ExperimentRerank, RerankConfig


if __package__:
    from .rag_ranking_metrics import VARIANTS, true_cosine, merge, evidence, replay, summarize, carrier_upper_bound
else:
    from rag_ranking_metrics import VARIANTS, true_cosine, merge, evidence, replay, summarize, carrier_upper_bound


def local_path(value):
    path = Path(value).resolve()
    private = Path(__file__).resolve().parents[1] / ".local"
    if not path.is_relative_to(private.resolve()):
        raise ValueError("experiment_output_requires_ignored_local_directory")
    return path


def frozen_runtime(path):
    dataset = read_json(path)
    base = Path(path).resolve().parent
    if dataset.get("status") != "frozen":
        raise ValueError("experiment_requires_frozen_dataset")
    name = dataset["runtime_file"]
    target = (base / name).resolve()
    if Path(name).is_absolute() or not target.is_relative_to(base):
        raise ValueError("experiment_runtime_path_invalid")
    if hashlib.sha256(target.read_bytes()).hexdigest() != dataset["runtime_sha256"]:
        raise ValueError("experiment_runtime_fingerprint_changed")
    runtime = read_json(target)
    if not re.fullmatch(r"g2eval_[0-9a-f]{32}", runtime["schema"]):
        raise ValueError("experiment_requires_isolated_schema")
    return dataset, runtime


def load_development(path):
    dataset, runtime = frozen_runtime(path)
    # Explicitly restrict this optimization runner to the existing dev split.
    if set(dataset["question_files"]) != {"dev"}:
        raise ValueError("experiment_development_only_manifest_required")
    base = Path(path).resolve().parent
    target = (base / dataset["question_files"]["dev"]).resolve()
    if not target.is_relative_to(base) or hashlib.sha256(target.read_bytes()).hexdigest() != dataset["question_sha256"]["dev"]:
        raise ValueError("experiment_development_fingerprint_changed")
    questions = read_json(target)["questions"]
    if not questions or any(q["split"] != "dev" for q in questions) or len({q["id"] for q in questions}) != len(questions):
        raise ValueError("experiment_development_questions_invalid")
    declared = scopes.load_scope_manifest(base, dataset) if dataset.get("schema") == scopes.SCOPED_SCHEMA else None
    for question in questions:
        if declared is not None:
            scopes.validate_scoped_question(question, declared)
        else:
            evaluator.validate_question_scope(question, [s["source_id"] for s in runtime["sources"]])
    return dataset, runtime, questions, declared


def binding(row, sources):
    source = sources[row["file_id"]]
    return {key: row[key] for key in ("file_id", "revision_id", "view_id", "chunk_id")} | {"source_sha256": source["source_sha256"]}


def verify_hit(service, hit, actor=OWNER, prefix=None):
    if not _candidate_is_current(service, hit, actor, prefix, None):
        raise ValueError("experiment_permission_or_version_changed")
    document = service.read_revision(**_read_args(hit["file_id"], hit["revision_id"], hit["view_id"], hit["locator"]), actor=actor)
    if (tuple(document.get(k) for k in scopes.IDENTITY) != tuple(hit[k] for k in scopes.IDENTITY)
            or not _fragment_matches(document, hit["locator"], hit["text"])):
        raise ValueError("experiment_fixed_readback_mismatch")


def postgres_vector(values, dimensions):
    """pgvector returns numpy scalars; normalize only this trusted storage boundary."""
    components = list(values)
    if any(isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value)
           for value in components):
        raise ValueError("experiment_invalid_vector")
    return valid_vector([float(value) for value in components], dimensions)


def import_published(service, runtime, provider):
    """Read only matching published vectors; no partial/profile-mismatched reuse."""
    if provider.protocol != "compatible":
        return {}
    sources = {s["file_id"]: s for s in runtime["sources"]}
    rows = lexical.load_corpus(service).rows
    by_id = {r["chunk_id"]: r for r in rows}
    result = {}
    with Session(service.engine) as session:
        stored = {e.chunk_id: e for e in session.scalars(select(ChunkEmbedding).where(ChunkEmbedding.chunk_id.in_(by_id)))}
        for file_id, source in sources.items():
            file = session.get(SourceFile, file_id)
            chunks = [r for r in rows if r["file_id"] == file_id]
            if (not chunks or file.vector_view_id != source["view_id"]
                    or file.vector_profile_hash != provider.config.profile_hash):
                continue
            inputs = {r["chunk_id"]: service.index_profile.embedding_input(r["title"], r["section_path"], r["text"]) for r in chunks}
            if any(r["chunk_id"] not in stored or stored[r["chunk_id"]].embedding_profile_hash != provider.config.profile_hash
                   or stored[r["chunk_id"]].input_sha256 != text_digest(inputs[r["chunk_id"]]) for r in chunks):
                continue
            for row in chunks:
                entry = stored[row["chunk_id"]]
                verify_hit(service, row)
                key = (source["source_sha256"], text_digest(inputs[row["chunk_id"]]))
                result[key] = {"vector": postgres_vector(entry.embedding, provider.config.dimensions),
                               "origin_schema": runtime["schema"], "origin_chunk_id": entry.chunk_id,
                               "production_profile_hash": entry.embedding_profile_hash}
    return result


def run(args):
    output, cache_path, budget_path = [local_path(p) for p in (args.output, args.cache, args.budget)]
    budget = Budget(budget_path)
    if args.init_budget:
        budget.initialize()
    budget.summary()
    dataset, runtime, questions, declared = load_development(args.dataset)
    tokenizer = ReferenceTokenizer(Path(args.tokenizer), args.tokenizer_sha256) if args.tokenizer else None
    profile = IndexProfile(args.chunk_mode, tokenizer)
    native = args.profile == "V1"
    prefix = "NOODLE_EXPERIMENT_NATIVE_" if native else "EMBEDDING_"
    config = EmbeddingConfig(os.environ.get(prefix+"API_KEY", "cache-only"), os.environ[prefix+("ENDPOINT" if native else "BASE_URL")],
        provider_id=os.environ.get("EMBEDDING_PROVIDER_ID", "dashscope"), model=os.environ.get("EMBEDDING_MODEL", "text-embedding-v4"),
        input_version="title-section-body-v1", chunk_profile=profile.hash)
    if args.allow_cloud and not os.environ.get(prefix+"API_KEY"):
        raise ValueError("experiment_api_key_required")
    provider = ExperimentEmbedding(config, protocol="dashscope-native" if native else "compatible", budget=budget,
        price=os.environ.get("NOODLE_EXPERIMENT_EMBEDDING_PRICE_PER_MILLION"))
    reranker = None
    if args.allow_rerank:
        if not args.allow_cloud:
            raise ValueError("experiment_rerank_requires_cloud_permission")
        reranker = ExperimentRerank(RerankConfig(os.environ["NOODLE_EXPERIMENT_RERANK_ENDPOINT"],
            os.environ["NOODLE_EXPERIMENT_RERANK_API_KEY"], os.environ.get("NOODLE_EXPERIMENT_RERANK_MODEL", "qwen3-rerank")),
            budget=budget, price=os.environ.get("NOODLE_EXPERIMENT_RERANK_PRICE_PER_MILLION"),
            token_counter=tokenizer.count if tokenizer else None,
            token_counter_identity=tokenizer.identity if tokenizer else "utf8-byte-upper-bound")
    checked = checked_test_database(os.environ.get("NOODLE_TEST_DATABASE_URL", ""))
    engine = create_engine(checked.url, connect_args=checked.connect_args(runtime["schema"]))
    service = FileService(engine, Path(runtime["knowledge_root"]), Path(runtime["data_root"]), index_profile=profile)
    cache, rows, traces = VectorCache(cache_path), [], []
    report = {"version": 1, "profile": args.profile, "dataset_sha256": hashlib.sha256(Path(args.dataset).read_bytes()).hexdigest(),
        "runtime_sha256": dataset["runtime_sha256"], "variants": VARIANTS, "historical_unsaved_vectors": "unknown",
        "status": "running", "rows": traces, "stopping_rules": {"no_grid_search": True, "max_extra_expensive_profile": 1,
        "rerank_final_request_reserve": 20, "rerank_same_union_pool": True, "development_rule_requires_core_and_latency_review": True}}
    service.start()
    try:
        evaluator.validate_frozen_sources(service, runtime, lexical=True)
        for source in runtime["sources"]:
            if hashlib.sha256((Path(runtime["knowledge_root"])/source["relative_path"]).read_bytes()).hexdigest() != source["source_sha256"]:
                raise ValueError("experiment_source_bytes_changed")
        prepared = scopes.prepare_from_environment(service, runtime, declared, os.environ) if declared is not None else {}
        sources = {s["file_id"]: s for s in runtime["sources"]}
        aliases = {k: v["source_id"] for k,v in sources.items()}
        rows = list(lexical.load_corpus(service).rows)
        report.update(source_count=len(sources), chunk_count=len(rows), index_profile=profile.definition,
                      embedding_profiles={p: provider.profile(p) for p in ("document", "query")})
        corpus_digest = digest([dict(r) for r in rows])
        def recheck():
            # Re-query live status/grants and exact stored inputs, including on cache hits.
            if declared is not None and scopes.prepare_from_environment(service, runtime, declared, os.environ) != prepared:
                raise ValueError("experiment_permission_or_version_changed")
            with Session(service.engine) as session:
                current = lexical._rows(session, lexical._current_conditions(OWNER, None, None, profile.hash))
            if digest([dict(r) for r in current]) != corpus_digest:
                raise ValueError("experiment_corpus_changed")
        published = import_published(service, runtime, provider)
        if args.legacy_dataset:
            _, legacy_runtime = frozen_runtime(args.legacy_dataset)  # No legacy questions are opened.
            legacy_engine = create_engine(checked.url, connect_args=checked.connect_args(legacy_runtime["schema"]))
            legacy = FileService(legacy_engine, Path(legacy_runtime["knowledge_root"]), Path(legacy_runtime["data_root"]), index_profile=profile)
            legacy.start()
            try:
                evaluator.validate_frozen_sources(legacy, legacy_runtime, lexical=True)
                published.update(import_published(legacy, legacy_runtime, provider))
            finally:
                legacy.stop()
                legacy_engine.dispose()
        documents, fingerprints, vectors, missing = [], {}, {}, []
        for raw in rows:
            row = dict(raw)
            row["input"] = profile.embedding_input(row["title"], row["section_path"], row["text"])
            fp = {"profile": provider.profile("document"), "input_sha256": text_digest(row["input"]), "binding": binding(row, sources)}
            fingerprints[row["chunk_id"]] = fp
            authorize = lambda r=row: (recheck(), verify_hit(service, r))
            vector = cache.get(fp, authorize=authorize)
            imported = published.get((sources[row["file_id"]]["source_sha256"], fp["input_sha256"]))
            if vector is None and imported is not None:
                vector = cache.put(fp, imported["vector"], authorize=authorize, provenance={k:v for k,v in imported.items() if k != "vector"})
            documents.append(row)
            if vector is None:
                missing.append(row)
            else:
                vectors[row["chunk_id"]] = vector
        query_fps, query_vectors = {}, {}
        for q in questions:
            query_fps[q["id"]] = {"profile": provider.profile("query"), "input_sha256": text_digest(q["question"]),
                "binding": {"dataset_runtime_sha256": dataset["runtime_sha256"], "scope_id": q.get("scope_id", "owner-all")}}
            query_vectors[q["id"]] = cache.get(query_fps[q["id"]], authorize=recheck)
        unresolved = [q for q in questions if query_vectors[q["id"]] is None]
        if args.allow_cloud:
            batches = [missing[i:i+10] for i in range(0, len(missing), 10)]
            # Complete-profile estimate before the first request, not a favorable partial run.
            cost = sum(provider.estimate([r["input"] for r in batch]) for batch in batches) + sum(provider.estimate([q["question"]]) for q in unresolved)
            query_batches = [unresolved[i:i+10] for i in range(0, len(unresolved), 10)]
            attempts = len(batches) + len(query_batches)
            budget.preflight("embedding", attempts=attempts, document_inputs=len(missing), seconds=attempts*30, estimated_yuan=cost)
            for batch in batches:
                def authorize_batch():
                    recheck()
                    for row in batch:
                        verify_hit(service, row)
                result = provider.embed([r["input"] for r in batch], purpose="document", authorize=authorize_batch)
                for row, vector in zip(batch, result.vectors, strict=True):
                    vectors[row["chunk_id"]] = cache.put(fingerprints[row["chunk_id"]], vector,
                        authorize=lambda r=row: (recheck(), verify_hit(service, r)), provenance={"live": True, "usage": result.usage})
            for batch in query_batches:
                result = provider.embed([q["question"] for q in batch], purpose="query", authorize=recheck)
                for q, vector in zip(batch, result.vectors, strict=True):
                    query_vectors[q["id"]] = cache.put(query_fps[q["id"]], vector, authorize=recheck,
                                                      provenance={"live": True, "usage": result.usage})
        report["cache"] = {"document_fingerprints": fingerprints, "query_fingerprints": query_fps,
            "reused_or_cached_documents": len(rows)-len(missing), "requested_documents": len(missing) if args.allow_cloud else 0,
            "missing_documents": len(rows)-len(vectors), "missing_queries": sum(v is None for v in query_vectors.values()),
            "document_vector_sha256": {key: digest(vector) for key,vector in vectors.items()},
            "query_vector_sha256": {key: digest(vector) for key,vector in query_vectors.items() if vector is not None}}
        atomic_json(output, report)
        complete = len(vectors) == len(documents) and all(v is not None for v in query_vectors.values())
        for question in questions:
            recheck()
            scope = prepared.get(question.get("scope_id"))
            actor, directory = (scope.actor, scope.prefix) if scope is not None else (OWNER, None)
            eligible = set(scope.source_ids) if scope else set(aliases.values())
            if scope is not None:
                scopes.audit_question(question, scope, set(aliases.values()))
            legal = [r for r in documents if aliases[r["file_id"]] in eligible]
            l20_raw = lexical_candidates(service, question["question"], directory, None, 20, actor)
            by_id = {r["chunk_id"]: r for r in legal}
            l20 = [{**by_id[h["chunk_id"]], **h} for h in l20_raw]
            base = {"id": question["id"], "split": "dev", "answerable": question["answerable"],
                    "necessary_fact_groups": question["necessary_fact_groups"], "scope_id": question.get("scope_id", "owner-all")}
            if complete:
                query_vector = query_vectors[question["id"]]
                started = perf_counter()
                v20 = sorted(({**r, "score": true_cosine(vectors[r["chunk_id"]], query_vector)} for r in legal),
                             key=lambda r: (-r["score"], r["chunk_id"]))[:20]
                trace = replay(question, l20, v20, aliases, eligible)
                trace["evidence_upper_bound"] = {"all_authorized_chunks": carrier_upper_bound(question, legal, aliases, eligible),
                    "actual_union": carrier_upper_bound(question, trace["union"], aliases, eligible)}
                trace["offline_cosine_seconds"] = perf_counter()-started
                base.update(trace)
            else:
                base.update(L20=l20, vector_status="pending_matching_complete_profile", metrics_at_5={"pg": evidence(question, l20[:5], aliases, eligible)})
            for hit in base.get("union", l20):
                verify_hit(service, hit, actor, directory)
            base["readback_ok"] = True
            traces.append(base)
            atomic_json(output, report)
        if reranker and complete:
            triggered = any(any(pool is not None and top is None for pool, top in zip(
                t["candidate_coverage"]["union"]["group_ranks"],
                t["metrics_at_5"][args.rerank_baseline]["group_ranks"])) for t in traces)
            report["rerank_triggered"] = triggered
            if triggered:
                # A development-wide A/B, never a favorable subset of failed questions.
                pools = [t["rankings"][args.rerank_baseline] for t in traces]
                pairs = sum(map(len, pools))
                costs = sum(sum((len(q["question"].encode("utf-8"))+len(c["input"].encode("utf-8"))+2)
                    * reranker.price/1_000_000 for c in pool) for q,pool in zip(questions,pools))
                budget.preflight("rerank", attempts=len(pools), pairs=pairs, estimated_yuan=costs,
                                 reserve_attempts=20, reserve_pairs=800)
                for question, trace, pool in zip(questions, traces, pools):
                    scope = prepared.get(question.get("scope_id"))
                    actor, directory = (scope.actor, scope.prefix) if scope else (OWNER, None)
                    eligible = set(scope.source_ids) if scope else set(aliases.values())
                    def authorize_pool():
                        recheck()
                        for candidate in pool:
                            verify_hit(service, candidate, actor, directory)
                    try:
                        reranked = reranker.rerank(question["question"], pool, authorize=authorize_pool)
                        trace["rerank"] = {k:v for k,v in reranked.items() if k != "ranking"} | {
                            "status": "ok", "same_pool_ids": [r["chunk_id"] for r in pool]}
                        trace["rankings"]["rerank"] = reranked["ranking"]
                        metric = evidence(question, reranked["ranking"][:5], aliases, eligible)
                        trace["metrics_at_5"]["rerank"] = metric
                        prior = trace["metrics_at_5"]["vector"]["group_ranks"]
                        trace["versus_vector"]["rerank"] = {
                            "gained_groups": [i for i,(x,y) in enumerate(zip(prior,metric["group_ranks"])) if x is None and y is not None],
                            "lost_groups": [i for i,(x,y) in enumerate(zip(prior,metric["group_ranks"])) if x is not None and y is None]}
                    except ValueError as error:
                        authorize_pool()  # Revocation/version errors stay fatal.
                        trace["rerank"] = {"status": "failed", "reason": str(error),
                                           "fallback": args.rerank_baseline, "valid_candidate": False}
                    atomic_json(output, report)
            else:
                report["rerank_skip_reason"] = "no_pool_covered_fact_missing_from_top5"
        recheck()
        evaluator.validate_frozen_sources(service, runtime, lexical=True)
        report.update(status="complete" if complete else "pending_vectors", summary=summarize(traces), budget=budget.summary())
        atomic_json(output, report)
        return report
    except Exception as error:
        code = str(error) if isinstance(error, ValueError) and re.fullmatch(r"experiment_[a-z_]+", str(error)) else getattr(error, "code", "experiment_run_failed")
        report.update(status="failed", error=code, budget=budget.summary())
        atomic_json(output, report)
        raise
    finally:
        service.stop()
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dataset", "output", "cache", "budget"):
        parser.add_argument("--"+name, required=True)
    parser.add_argument("--init-budget", action="store_true")
    parser.add_argument("--profile", choices=["V0", "V1"], default="V0")
    parser.add_argument("--chunk-mode", choices=["v2", "structured-token-v1"], default="structured-token-v1")
    parser.add_argument("--tokenizer"); parser.add_argument("--tokenizer-sha256")
    parser.add_argument("--legacy-dataset")
    parser.add_argument("--allow-cloud", action="store_true")
    parser.add_argument("--allow-rerank", action="store_true")
    parser.add_argument("--rerank-baseline", choices=list(VARIANTS), default="rrf_equal_k60")
    args = parser.parse_args()
    try:
        report = run(args)
    except Exception:
        print("experiment_failed: inspect private report/configuration; no automatic retry")
        return 1
    print("experiment_status="+report["status"]+" questions="+str(len(report["rows"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
