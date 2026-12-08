"""Reader-facing diagnostics; never used to authorize or replay publication."""
from .provider_http import ProviderFailure
from .errors import KnowledgeError

RECOVERY_POLICY = "bounded-generation-recovery-v1"
CLOSEOUT_DELIVERY_POLICY = "graceful-closeout-v1"
_TRANSIENT = {"connection", "timeout", "rate_limited", "unavailable"}


def retryable(diagnostic, *, visual=False):
    if not diagnostic:
        return False
    category = diagnostic.get("classification")
    return category in _TRANSIENT or (visual and category == "invalid_response"
                                      and diagnostic.get("http_status") == 200)


def next_send_budget(prior, attempt, *, recovery=False):
    count = prior.get("reserved", 0)
    if (count >= 3
            or (recovery and (not count or (prior.get("recovery") and prior.get("attempt") != attempt)))
            or (not recovery and (count >= 2 or prior.get("recovery") or (count and prior.get("attempt") != attempt)))):
        raise KnowledgeError("GENERATION_SEND_BUDGET_EXHAUSTED", "No verified send slot remains for this step.", 409)
    return {"reserved": count + 1, "attempt": attempt, "recovery": recovery}


def budgeted_permit(guard, jobs, job_id, attempt, key, *, recovery=False):
    def permit():
        return guard()

    def reserve():
        permit()
        jobs.reserve_generation_send(job_id, attempt, key, recovery=recovery)

    permit.reserve_physical_send = reserve
    return permit


def provider_diagnostic(error):
    failure = getattr(error, "failure", None)
    if not isinstance(failure, ProviderFailure):
        return None
    status = failure.status
    return {
        "provider_id": failure.provider_id, "model": failure.model,
        "classification": failure.category,
        "http_status": status if type(status) is int and 100 <= status <= 599 else None,
        "physical_sends": failure.attempts if type(failure.attempts) is int and failure.attempts >= 0 else None,
        "provider_request_id": getattr(failure, "request_id", None),
        "usage": "unknown",
    }


def outcome_projection(job):
    """Summarize known facts without repurposing the existing state/error fields."""
    progress = job.get("progress") or {}
    result = job.get("result") or {}
    code = job.get("error_code")
    prep = progress.get("managed_preparation") or {}
    dispatch = progress.get("atomic_parallel") or {}
    review = progress.get("advisory_review") or {}
    repair = progress.get("v4_repair") or progress.get("advisory_repair") or {}
    missing = sorted({key for row in progress.get("section_failures", ()) for key in row["atom_keys"]})
    completed, total = dispatch.get("completed"), dispatch.get("total")
    if progress.get("managed_saved") or job.get("state") == "COMPLETED":
        save = "saved"
    else:
        save = result.get("save_state", "not_confirmed")
    reasons = []
    if code in {"GENERATION_INPUT_CHANGED", "GENERATION_SEND_DENIED", "GENERATION_NOT_AUTHORIZED",
                "GENERATION_ATOM_HASH_MISMATCH", "HOST_PUBLISH_NOT_ALLOWED", "SOURCE_CHANGED"}:
        reasons.append({"kind": "hard_boundary", "code": code})
    failures = progress.get("visual_failures") or {}
    if failures:
        reasons.append({"kind": "visual_failed", "pages": sorted(map(int, failures))})
    if missing:
        reasons.append({"kind": "missing_draft", "atom_keys": missing})
    if review.get("status") in {"failed", "prepared"}:
        reasons.append({"kind": "review_incomplete", "code": review.get("error_code")})
    if repair.get("status") == "failed":
        reasons.append({"kind": "repair_failed", "code": repair.get("error_code")})
    for blocker in result.get("unresolved") or prep.get("blockers") or ():
        if blocker.get("reason") == "MISSING_DRAFT" and missing:
            continue
        reasons.append({"kind": "content_issue" if blocker.get("kind") == "text" else "figure_issue",
                        "code": blocker.get("reason"), "id": blocker.get("id")})
    if code == "FIGURE_REVIEW_REQUIRED" and prep and not progress.get("managed_review") \
            and not any(row["kind"] == "figure_issue" for row in reasons):
        reasons.append({"kind": "figure_review_pending"})
    if code and not reasons:
        reasons.append({"kind": "execution_stopped", "code": code})
    body = "partial" if missing and completed else "no_draft" if missing or failures and not completed \
        else "complete" if completed and completed == total else "not_confirmed"
    feedback = _reader_feedback(progress, prep, missing, review, repair, reasons, save, code)
    return {"body": body, "written": completed, "planned": total, "review": review.get("status", "not_confirmed"),
            "repair": repair.get("status", "not_confirmed"), "save": save, "reasons": reasons, "feedback": feedback}


def _reader_feedback(progress, prep, missing, review, repair, reasons, save, code):
    """Plain Chinese one-sentence items for issues that actually affect reading."""
    notes = []
    degraded = progress.get("visual_degraded") or {}
    for page in sorted(degraded, key=int):
        ids = "、".join(item["visual_id"] for item in degraded[page])
        notes.append(f"第 {page} 页的局部图像（{ids}）未能可靠读图，已保留同页正文和其余有效证据。")
    omitted = prep.get("omitted_figures") or []
    if omitted:
        pages = sorted({item["page"] for item in omitted if item.get("page") is not None})
        where = f"第 {'、'.join(map(str, pages))} 页" if pages else "部分"
        notes.append(f"{where}有 {len(omitted)} 处配图未能唯一确定归属位置，已省略并清理悬空指代。")
    for limit in prep.get("coverage_limits") or ():
        if limit.get("reason") == "PAPER_FIGURE_COVERAGE_UNVERIFIED":
            notes.append(f"论文检测到 {limit.get('detected_count', 0)} 个编号图表候选，本次已落位 {limit.get('placed_count', 0)} 项，其余覆盖情况待对照原件核对。")
    if missing:
        notes.append(f"有 {len(missing)} 个小节（{'、'.join(missing)}）未能由模型生成，已省略空节。")
    repaired = {(row["atom_key"], row["block_key"]) for row in (repair.get("ledger") or ())
                if row.get("status") == "adopted"}
    unresolved_review = [issue for issue in ((review.get("report") or {}).get("issues") or ())
                         if issue.get("rule_id") not in {"style", "auxiliary_citation"}
                         and (issue.get("atom_key"), issue.get("location")) not in repaired]
    if unresolved_review:
        secs = "、".join(dict.fromkeys(issue.get("atom_key", "") for issue in unresolved_review if issue.get("atom_key")))
        notes.append(f"首审在 {secs} 留有 {len(unresolved_review)} 处未完全消除的审阅意见，请结合原件核对。")
    repaired_atoms = {atom_key for atom_key, _ in repaired}
    for item in progress.get("reported_gaps") or ():
        title = item.get("section_title") or item.get("atom_key") or "部分小节"
        text = (item.get("text") or "").strip()
        if text:
            if item.get("atom_key") in repaired_atoms:
                notes.append(f"「{title}」初稿阶段写手曾自报证据缺口（该节后续已局部返修，以成稿正文为准）：{text[:160]}")
            else:
                notes.append(f"「{title}」写作阶段写手自报材料缺口（请结合原件核对）：{text[:160]}")
    if save == "blocked" and any(r["kind"] == "hard_boundary" for r in reasons):
        notes.append(f"因权限、版本或硬校验限制（{code}），本次未保存笔记。")
    elif save == "failed":
        notes.append("正文已生成但保存失败，可直接重试保存同一候选。")
    return notes
