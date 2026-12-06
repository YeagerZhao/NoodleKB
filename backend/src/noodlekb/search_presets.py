"""Two explicit retrieval presets; mandatory-stage failures never return partial hits."""
from dataclasses import dataclass
import hashlib
import json
from time import perf_counter

from .errors import KnowledgeError
from .provider_http import public_error_message
from .query_translation import TranslationError


@dataclass(frozen=True)
class PresetState:
    translation_client: object
    translation_profile: str


def validate_preset(preset, mode, top_k):
    if not isinstance(preset, str) or preset not in {"fast", "enhanced"}:
        raise KnowledgeError("INVALID_SEARCH_PRESET", "preset仅支持fast或enhanced。", 422)
    if mode is not None:
        raise KnowledgeError("CONFLICTING_SEARCH_OPTIONS", "preset不能与显式mode同时使用。", 422)
    if type(top_k) is not int or not 1 <= top_k <= 5:
        raise KnowledgeError("INVALID_RANGE", "预设top_k须为1至5。", 422)


def _translation_policy(service, state):
    service._require_running()
    if (not service.allow_translation_cloud or service.translation_client is not state.translation_client
            or state.translation_client.config.profile_hash != state.translation_profile):
        raise KnowledgeError("TRANSLATION_CONFIGURATION_CHANGED", "查询翻译配置或外发许可已变化。", 409)


def verify_preset_current(service, result):
    state = getattr(result, "preset_state", None)
    if state is not None:
        _translation_policy(service, state)


def preset_candidates(service, query, prefix, kind, top_k, actor, allow_cloud, allow_rerank_cloud, preset):
    from .vector_retrieval import vector_candidates
    from .rerank_retrieval import validate_request, rerank_candidates

    started = perf_counter()
    if type(allow_rerank_cloud) is not bool:
        raise KnowledgeError("INVALID_PERMISSION", "重排外发许可必须为布尔值。", 422)
    translation_info, state, rerank_info, rerank_state = None, None, None, None
    if preset == "fast":
        candidates, vector_info = vector_candidates(service, query, prefix, kind, 5, actor, allow_cloud)
    else:
        if not allow_rerank_cloud:
            raise KnowledgeError("RERANK_NOT_AUTHORIZED", "增强档需要本次重排外发许可。", 403)
        validate_request(service, "hybrid", True)
        client = service.translation_client
        if client is None:
            raise KnowledgeError("TRANSLATION_NOT_CONFIGURED", "尚未配置查询翻译服务。", 503)
        if not allow_cloud or not service.allow_translation_cloud:
            raise KnowledgeError("TRANSLATION_NOT_AUTHORIZED", "本次查询尚未允许翻译外发。", 403)
        pending_state = PresetState(client, client.config.profile_hash)
        translation_box = {}

        def translate(embedding_scope_permitted):
            def permit():
                _translation_policy(service, pending_state)
                if not embedding_scope_permitted():
                    return False
                if service.translation_before_send is not None and service.translation_before_send(query) is False:
                    return False
                _translation_policy(service, pending_state)
                return embedding_scope_permitted()
            try:
                translated = client.translate(query, before_send=permit)
            except TranslationError as error:
                code = error.code.upper()
                raise KnowledgeError(code, public_error_message(error, "查询翻译"), 403 if code == "TRANSLATION_NOT_AUTHORIZED" else 503) from None
            _translation_policy(service, pending_state)
            if translated.profile_hash != pending_state.translation_profile:
                raise KnowledgeError("TRANSLATION_CONFIGURATION_CHANGED", "查询翻译配置已变化。", 409)
            translation_box.update(text=translated.text, target_language=translated.target_language,
                                   usage=translated.usage, elapsed_seconds=translated.elapsed_seconds,
                                   model=translated.model, profile_hash=translated.profile_hash)
            return translated.text

        vectors, vector_info = vector_candidates(service, query, prefix, kind, 20, actor, allow_cloud,
                                                 translate_query=translate)
        if vector_info["eligible_files"] and not vector_info["indexed_files"]:
            raise KnowledgeError("VECTOR_INDEX_NOT_READY", "获准资料尚无可用向量索引，请先建立索引。", 409)
        if translation_box:
            from .bm25_retrieval import bm25_candidates
            lexical = bm25_candidates(service, query, prefix, kind, 20, actor, translation=translation_box["text"])
            state = pending_state
            translation_info = {"actual": True, **{k: v for k, v in translation_box.items() if k != "text"}}
        else:
            # No currently authorized indexed source: zero hits is a successful empty result.
            lexical = []
            translation_info = {"actual": False, "usage": "not_requested", "skipped_reason": "empty_authorized_index"}
        candidates, rerank_info, rerank_state = rerank_candidates(
            service, query, lexical, vectors, actor, prefix, kind, vector_info, weights=(2.0, 3.0))
        if not candidates and rerank_info.get("degraded_reason") == "RERANK_EMPTY_POOL":
            rerank_info.update(degraded_reason=None, skipped_reason="empty_pool")
        if state is not None:
            _translation_policy(service, state)
    if vector_info["eligible_files"] and not vector_info["indexed_files"]:
        raise KnowledgeError("VECTOR_INDEX_NOT_READY", "获准资料尚无可用向量索引，请先建立索引。", 409)
    fingerprint = {
        "preset": preset, "index_profile": service.index_profile.hash,
        "embedding_profile": vector_info["profile_hash"], "query_variant": "raw" if preset == "fast" else "unit-mean",
        "translation_profile": state.translation_profile if state else None,
        "rrf": {"k": 10, "weights": [2, 3], "depth": 20} if preset == "enhanced" else None,
        "rerank_profile": rerank_info["profile_hash"] if rerank_info else None,
    }
    metadata = {"requested_preset": preset, "actual_preset": preset, "preset_completed": True,
                "search_profile_hash": hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest(),
                "preset_seconds": perf_counter()-started}
    if translation_info is not None:
        metadata["translation"] = translation_info
    return candidates[:top_k], vector_info, rerank_info, rerank_state, state, metadata
