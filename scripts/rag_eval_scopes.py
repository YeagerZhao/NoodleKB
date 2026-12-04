"""Frozen inputs and real access checks for scoped retrieval evaluation."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from noodlekb.access import AccessService, Actor
from noodlekb.file_lifecycle import path_key
from noodlekb.indexing import normalize_prefix
from noodlekb.models import ClientGrant, SourceFile
from noodlekb.retrieval import _read_args
from noodlekb.service import check_unlinked_path


SCOPED_SCHEMA = "scoped-v2"
V1_SCHEMA = "noodlekb-retrieval-eval-v1"
IDENTITY = ("file_id", "revision_id", "view_id")
QUESTION_FIELDS = {
    "id", "split", "category", "question", "answerable", "necessary_fact_groups", "scope_id",
    "expected_eligible_source_ids",
}
V1_SCOPE_FIELDS = {
    "query_filter", "search_source_ids", "answer_source_ids", "full_corpus_stays_indexed", "scope_note",
}
V1_SCOPE_OVERRIDES = {
    "scope", "scope_id", "expected_eligible_source_ids", "prefix", "query_filter", "actor", "is_owner",
    "client_id", "token", "authorization", "search_source_ids", "source_ids", "filter", "kind", "top_k",
}


@dataclass(frozen=True)
class DeclaredScope:
    client_id: str | None
    directory: str | None
    grants: frozenset[tuple[str, str, str]]


@dataclass(frozen=True)
class PreparedScope:
    actor: Actor
    prefix: str | None
    identities: frozenset[tuple[str, str, str]]
    source_ids: frozenset[str]


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Evaluation scope input contains duplicate JSON keys")
    return result


def _identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) is not None


def _identity(item):
    values = tuple(item.get(key) for key in IDENTITY)
    if not all(_identifier(value) for value in values):
        raise ValueError("Evaluation scope requires a fixed file, revision and view")
    return values


def unique_source_ids(values):
    return (isinstance(values, list) and all(isinstance(item, str) and item for item in values)
            and len(set(values)) == len(values))


def load_scope_manifest(base, dataset):
    name = dataset.get("scope_file")
    digest = dataset.get("scope_sha256")
    if not isinstance(name, str) or not name or not isinstance(digest, str):
        raise ValueError("Evaluation scope requires a frozen local manifest and SHA-256")
    path = (base / name).resolve()
    if Path(name).is_absolute() or not path.is_relative_to(base.resolve()) or not path.is_file():
        raise ValueError("Evaluation scope manifest must be a local file within the dataset directory")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Frozen evaluation scope manifest changed")
    manifest = json.loads(raw, object_pairs_hook=unique_object)
    if (not isinstance(manifest, dict) or set(manifest) != {"scopes"}
            or not isinstance(manifest["scopes"], list) or not manifest["scopes"]):
        raise ValueError("Evaluation scope manifest must declare scopes")
    declared = {}
    for item in manifest["scopes"]:
        if not isinstance(item, dict) or set(item) != {"scope_id", "client_id", "prefix", "grants"}:
            raise ValueError("Evaluation scope declarations accept only identity, directory and fixed grants")
        scope_id, client_id, directory, grants = item["scope_id"], item["client_id"], item["prefix"], item["grants"]
        if not _identifier(scope_id) or scope_id in declared or (client_id is not None and not _identifier(client_id)):
            raise ValueError("Evaluation scope contains an invalid or duplicate identity")
        if directory is not None and (not isinstance(directory, str) or not directory):
            raise ValueError("Evaluation scope directory must be explicit")
        if (not isinstance(grants, list) or (client_id is None and grants)
                or any(not isinstance(grant, dict) or set(grant) != set(IDENTITY) for grant in grants)):
            raise ValueError("Evaluation scope grants must declare fixed revisions and views for a client")
        identities = frozenset(_identity(grant) for grant in grants)
        if len(identities) != len(grants):
            raise ValueError("Evaluation scope contains duplicate grants")
        declared[scope_id] = DeclaredScope(client_id, directory, identities)
    return declared


def validate_scoped_question(question, declared):
    if (not isinstance(question, dict) or set(question) != QUESTION_FIELDS
            or not _identifier(question["scope_id"]) or question["scope_id"] not in declared
            or not unique_source_ids(question["expected_eligible_source_ids"]) or type(question["answerable"]) is not bool):
        raise ValueError("Evaluation scope must be a declared scope_id with eligible IDs for audit only")


def credentials_from_environment(environ):
    owner_key = environ.get("NOODLE_EVAL_OWNER_KEY")
    if not owner_key:
        raise ValueError("Evaluation scope requires its isolated owner credential")
    try:
        tokens = json.loads(environ.get("NOODLE_EVAL_CLIENT_TOKENS", "{}"), object_pairs_hook=unique_object)
    except ValueError:
        raise ValueError("Evaluation scope client credentials are invalid") from None
    if not isinstance(tokens, dict) or any(not _identifier(key) or not isinstance(token, str) or not token
                                           for key, token in tokens.items()):
        raise ValueError("Evaluation scope client credentials are invalid")
    return owner_key, tokens


def prepare_from_environment(service, runtime, declared, environ):
    owner_key, tokens = credentials_from_environment(environ)
    return prepare_scopes(service, runtime, declared, AccessService(service, owner_key), owner_key, tokens)


def _directory_prefix(root, directory, paths):
    if directory is None:
        return None
    prefix = normalize_prefix(directory)
    relative = Path(directory.replace("\\", "/"))
    check_unlinked_path(root, relative)
    if not prefix or not (root / relative).is_dir() or not any(path.startswith(prefix + "/") for path in paths):
        raise ValueError("Evaluation scope must be a real corpus directory")
    return prefix


def prepare_scopes(service, runtime, declared, access, owner_key, client_tokens):
    sources = runtime["sources"]
    if not unique_source_ids([source["source_id"] for source in sources]):
        raise ValueError("Evaluation scope requires unique frozen source IDs")
    corpus = {_identity(source): source for source in sources}
    if len({identity[0] for identity in corpus}) != len(sources):
        raise ValueError("Evaluation scope requires one frozen identity per file")
    expected_paths = {identity[0]: path_key(source["relative_path"]) for identity, source in corpus.items()}
    prepared = {}
    with Session(service.engine) as session:
        paths = dict(session.execute(select(SourceFile.file_id, SourceFile.path_key)).tuples().all())
        if paths != expected_paths:
            raise ValueError("Evaluation scope paths differ from the frozen corpus")
        for scope_id, definition in declared.items():
            token = owner_key if definition.client_id is None else client_tokens.get(definition.client_id)
            actor = access.authenticate(token)
            if actor.client_id != definition.client_id:
                raise ValueError("Evaluation scope credential resolved to the wrong identity")
            prefix = _directory_prefix(service.knowledge_root, definition.directory, paths.values())
            if actor.is_owner:
                allowed = set(corpus)
            else:
                allowed = set(session.execute(select(ClientGrant.file_id, ClientGrant.revision_id, ClientGrant.view_id)
                                              .where(ClientGrant.client_id == actor.client_id)).tuples())
                if allowed != definition.grants or not allowed.issubset(corpus):
                    raise ValueError("Evaluation scope grants differ from frozen file, revision or view declarations")
            eligible = frozenset(identity for identity in allowed if prefix is None
                                 or paths[identity[0]].startswith(prefix + "/"))
            prepared[scope_id] = PreparedScope(actor, prefix, eligible,
                                                frozenset(corpus[identity]["source_id"] for identity in eligible))
    return prepared


def audit_question(question, scope, corpus_source_ids):
    if set(question["expected_eligible_source_ids"]) != scope.source_ids:
        raise ValueError("Evaluation scope audit differs from actual accessible sources")
    groups = question["necessary_fact_groups"]
    if not isinstance(groups, list):
        raise ValueError("Evaluation scope requires frozen original fact groups")
    in_scope = []
    for group in groups:
        alternatives = group.get("alternatives") if isinstance(group, dict) else None
        if not isinstance(alternatives, list) or not alternatives:
            raise ValueError("Evaluation scope requires at least one original source per fact group")
        origins = set()
        for reference in alternatives:
            source_id = reference.get("source_id") if isinstance(reference, dict) else None
            if not isinstance(source_id, str) or source_id not in corpus_source_ids:
                raise ValueError("Evaluation scope fact references must name frozen original sources")
            origins.add(source_id)
        in_scope.append(bool(origins & scope.source_ids))
    if question["answerable"] != (bool(in_scope) and all(in_scope)):
        raise ValueError("Evaluation scope answerability disagrees with accessible original facts")
    return in_scope


def validate_hit(hit, scope):
    identity = _identity(hit)
    if identity not in scope.identities or hit["read_args"] != _read_args(*identity, hit["locator"]):
        raise ValueError("Evaluation scope returned evidence outside its frozen file, revision or view")
    return identity
