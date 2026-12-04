"""Read-only lexical diagnosis on an explicitly frozen local test corpus.

Never uploads, parses, indexes, embeds or reads a held-out split implicitly.
Detailed output contains private evidence and must stay under .local/.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import sys
from time import perf_counter

from sqlalchemy import create_engine, text

from evaluate_hybrid import supported, validate_frozen_sources, validate_question_scope
from noodlekb.access import OWNER
from noodlekb.index_profiles import IndexProfile, ReferenceTokenizer
from noodlekb.retrieval import _fragment_matches, _read_args
from noodlekb.service import FileService
from noodlekb.test_database import checked_test_database
from rag_lexical import compare_lexical, load_corpus

ROOT = Path(__file__).resolve().parents[1]


def read_frozen(path, fingerprint):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != fingerprint:
        raise ValueError("Frozen input fingerprint changed")
    return json.loads(raw.decode("utf-8"))


def coverage(question, hits, aliases, k):
    ranks = [next((i for i, hit in enumerate(hits[:k], 1)
                   if any(supported(hit, aliases[hit["file_id"]], ref)
                          for ref in group["alternatives"])), None)
             for group in question["necessary_fact_groups"]]
    covered = sum(rank is not None for rank in ranks)
    first = min((rank for rank in ranks if rank is not None), default=None)
    return {"group_ranks": ranks, "covered_groups": covered, "necessary_groups": len(ranks),
            "recall": covered / len(ranks) if ranks else None,
            "hit": int(first is not None) if ranks else None,
            "mrr": 1 / first if first else (0 if ranks else None),
            "complete": covered == len(ranks) if ranks else None}


def verify_hits(service, hits):
    for hit in hits:
        args = _read_args(hit["file_id"], hit["revision_id"], hit["view_id"], hit["locator"])
        document = service.read_revision(**args, actor=OWNER)
        if not _fragment_matches(document, hit["locator"], hit["text"]):
            raise ValueError("Diagnostic evidence cannot be reconstructed")
        hit["read_args"] = args


def history_rows(paths, dataset_hash, profile_hash, service):
    result = {}
    for path in paths:
        document = json.loads(path.read_text(encoding="utf-8"))
        if document["dataset_sha256"] != dataset_hash or document["index_profile_hash"] != profile_hash:
            raise ValueError("Historical input/configuration differs from this frozen corpus")
        mode = document["mode"]
        for row in document["questions"]:
            if (row["id"], mode) in result:
                raise ValueError("Duplicate historical route/question")
            verify_hits(service, row["hits"])
            # Only the saved ranks exist. Never infer an absent historical Top20.
            result[row["id"], mode] = {"saved_top_k": 5, "top20_available": False,
                "hits": row["hits"], "artifact_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    return result


def fact_diagnostics(question, corpus, comparison, aliases, old):
    full = {item["chunk_id"]: item for item in corpus.chunks}
    output = []
    for group in question["necessary_fact_groups"]:
        carriers = [item for item in full.values()
                    if any(supported(item, aliases[item["file_id"]], ref) for ref in group["alternatives"])]
        carrier_ids = {item["chunk_id"] for item in carriers}
        routes = {}
        for route in ("pg", "bm25"):
            routes[route] = [i for i, hit in enumerate(comparison[route], 1) if hit["chunk_id"] in carrier_ids]
        for route in ("vector", "hybrid"):
            saved = old.get((question["id"], route))
            routes["historical_" + route] = ([i for i, hit in enumerate(saved["hits"], 1)
                                             if hit["chunk_id"] in carrier_ids] if saved else None)
        output.append({"group_id": group["id"],
            "parsed_alternative_count": sum(ref.get("projection_status") != "PARSE_GAP" for ref in group["alternatives"]),
            "complete_chunk_ids": sorted(carrier_ids),
            "pg_matching_carriers": sorted(carrier_ids & set(comparison["matching_chunk_ids"])),
            "carrier_terms": {key: corpus.term_frequencies[key] for key in sorted(carrier_ids)},
            "route_ranks": routes, "historical_vector_top20": "not saved; unknown"})
    return output


def aggregate(rows, route, k):
    answerable = [row for row in rows if row["answerable"]]
    values = [row[route][str(k)] for row in answerable]
    return {"answerable_count": len(values),
            "recall": statistics.mean(row["recall"] for row in values) if values else None,
            "hit": statistics.mean(row["hit"] for row in values) if values else None,
            "mrr": statistics.mean(row["mrr"] for row in values) if values else None,
            "complete_count": sum(row["complete"] for row in values),
            "complete_rate": statistics.mean(row["complete"] for row in values) if values else None}


def run(args):
    dataset_path = Path(args.dataset).resolve()
    raw = dataset_path.read_bytes(); dataset = json.loads(raw.decode("utf-8"))
    if dataset.get("status") != "frozen":
        raise ValueError("A frozen dataset is required")
    runtime = read_frozen(dataset_path.parent / dataset["runtime_file"], dataset["runtime_sha256"])
    questions = []
    for split in (["dev", "heldout"] if args.split == "all" else [args.split]):
        questions.extend(read_frozen(dataset_path.parent / dataset["question_files"][split],
                                     dataset["question_sha256"][split])["questions"])
    aliases = {row["file_id"]: row["source_id"] for row in runtime["sources"]}
    for question in questions:
        validate_question_scope(question, list(aliases.values()))
    if len({row["id"] for row in questions}) != len(questions):
        raise ValueError("Duplicate question identity")
    if not re.fullmatch(r"g2eval_[0-9a-f]{32}", runtime["schema"]):
        raise ValueError("Only an existing generated evaluation schema is permitted")
    output = Path(args.output).resolve()
    if not output.is_relative_to(ROOT / ".local"):
        raise ValueError("Private diagnostics output must stay under .local")
    config = checked_test_database(os.environ.get("NOODLE_TEST_DATABASE_URL", ""))
    connect = config.connect_args(runtime["schema"])
    connect["options"] += " -cdefault_transaction_read_only=on"
    engine = create_engine(config.url, connect_args=connect)
    profile = IndexProfile("structured-token-v1", ReferenceTokenizer(Path(args.tokenizer), args.tokenizer_sha256))
    service = FileService(engine, Path(runtime["knowledge_root"]), Path(runtime["data_root"]), index_profile=profile)
    service.start()
    try:
        with engine.connect() as connection:
            if connection.scalar(text("show transaction_read_only")) != "on":
                raise ValueError("Diagnosis must be read-only")
        validate_frozen_sources(service, runtime, lexical=True)
        corpus = load_corpus(service)
        old = history_rows([Path(path) for path in args.history], hashlib.sha256(raw).hexdigest(), profile.hash, service)
        rows = []
        for question in questions:
            comparison = compare_lexical(service, question["question"], limit=20, corpus=corpus)
            for route in ("pg", "bm25"):
                verify_hits(service, comparison[route])
            row = {"id": question["id"], "answerable": question["answerable"], "category": question["category"],
                   "split_role": "development/regression; historical heldout already seen", "comparison": comparison,
                   "readback_ok": True}
            for route in ("pg", "bm25"):
                row[route] = {str(k): coverage(question, comparison[route], aliases, k) for k in (5, 20)}
            row["facts"] = fact_diagnostics(question, corpus, comparison, aliases, old)
            rows.append(row)
        validate_frozen_sources(service, runtime, lexical=True)
        report = {"schema": "noodlekb-lexical-diagnosis-v1", "dataset_sha256": hashlib.sha256(raw).hexdigest(),
                  "index_profile": profile.definition, "index_profile_hash": profile.hash,
                  "source_count": len(runtime["sources"]), "chunk_count": len(corpus.chunks),
                  "cloud_calls": 0, "database_read_only": True,
                  "summary": {route: {str(k): aggregate(rows, route, k) for k in (5, 20)} for route in ("pg", "bm25")},
                  "historical_top20": "not saved; unknown; no new embedding requested", "questions": rows}
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({key: report[key] for key in ("source_count", "chunk_count", "cloud_calls", "summary")}, ensure_ascii=False))
        return report
    finally:
        service.stop(); engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True); parser.add_argument("--output", required=True)
    parser.add_argument("--split", choices=["dev", "heldout", "all"], default="dev")
    parser.add_argument("--tokenizer", required=True); parser.add_argument("--tokenizer-sha256", required=True)
    parser.add_argument("--history", action="append", default=[])
    try:
        run(parser.parse_args())
    except Exception as error:
        # Detailed DB/provider exceptions may contain private connection settings.
        print(json.dumps({"complete": False, "error_type": type(error).__name__}), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
