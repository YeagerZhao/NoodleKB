"""One current-runtime eligibility check for generation and unfinished publication."""
from .errors import KnowledgeError


def require_current_generation(service, frozen_input, *, frozen_candidate=False):
    resolve = getattr(service, "generation_profile", None)
    if not callable(resolve):
        raise KnowledgeError("GENERATION_MODEL_UNAVAILABLE", "未配置笔记生成模型。", 503)
    # The resolver is injected by this daemon, never accepted from an HTTP body/job.
    current = resolve()
    legacy = getattr(service, "generation_legacy_frozen_profile", None)
    if current != frozen_input.get("model_profile_hash") and not (
            frozen_candidate and callable(legacy) and legacy() == frozen_input.get("model_profile_hash")):
        raise KnowledgeError("GENERATION_PROFILE_CHANGED", "生成配置已变化，请建立新任务。", 409)

    if frozen_input.get("visual_profile_hash"):
        visual = getattr(service, "generation_visual_profile", None)
        if frozen_input.get("allow_visual_cloud") is not True or not callable(visual):
            raise KnowledgeError("GENERATION_VISUAL_CLOUD_NOT_ALLOWED", "此任务没有可用的视觉外发授权。", 403)
        if visual(frozen_input["visual_profile_hash"]) != frozen_input["visual_profile_hash"]:
            raise KnowledgeError("GENERATION_PROFILE_CHANGED", "视觉配置已变化，请建立新任务。", 409)
