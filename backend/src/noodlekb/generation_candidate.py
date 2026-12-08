"""Read frozen candidates unchanged; narrowly verify legacy omission ordering."""
from types import SimpleNamespace

from .errors import KnowledgeError
from .note_contracts import MAX_NOTE_BYTES
from .generation_planning import SECTION_PLAN_VERSION, SECTION_RENDER_POLICY

RENDER_POLICY = "source-unit-order-v2"


def invalid():
    return KnowledgeError("GENERATION_PUBLICATION_INVALID", "原候选无法按固定内容验证，已保留现场，不能换正文沿用旧发布键。", 409)


def candidate_bytes(service, candidate):
    reference = candidate.get("snapshot_ref")
    if not isinstance(reference, str):
        raise invalid()
    path = (service.data_root / reference).resolve()
    if not path.is_relative_to(service.data_root):
        raise invalid()
    try:
        size = path.stat().st_size
    except OSError:
        raise KnowledgeError("SNAPSHOT_MISSING", "原生成候选快照缺失，不能重新生成后沿用原发布键。", 409) from None
    if size > MAX_NOTE_BYTES:
        raise invalid()
    return service._snapshot_bytes(SimpleNamespace(snapshot_ref=reference,
        content_sha256=candidate.get("sha256"), byte_size=candidate.get("byte_size", size)))


def validate_candidate(service, candidate, rendered, material, plan):
    try:
        frozen = candidate_bytes(service, candidate).decode("utf-8")
    except UnicodeError:
        raise invalid() from None
    expected = rendered["markdown"]
    policy = candidate.get("render_policy")
    if plan.get("version") == SECTION_PLAN_VERSION:
        if policy != SECTION_RENDER_POLICY:
            raise invalid()
    elif policy not in (None, RENDER_POLICY):
        raise invalid()
    if frozen != expected:
        if policy is not None or plan.get("version") == SECTION_PLAN_VERSION or not plan["omissions"]:
            raise invalid()
        # R1's only admitted difference is ordering of the exact omission lines.
        marker = "\n## 原文处理说明\n\n"
        prefix, separator, _ = expected.rpartition(marker)
        old_prefix, old_separator, old_tail = frozen.rpartition(marker)
        if not separator or separator != old_separator or prefix != old_prefix:
            raise invalid()
        units = {unit["unit_id"]: unit for unit in material["units"]}
        pieces = [f"- PDF 第 {units[key]['page']} 页 `{key}`：{reason}\n"
                  for key, reason in plan["omissions"].items()]
        if any(old_tail.count(piece) != 1 for piece in pieces):
            raise invalid()
        if old_tail != "".join(sorted(pieces, key=old_tail.index)):
            raise invalid()
    expected_manifest = rendered["manifest"] | {"markdown_sha256": candidate["sha256"]}
    if (candidate.get("manifest") != expected_manifest
            or candidate.get("source_scope") != rendered["source_scope"]):
        raise invalid()
