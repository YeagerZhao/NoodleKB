"""Frozen answer evaluation with an injected, already-started local service.

Library entry points: load_inputs, make_freeze_manifest, evaluate_inputs. The
trusted local service factory owns provider configuration, budgets and caches;
this runner never builds an index or supplies credentials on its own.
"""
import argparse
import hashlib
import importlib
import json
import os
from pathlib import Path
import re

from noodlekb.qa_context import (CONTEXT_SCHEMA_VERSION, MAX_CONTEXT_REFERENCE_TOKENS,
                                 MAX_HIT_REFERENCE_TOKENS, context_profile_hash)

if __package__:
    from . import rag_eval_scopes as scopes
    from .evaluate_hybrid import validate_frozen_sources, validate_question_scope
    from .rag_answer_evaluation import aggregate, configuration_for, evaluate_question
else:
    import rag_eval_scopes as scopes
    from evaluate_hybrid import validate_frozen_sources, validate_question_scope
    from rag_answer_evaluation import aggregate, configuration_for, evaluate_question

ROOT = Path(__file__).resolve().parents[1]
FREEZE_SCHEMA = "noodlekb-answer-freeze-v2"


def _json(path):
    raw = Path(path).read_bytes()
    return json.loads(raw, object_pairs_hook=scopes.unique_object), hashlib.sha256(raw).hexdigest()


def _local_file(base, name, digest):
    path = (base / name).resolve()
    if Path(name).is_absolute() or not path.is_relative_to(base.resolve()):
        raise ValueError("Frozen evaluation inputs must remain inside the dataset directory")
    document, actual = _json(path)
    if actual != digest:
        raise ValueError("Frozen evaluation input fingerprint changed")
    return document


def code_fingerprints(repository_root=ROOT):
    """Hash implementation only; never enumerate or decode sealed question files."""
    root = Path(repository_root)
    paths = list((root / "backend/src/noodlekb").glob("*.py"))
    paths += list((root / "scripts").glob("rag_*.py"))
    paths += list((root / "scripts").glob("evaluate_*.py"))
    if not paths:
        raise ValueError("No evaluation implementation found for configuration freeze")
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(set(paths))}


def make_freeze_manifest(dataset_path, configuration, *, repository_root=ROOT):
    """Return a manifest for the caller to save before unsealing; read metadata only."""
    _check_configuration(configuration)
    dataset, digest = _json(dataset_path)
    return {"schema": FREEZE_SCHEMA, "dataset_sha256": digest,
            "runtime_sha256": dataset["runtime_sha256"], "scope_sha256": dataset.get("scope_sha256"),
            "question_sha256": dataset["question_sha256"],
            "configuration": configuration, "code_sha256": code_fingerprints(repository_root)}


def _check_configuration(configuration):
    required = {"mode", "allow_query_cloud", "allow_generation_cloud", "allow_rerank_cloud", "index_profile_hash",
                "embedding_profile_hash", "answer_profile_hash", "answer_model", "expected_actual_model",
                "prompt_hash", "context", "experiment", "rerank_policy_allowed", "rerank_profile_hash", "rerank_model"}
    if not isinstance(configuration, dict) or set(configuration) != required:
        raise ValueError("Freeze requires actual model, prompt, profile and context configuration")
    if (any(not isinstance(configuration[key], str) or not configuration[key]
            for key in ("index_profile_hash", "answer_profile_hash", "answer_model", "expected_actual_model", "prompt_hash"))
            or not isinstance(configuration["context"], dict)
            or set(configuration["context"]) != {"max_reference_tokens", "counter_identity", "input_token_limit", "max_output_tokens",
                                                  "context_schema_version", "context_profile_hash", "expansion", "max_hit_reference_tokens"}
            or not isinstance(configuration["experiment"], dict)):
        raise ValueError("Freeze requires explicit model/profile/context identities")
    context = configuration["context"]
    if (configuration["mode"] not in {"lexical", "vector", "hybrid"}
            or any(type(configuration[key]) is not bool for key in ("allow_query_cloud", "allow_generation_cloud", "allow_rerank_cloud", "rerank_policy_allowed"))
            or context["max_reference_tokens"] != MAX_CONTEXT_REFERENCE_TOKENS
            or not isinstance(context["counter_identity"], str) or not context["counter_identity"]
            or context["counter_identity"] == "injected-reference"
            or type(context["input_token_limit"]) is not int or type(context["max_output_tokens"]) is not int
            or not 0 < context["max_output_tokens"] < context["input_token_limit"]):
        raise ValueError("Freeze requires fixed mode, permissions and an identified context counter")
    if (context["expansion"] not in ("none", "adjacent")
            or context["context_schema_version"] != CONTEXT_SCHEMA_VERSION
            or context["max_hit_reference_tokens"] != MAX_HIT_REFERENCE_TOKENS
            or context["context_profile_hash"] != context_profile_hash(context["expansion"], context["counter_identity"])):
        raise ValueError("Freeze context schema, expansion, profile or per-hit limit changed")
    if configuration["allow_rerank_cloud"] and (configuration["mode"] != "hybrid"
            or configuration["rerank_policy_allowed"] is not True
            or any(not isinstance(configuration[key], str) or not configuration[key]
                   for key in ("rerank_profile_hash", "rerank_model"))):
        raise ValueError("Declared rerank freeze requires hybrid mode, configured model/profile and global permission")
    # Serialize now: later mutation or a provider object must not silently escape the freeze.
    json.dumps(configuration, allow_nan=False)


def validate_freeze(manifest_path, dataset, digest, configuration, *, repository_root=ROOT):
    _check_configuration(configuration)
    manifest, manifest_digest = _json(manifest_path)
    if manifest.get("schema") != FREEZE_SCHEMA:
        raise ValueError("Historical answer freeze schema is not valid for the current context protocol")
    expected = {"schema": FREEZE_SCHEMA, "dataset_sha256": digest,
                "runtime_sha256": dataset["runtime_sha256"], "scope_sha256": dataset.get("scope_sha256"),
                "question_sha256": dataset["question_sha256"], "configuration": configuration,
                "code_sha256": code_fingerprints(repository_root)}
    if manifest != expected:
        raise ValueError("Frozen answer evaluation data, scope, code or model/prompt/context configuration changed")
    return manifest_digest


def load_inputs(dataset_path, split="dev", *, freeze_manifest=None, configuration=None, repository_root=ROOT):
    """Validate freeze BEFORE opening only the requested question split(s)."""
    if split not in {"dev", "heldout", "all"}:
        raise ValueError("Unknown answer evaluation split")
    if split != "dev" and (freeze_manifest is None or configuration is None):
        raise ValueError("Heldout/all answer evaluation requires a configuration freeze manifest")
    path = Path(dataset_path).resolve()
    dataset, digest = _json(path)
    if dataset.get("status") != "frozen":
        raise ValueError("Answer evaluation requires a frozen dataset")
    freeze_digest = None
    if freeze_manifest is not None:
        if configuration is None:
            raise ValueError("Configuration is required to validate the freeze manifest")
        freeze_digest = validate_freeze(freeze_manifest, dataset, digest, configuration, repository_root=repository_root)
    scoped = dataset.get("schema") == scopes.SCOPED_SCHEMA
    if not scoped and dataset.keys() & {"scope_file", "scope_sha256"}:
        raise ValueError("Scope manifests require scoped-v2 evaluation")
    runtime = _local_file(path.parent, dataset["runtime_file"], dataset["runtime_sha256"])
    if not re.fullmatch(r"g2eval_[0-9a-f]{32}", runtime["schema"]):
        raise ValueError("Only a generated isolated evaluation schema is supported")
    declared = scopes.load_scope_manifest(path.parent, dataset) if scoped else None
    questions = []
    for part in (["dev", "heldout"] if split == "all" else [split]):
        document = _local_file(path.parent, dataset["question_files"][part], dataset["question_sha256"][part])
        questions.extend(document["questions"])
    if len({question["id"] for question in questions}) != len(questions):
        raise ValueError("Duplicate frozen answer question identity")
    source_ids = [row["source_id"] for row in runtime["sources"]]
    for question in questions:
        if scoped:
            scopes.validate_scoped_question(question, declared)
        else:
            validate_question_scope(question, source_ids)
    return {"dataset": dataset, "dataset_path": path, "dataset_sha256": digest, "runtime": runtime,
            "declared_scopes": declared, "questions": questions, "split": split,
            "freeze_manifest": freeze_manifest, "freeze_sha256": freeze_digest, "frozen_configuration": configuration,
            "repository_root": repository_root}


def _validate_input_files(inputs):
    path, dataset = inputs["dataset_path"], inputs["dataset"]
    if (inputs.get("freeze_manifest") is not None
            and hashlib.sha256(Path(inputs["freeze_manifest"]).read_bytes()).hexdigest() != inputs.get("freeze_sha256")):
        raise ValueError("Answer evaluation freeze manifest changed during evaluation")
    if hashlib.sha256(path.read_bytes()).hexdigest() != inputs["dataset_sha256"]:
        raise ValueError("Frozen answer dataset metadata changed during evaluation")
    _local_file(path.parent, dataset["runtime_file"], dataset["runtime_sha256"])
    if inputs["declared_scopes"] is not None:
        scopes.load_scope_manifest(path.parent, dataset)
    for part in (["dev", "heldout"] if inputs["split"] == "all" else [inputs["split"]]):
        _local_file(path.parent, dataset["question_files"][part], dataset["question_sha256"][part])


def _validate_corpus(service, runtime, mode):
    validate_frozen_sources(service, runtime, lexical=True, vector=mode != "lexical")
    for source in runtime["sources"]:
        if hashlib.sha256((Path(runtime["knowledge_root"]) / source["relative_path"]).read_bytes()).hexdigest() != source["source_sha256"]:
            raise ValueError("Frozen original source fingerprint changed")


def evaluate_inputs(service, inputs, *, mode="vector", allow_query_cloud=False, allow_generation_cloud=False, allow_rerank_cloud=False, expansion="none"):
    """Library runner; preserve caller-owned caches/budgets, propagate all errors."""
    settings = {"mode": mode, "allow_query_cloud": allow_query_cloud, "allow_generation_cloud": allow_generation_cloud,
                "allow_rerank_cloud": allow_rerank_cloud, "expansion": expansion}
    actual = configuration_for(service, **settings)
    if inputs["split"] != "dev" and not inputs.get("freeze_manifest"):
        raise ValueError("Heldout/all answer evaluation requires a verified freeze manifest")
    if inputs.get("freeze_manifest"):
        validate_freeze(inputs["freeze_manifest"], inputs["dataset"], inputs["dataset_sha256"], actual,
                        repository_root=inputs.get("repository_root", ROOT))
    if inputs.get("frozen_configuration") is not None and inputs["frozen_configuration"] != actual:
        raise ValueError("Actual service configuration differs from frozen answer inputs")
    _validate_input_files(inputs)
    runtime, declared = inputs["runtime"], inputs["declared_scopes"]
    aliases = {item["file_id"]: item["source_id"] for item in runtime["sources"]}
    _validate_corpus(service, runtime, mode)
    prepared = scopes.prepare_from_environment(service, runtime, declared, os.environ) if declared is not None else {}
    rows = []
    for question in inputs["questions"]:
        scope = prepared[question["scope_id"]] if declared is not None else None
        rows.append(evaluate_question(service, question, aliases, scope, mode=mode,
                                     allow_query_cloud=allow_query_cloud, allow_generation_cloud=allow_generation_cloud,
                                     allow_rerank_cloud=allow_rerank_cloud, expansion=expansion))
    _validate_corpus(service, runtime, mode)
    _validate_input_files(inputs)
    if declared is not None and scopes.prepare_from_environment(service, runtime, declared, os.environ) != prepared:
        raise ValueError("Answer evaluation scope changed during scoring")
    if configuration_for(service, **settings) != actual:
        raise ValueError("Answer evaluation configuration changed during scoring")
    if inputs.get("freeze_manifest"):
        validate_freeze(inputs["freeze_manifest"], inputs["dataset"], inputs["dataset_sha256"], actual,
                        repository_root=inputs.get("repository_root", ROOT))
    return {"schema": "noodlekb-answer-evaluation-v2", "dataset_sha256": inputs["dataset_sha256"],
            "scope_sha256": inputs["dataset"].get("scope_sha256"), "split": inputs["split"],
            "freeze_sha256": inputs.get("freeze_sha256"),
            "configuration": configuration_for(service, mode=mode, allow_query_cloud=allow_query_cloud,
                                               allow_generation_cloud=allow_generation_cloud, allow_rerank_cloud=allow_rerank_cloud, expansion=expansion),
            "summary": aggregate(rows), "questions": rows, "human_review": "pending"}


def run(args):
    target = Path(args.output).resolve()
    if not target.is_relative_to(ROOT / ".local"):
        raise ValueError("Private answer evaluation output must remain under .local")
    # Gate before loading the caller's factory as well as before decoding questions.
    if args.split != "dev" and not args.freeze_manifest:
        raise ValueError("Heldout/all answer evaluation requires --freeze-manifest")
    if args.freeze_manifest:
        dataset, digest = _json(args.dataset)
        manifest, _ = _json(args.freeze_manifest)
        validate_freeze(args.freeze_manifest, dataset, digest, manifest.get("configuration"))
    module, name = args.service_factory.rsplit(":", 1)
    service = getattr(importlib.import_module(module), name)(args)
    settings = {"mode": args.mode, "allow_query_cloud": args.allow_query_cloud,
                "allow_generation_cloud": args.allow_generation_cloud, "allow_rerank_cloud": args.allow_rerank_cloud,
                "expansion": args.expansion}
    try:
        configuration = configuration_for(service, **settings)
        inputs = load_inputs(args.dataset, args.split, freeze_manifest=args.freeze_manifest, configuration=configuration)
        result = evaluate_inputs(service, inputs, **settings)
        if result["configuration"] != configuration:
            raise ValueError("Answer configuration changed during evaluation")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"evaluation_complete": True, "human_review": "pending", "summary": result["summary"]}))
        return result
    finally:
        close = getattr(service, "close", None)
        (close if callable(close) else service.stop)()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--service-factory", required=True, help="trusted module:function returning an already-started, budgeted service")
    parser.add_argument("--split", choices=["dev", "heldout", "all"], default="dev")
    parser.add_argument("--freeze-manifest")
    parser.add_argument("--mode", choices=["lexical", "vector", "hybrid"], default="vector")
    parser.add_argument("--allow-query-cloud", action="store_true")
    parser.add_argument("--allow-generation-cloud", action="store_true")
    parser.add_argument("--allow-rerank-cloud", action="store_true")
    parser.add_argument("--expansion", choices=["none", "adjacent"], default="none")
    run(parser.parse_args())


if __name__ == "__main__":
    main()
