"""Reader-facing diagnostics; never used to authorize or replay publication."""
from collections import Counter

from .answers import token_counts
from .provider_http import ProviderFailure
from .errors import KnowledgeError
from .generation_vision_client import VisionResponseError

RECOVERY_POLICY = "bounded-generation-recovery-v1"
CLOSEOUT_DELIVERY_POLICY = "graceful-closeout-v1"
_TRANSIENT = {"connection", "timeout", "rate_limited", "unavailable"}


def retryable(diagnostic, *, visual=False):
    if not diagnostic:
        return False
    category = diagnostic.get("classification")
    return category in _TRANSIENT or (visual and category == "invalid_response"
                                      and diagnostic.get("http_status") == 200
                                      and diagnostic.get("response_issue") in (None, "content_json", "length"))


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
    issue = getattr(error, "response_issue", None)
    return {
        "provider_id": failure.provider_id, "model": failure.model,
        "classification": failure.category,
        **({"response_issue": issue} if issue in ("content_json", "envelope", "length", "stop_reason",
                                                   "refusal", "tool_calls") else {}),
        "http_status": status if type(status) is int and 100 <= status <= 599 else None,
        "physical_sends": failure.attempts if type(failure.attempts) is int and failure.attempts >= 0 else None,
        "provider_request_id": getattr(failure, "request_id", None),
        **({"finish_reason": error.finish_reason, "usage": error.usage}
           if isinstance(error, VisionResponseError) else {"usage": token_counts(getattr(error, "usage", None))}),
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
    excerpted = {key for key, rows in progress.get("atomic_write_receipts", {}).items()
                 if any(row.get("fallback_block_keys") for row in rows)}
    missing = sorted(excerpted | {key for row in progress.get("section_failures", ()) for key in row["atom_keys"]})
    completed, total = dispatch.get("completed"), dispatch.get("total")
    # The scheduler checkpoints excerpt-backed atoms, but excludes failed ones.
    # Count only fully written atoms without mutating replay/checkpoint data.
    written = max(0, completed - len(excerpted)) if completed is not None else None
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
    failed_checks = [r for r in review.get("sections", ()) if r.get("error_code")]
    if review.get("status") in {"failed", "prepared"} or failed_checks:
        reasons.append({"kind": "review_incomplete", "code": review.get("error_code") or
                        (failed_checks[0]["error_code"] if failed_checks else None)})
    # A completed repair ledger can contain unsuccessful model calls.
    failed_group = next((g for g in repair.get("model_groups", ()) if g.get("state") == "failed"), {})
    if repair.get("status") == "failed" or failed_group:
        reasons.append({"kind": "repair_failed", "code": repair.get("error_code") or failed_group.get("code")})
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
    risks = (job.get("input") or {}).get("formula_risk_pages") or []
    if risks:
        pages = "、".join(map(str, risks[:8])) + (" 等" if len(risks) > 8 else "")
        feedback.insert(0, f"第 {pages} 页的解析分式疑有缺项，请对照原页核实公式、上下标和编号。")
    return {"body": body, "written": written, "planned": total, "review": review.get("status", "not_confirmed"),
            "repair": repair.get("status", "not_confirmed"), "save": save, "reasons": reasons, "feedback": feedback}


def _review_feedback(plan, review, decisions):
    """A patch receipt proves adoption, not that the original concern was resolved."""
    issues = [issue for issue in (review.get("report") or {}).get("issues") or ()
              if issue.get("severity") == "blocker" or issue.get("rule_id") not in {"style", "auxiliary_citation"}]
    if not issues:
        return None
    locations = dict.fromkeys((i.get("atom_key"), i.get("location")) for i in issues)
    counts = Counter()
    for key in locations:
        row = decisions.get(key, {})
        if row.get("status") != "adopted":
            label = {"no_change": "返修未产生改动", "missing": "未收到修订"}.get(row.get("reason"), "未修订")
            counts[label] += 1
        elif not row.get("original_sha256") or not row.get("result_sha256"):
            counts["已采纳但改动情况不明"] += 1
        elif row["original_sha256"] == row["result_sha256"]:
            counts["原样采纳"] += 1
        else:
            counts["已调整但未复核"] += 1

    # Use only plan titles and counts. Review locations, evidence and suggestions may contain source text.
    serious = [i for i in issues if i.get("severity") == "blocker" or i.get("rule_id") == "factual_error"]
    keys = {i.get("atom_key") for i in serious or issues}
    titles = [section.get("title") or f"第 {number} 节"
              for number, section in enumerate(plan.get("sections") or (), 1)
              if section.get("section_key") in keys or any(t.get("atom_key") in keys for t in section.get("tasks", ()))]
    where = "、".join(f"「{title[:40]}」" for title in titles[:2]) + ("等章节" if len(titles) > 2 else "")
    if serious:
        section = f"{where}的" if where else ""
        label = "重要意见（含事实疑点）" if any(i.get("rule_id") == "factual_error" for i in serious) else "严重意见"
        focus = f"请优先核查{section} {len(serious)} 条{label}。"
    else:
        focus = f"请查看{where}。" if where else ""
    summary = "，".join(f"{count} 处{status}" for status, count in counts.items())
    return f"首审标出 {len(locations)} 处需对照原文核查。{summary}。{focus}"


def _reader_feedback(progress, prep, missing, review, repair, reasons, save, code):
    """Plain Chinese one-sentence items for issues that actually affect reading."""
    notes = []
    degraded = progress.get("visual_degraded") or {}
    for page in sorted(degraded, key=int):
        ids = "、".join(item["visual_id"] for item in degraded[page])
        notes.append(f"第 {page} 页的局部图像（{ids}）未能可靠读图，请以原图为准。")
    omitted = prep.get("omitted_figures") or []
    if omitted:
        pages = sorted({item["page"] for item in omitted if item.get("page") is not None})
        where = f"第 {'、'.join(map(str, pages))} 页" if pages else "部分"
        notes.append(f"{where}有 {len(omitted)} 处配图未能唯一确定归属位置，已省略并清理悬空指代。")
    for limit in prep.get("coverage_limits") or ():
        if limit.get("reason") == "PAPER_FIGURE_COVERAGE_UNVERIFIED":
            notes.append(f"论文检测到 {limit.get('detected_count', 0)} 个编号图表候选，"
                         f"笔记安排了 {limit.get('placed_count', 0)} 份配图。两者可能不一一对应，请对照原文核查。")
    if missing:
        titles = {a["atomic_key"]: a["title"] for a in (progress.get("atomic_outline") or {}).get("atomics", ())}
        where = "、".join(titles.get(key, key) for key in missing)
        notes.insert(0, f"「{where}」正文未完整生成，请对照原文阅读。")
    if review.get("status") == "failed":
        notes.append("未取得有效的正文审核结果，请对照原文核查关键结论。")
    elif any(r["kind"] == "review_incomplete" for r in reasons):
        count = sum(bool(r.get("error_code")) for r in review.get("sections", ()))
        if count:
            notes.append(f"{count} 个章节未取得有效审核结果，已保留正文，请核查其关键结论。")
    if any(r["kind"] == "repair_failed" for r in reasons):
        notes.append("返修未全部完成，受影响的段落保留了原稿。")
    decisions = {(row.get("atom_key"), row.get("block_key")): row for row in (repair.get("ledger") or ())}
    if not decisions and repair.get("status") == "adopted":
        # Older task-level receipts identify the selected blocks, not their individual hashes.
        decisions = {(repair["atom_key"], block): repair for block in repair.get("block_keys", ())}
    review_note = _review_feedback(progress.get("plan") or {}, review, decisions)
    if review_note:
        notes.append(review_note)
    if review.get("unlocated_issues"):
        notes.append(f"首审有 {len(review['unlocated_issues'])} 条意见无法定位到已有正文，未据此返修。")
    repaired_atoms = {atom for (atom, _), row in decisions.items() if row.get("status") == "adopted"
                      and (not row.get("original_sha256") or row["original_sha256"] != row.get("result_sha256"))}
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
