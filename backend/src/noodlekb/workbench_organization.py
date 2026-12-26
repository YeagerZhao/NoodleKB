"""Owner-only organization. Preview freezes a candidate, execution trusts only its stored copy."""
import re
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from . import organization_operations as moves
from .access import OWNER
from .errors import KnowledgeError
from .organization_commands import assignment, classification_mode, intent
from .organization_plan import build_plan, check_destination, current_rule_digest, require_organizer
from .organization_store import read_plan, reject_plan, reserve_plan
from .workbench_session import require_model_permission


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Preview(Body):
    request_id: UUID
    prefix: str = Field(default="00_inbox", min_length=1, max_length=4096)
    file_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=200)
    intelligent: bool = Field(default=False, strict=True)
    share_client_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class Assign(Body):
    request_id: UUID
    file_id: UUID
    destination: str = Field(max_length=4096)
    filename: str | None = Field(default=None, min_length=1, max_length=255)


class Execute(Body):
    file_ids: list[UUID] = Field(min_length=1)
    confirm_share: bool = Field(default=False, strict=True)


class Command(Body):
    request_id: UUID
    text: str = Field(min_length=1, max_length=512)
    prefix: str | None = Field(default=None, min_length=1, max_length=4096)
    plan_id: UUID | None = None


def _fail(code, message):
    raise KnowledgeError("ORGANIZATION_" + code, message, 409)


def _key(plan, item):
    return f"{plan['plan_id']}:{item['file_id']}"


def _interrupted(plan):
    # Older stored plans could still contain ready items after an interrupted model run.
    return plan.get("autonomous") and plan.get("trace", {}).get("stop")


def _public(service, plan):
    keys = [f"{i.get('child_plan_id', plan['plan_id'])}:{i['file_id']}" for i in plan["items"]]
    receipts = moves.get_operations(service, OWNER, keys)
    items = []
    for item, key in zip(plan["items"], keys):
        private = {"fs_identity", "target_identity", "impact_digest", "observation_error"}
        data = {k: v for k, v in item.items() if k not in private}
        if receipt := receipts.get(key):
            data["operation"] = receipt
        elif _interrupted(plan) and data["status"] == "ready":
            data.update(status="suggested", code="review_pending", reason="原批次中断，请核对归属。")
        items.append(data)
    remaining = sum(i["code"] == "pending_classification" for i in items)
    return {**plan, "items": items, "remaining_count": remaining}


def get_plan(service, actor, plan_id):
    """Read an existing plan plus the latest per-file receipts, never re-plan."""
    require_organizer(actor)
    return _public(service, read_plan(service, str(plan_id)))


def needs_classification(plan):
    """Only human decisions about destination, not files awaiting parsing or a model retry."""
    return not plan["rejected"] and any(
        not item.get("operation") and (
            item["status"] == "suggested"
            or item["status"] == "clarify" and item["code"] in {"no_rule", "rule_conflict", "model_clarify"}
        ) for item in plan["items"]
    )


def _classification_receipt(service, plan):
    from .workbench_agent_execution import complete_pending

    if not needs_classification(plan):
        # A chat plan uses its creating turn's ID. Assignment resolves the destination only.
        plan_id = plan["plan_id"]
        complete_pending(service.engine, plan_id, "classification", plan_id,
                         status="rejected" if plan["rejected"] else "assigned")


def _check_plan(service, plan, *, project_id=None):
    if plan.get("project_approval") != project_id:
        _fail("SCOPE", "请从原对话核对项目整理方案，不能单独更改或执行。")
    if plan["rejected"]:
        _fail("REJECTED", "该计划已取消，请重新预览。")
    if plan["rule_digest"] != current_rule_digest(service):
        _fail("RULE_CHANGED", "整理规则已变化，请重新预览。")


def _impact(service, item, client_id):
    item["share_client_id"] = client_id
    if item["status"] == "keep":
        return
    if client_id and not item["view_id"]:
        item.update(status="keep", reason="尚无可授权的解析版本，本次不移动或共享。", code="view_required")
        return
    snapshot = moves.share_impact(service, item["file_id"], item["revision_id"], item["view_id"], client_id)
    item["impact_digest"] = snapshot["impact_digest"]
    if client_id:
        item["sharing_changed"] = snapshot["sharing_changed"]
        item["affected_notes"] = snapshot["affected_notes"]
        if item["status"] == "ready":
            item["reason"] = "仅在确认后移动并向指定客户端授权此修订及关联笔记。"


def adopt_project_suggestion(service, project, turn_id, origin, suggestion):
    """Freeze checked destinations from the prior owner's turn, without another classification."""
    from .organization_graph import _source
    from .project_scope import within

    prefix = project["prefix"]
    if suggestion.get("project_prefix") != prefix or suggestion["prefix"] != prefix:
        _fail("SCOPE", "整理建议不属于当前项目，请重新查看建议。")

    def build():
        _check_plan(service, dict(suggestion, rejected=False))
        items = []
        for item in suggestion["items"]:
            if not within(item["from_path"], prefix) or item.get("share_client_id"):
                _fail("SCOPE", "原件范围或共享状态已变化，请重新查看建议。")
            _source(service, item)
            if item["status"] == "suggested" and item["code"] == "agent_classified":
                folder = item["to_path"].rsplit("/", 1)[0]
                if not within(folder, prefix):
                    _fail("SCOPE", "分类目标超出当前项目，请重新查看建议。")
                checked = check_destination(service, item, folder, dynamic=True,
                                            create_folder=item["create_folder"])
                if checked["status"] == "ready":
                    checked["code"] = item["code"]
                    _impact(service, checked, None)
                item = checked
            items.append(item)
        return dict(suggestion, items=items, project_approval=project["id"], suggestion_turn_id=origin)

    return reserve_plan(service, turn_id, ["adopt_project", project["id"], origin], build)


def _owner_access(request):
    if "authorization" not in request.headers:
        actor = request.app.state.browser_sessions.authenticate(request, request.app.state.access)
        if not actor.is_owner:
            _fail("OWNER_REQUIRED", "需要本人登录。")


def _model_access(request):
    _owner_access(request)
    require_model_permission(request)


def _preview(service, body, check_cloud, *, action="preview", model=None, goal="", previous_id=None, selected=None):
    if body.intelligent:
        check_cloud()
        if not service.allow_generation_cloud:
            raise KnowledgeError("ORGANIZATION_CLOUD_DISABLED", "服务未允许使用模型分类。", 403)

    def build():
        ids = None if body.file_ids is None else [str(i) for i in body.file_ids]
        if selected is not None:
            ids = [ref[0] for ref in selected]
        if previous_id:
            previous = read_plan(service, previous_id)
            _check_plan(service, previous)
            if (not previous.get("autonomous") or body.prefix != previous["prefix"]
                    or any(i.get("share_client_id") for i in previous["items"])):
                _fail("SCOPE", "只能继续同一目录的自主整理计划，不能接续共享。")
            pending = {i["file_id"]: i for i in previous["items"] if i["code"] == "pending_classification"}
            if not pending:
                _fail("BATCH_CHANGED", "原计划已无待继续的资料，请查阅原计划。")
            ids = list(pending)
        plan = build_plan(service, OWNER, prefix=body.prefix, file_ids=ids, autonomous=body.intelligent)
        if selected is not None:
            current = {(i["file_id"], i["revision_id"], i["view_id"]) for i in plan["items"]}
            if current != set(selected):
                _fail("SOURCE_CHANGED", "所选资料的修订或解析视图已变化，请重新选择。")
        if previous_id:
            for item in plan["items"]:
                old = pending[item["file_id"]]
                if any(item[k] != old[k] for k in ("from_path", "fs_identity", "revision_id", "view_id")):
                    _fail("SOURCE_CHANGED", "剩余资料的路径或版本已变化，请重新预览。")
            plan["previous_plan_id"] = previous_id
        if body.intelligent:
            from .organization_graph import enrich_plan

            preference = re.search("按(?:主题|学科|领域|类型|内容)", goal)
            plan["preference"] = previous.get("preference", "") if previous_id else (preference[0] if preference else "")
            plan = enrich_plan(service, OWNER, plan, allow_cloud=True, model=model,
                               goal=plan["preference"] if previous_id else goal,
                               max_calls=24, timeout_seconds=120, check_permission=check_cloud)
        for item in plan["items"]:
            _impact(service, item, body.share_client_id)
        return plan

    identity = [action, body.model_dump(mode="json")]
    if previous_id or goal:
        identity.append(previous_id or goal)
    if selected is not None:
        identity.append(selected)
    return reserve_plan(service, str(body.request_id), identity, build)


def _assigned(service, plan_id, body):
    def build():
        plan = read_plan(service, plan_id)
        _check_plan(service, plan)
        if plan.get("manual"):
            _fail("ASSIGN", "这份单项计划已有指定目标。如要更改，请先取消再重新预览。")
        receipts = moves.get_operations(service, OWNER, (_key(plan, i) for i in plan["items"]))
        if any(receipt["state"] == "PREPARED" for receipt in receipts.values()):
            _fail("PENDING", "请先从原计划恢复已经受理的操作。")
        item = next((x for x in plan["items"] if x["file_id"] == str(body.file_id)), None)
        if not item or item["status"] == "keep" or _key(plan, item) in receipts:
            _fail("ASSIGN", "请重新预览可归位的原件。")
        dynamic = bool(plan.get("autonomous") or plan.get("project_prefix"))
        proposed = item.get("to_path") == body.destination + "/" + item["from_path"].split("/")[-1]
        if dynamic and not proposed and body.destination not in plan.get("destinations", []):
            _fail("ASSIGN", "请从本次目录清单或该项建议中选择。")
        candidate = check_destination(service, item, body.destination, dynamic=dynamic, filename=body.filename,
                                      create_folder=bool(proposed and item.get("create_folder")))
        if candidate["status"] != "ready":
            _fail("ASSIGN", candidate["reason"])
        reason = "本人指定新文件名，请核对原名和目标路径后执行。" if candidate.get("requested_name") else "本人指定目标，核对后可执行。"
        candidate.update(rule_id=None, reason=reason, code="assigned")
        _impact(service, candidate, item.get("share_client_id"))
        child = dict(items=[candidate], manual=True, prefix=plan["prefix"], rule_digest=plan["rule_digest"])
        if plan.get("project_prefix"):
            child["project_prefix"] = plan["project_prefix"]
        if plan.get("skill_version"):
            child["skill_version"] = plan["skill_version"]
        if not item.get("share_client_id"):
            child["parent_plan_id"] = plan_id
        return child

    result = reserve_plan(service, str(body.request_id), ["assign", plan_id, body.model_dump(mode="json", exclude_none=True)], build)
    # A manual destination is a new single-file proposal. An older sharing
    # confirmation must not remain usable in another tab.
    if result["items"][0].get("share_client_id"):
        reject_plan(service, plan_id)
    _classification_receipt(service, get_plan(service, OWNER, plan_id))
    return result


def _execute(service, plan, file_ids, confirm_share=False, *, guard=None, project_id=None):
    if plan.get("project_approval") != project_id:
        _fail("SCOPE", "请从原对话确认项目整理方案，不能单独执行。")
    selected = set(file_ids)
    items = [i for i in plan["items"] if i["file_id"] in selected]
    if len(items) != len(selected) or any(i["status"] != "ready" for i in items):
        _fail("NOT_READY", "只能执行计划内已核对的可归位项。")
    if any(i.get("share_client_id") for i in items) and not confirm_share:
        _fail("SHARE_REQUIRED", "请先确认共享对象、目标和受影响的来源笔记。")
    if plan["rejected"]:
        _fail("REJECTED", "该计划已取消，请重新预览。")
    if _interrupted(plan):
        receipts = moves.get_operations(service, OWNER, (_key(plan, i) for i in items))
        if any(_key(plan, i) not in receipts for i in items):
            _fail("NOT_READY", "原批次未完成复核，请确认归属后再执行。")
    try:
        current = current_rule_digest(service)
    except KnowledgeError as exc:
        if exc.code != "ORGANIZATION_RULE_INVALID":
            raise
        receipts = moves.get_operations(service, OWNER, (_key(plan, i) for i in items))
        if not receipts:
            raise
        # Return accepted receipts unchanged. A damaged configuration must
        # neither start a new write nor burn a PREPARED operation on retry.
        return _public(service, plan)
    if plan["rule_digest"] != current:
        # Already accepted intents must still reach recovery. No fresh moves
        # may start with stale rules, even in a partially accepted batch.
        receipts = moves.get_operations(service, OWNER, (_key(plan, i) for i in items))
        items = [i for i in items if _key(plan, i) in receipts]
        if not items:
            _fail("RULE_CHANGED", "整理规则已变化，请重新预览。")
    for item in items:
        if guard:
            guard()
        from .project_scope import project_for_prefix
        if (project_for_prefix(service, item["from_path"]) != plan.get("project_prefix")
                or project_for_prefix(service, item["to_path"]) != plan.get("project_prefix")):
            _fail("SCOPE", "来源或目标的项目范围已变，请在项目内重新预览。")
        if project_id and not moves.get_operation(service, OWNER, _key(plan, item)):
            # A prior move may have reached disk already. Only check the old
            # location on fresh writes; accepted moves reconcile their receipt.
            from .organization_graph import _source
            _source(service, item)
        moves.execute_move(service, OWNER, {**item, "rule_digest": plan["rule_digest"]},
                           idempotency_key=_key(plan, item), confirm_share=confirm_share)
    return _public(service, plan)


def _reject(service, plan_id):
    plan = _public(service, read_plan(service, plan_id))
    if any(i.get("operation", {}).get("state") in ("PREPARED", "NEEDS_REVIEW") for i in plan["items"]):
        _fail("PENDING", "有操作已受理，需先核对原操作结果。")
    reject_plan(service, plan_id)
    plan["rejected"] = True
    _classification_receipt(service, plan)
    return plan


def _answer(action, message, plan=None):
    return dict(action=action, message=message, plan=plan)


def run_command(service, actor, body: Command, *, allow_cloud: bool, guard, model=None,
                selected=None, positions=None, implicit_cloud=True, expected_count=None, resolved_action=None):
    """Run an owner command from chat or the dedicated endpoint, using the same plan and locks."""
    require_organizer(actor)
    guard()

    def check_cloud():
        if allow_cloud is not True:
            raise KnowledgeError("WEB_CLOUD_DISABLED", "本次未授权模型服务。", 403)
        guard()

    decisions = service._organization_decisions
    continuing = service._organization_continuing
    text = body.text.strip()
    inbox = re.search("收件箱|待整理区|00_inbox", text, re.I)
    sources = "sources" in text.lower()
    current_folder = re.search("当前目录|这个目录|当前文件夹|这个文件夹", text)
    if (re.search(r"[/\\]|[a-z]:|\wsources|sources\w|00_inbox[-_\w]", text, re.I | re.ASCII)
            or sum(map(bool, (inbox, sources, current_folder))) > 1):
        return _answer("clarify", "请在文件树中打开一个目标文件夹，再说“预览整理当前目录”。")
    # Only the server-side chat parser can pass this keyword. HTTP Command forbids extra fields.
    action = resolved_action if resolved_action is not None else intent(text, has_plan=bool(body.plan_id))
    if action not in {"organize", "preview", "intelligent", "assign", "execute", "continue",
                      "reject", "clarify", "unhandled"}:
        _fail("SCOPE", "无法确认本次整理操作。")
    plan_id = str(body.plan_id)
    if selected is not None:
        if action not in ("preview", "intelligent", "organize") or not 1 <= len(selected) <= 200:
            _fail("SCOPE", "请选择本次要整理的原件，不可替换原计划范围。")
        if ((inbox and body.prefix and body.prefix != "00_inbox")
                or (sources and body.prefix and body.prefix != "sources")):
            _fail("SCOPE", "所选资料目录与整理指令不一致，请核对。")
        if len({ref[0] for ref in selected}) != len(selected):
            _fail("SCOPE", "请只选择每份原件的一个版本。")
    if positions is not None and (not positions or action != "execute" or not body.plan_id):
        _fail("SCOPE", "请指定原计划中需要执行的项目。")
    if action == "unhandled":
        return _answer(action, "")
    if action == "continue":
        previous = read_plan(service, plan_id)
        _check_plan(service, previous)
        if body.prefix and body.prefix != previous["prefix"]:
            _fail("SCOPE", "只能继续原来的整理目录。")
        if any(i.get("operation", {}).get("state") in ("PREPARED", "NEEDS_REVIEW")
               for i in _public(service, previous)["items"]):
            _fail("PENDING", "请先核对已受理的操作。")
        with decisions:
            if plan_id in continuing:
                _fail("BATCH_BUSY", "正在处理剩余资料，请稍后查看原计划。")
            continuing.add(plan_id)
        try:
            plan = _preview(service, Preview(request_id=body.request_id, prefix=previous["prefix"], intelligent=True),
                            check_cloud, action=action, model=model, previous_id=plan_id)
        finally:
            with decisions:
                continuing.remove(plan_id)
        return _answer("preview", "已预览上一批剩余资料，未自动移动。", _public(service, plan))
    if action == "clarify":
        return _answer(action, "请在计划中核对具体目标。共享需要单独确认，尚未执行。")
    if action in ("preview", "intelligent", "organize") and "共享" in text:
        return _answer("clarify", "请先预览目录，再在“其他预览选项”指定共享客户端并核对影响。")
    if action == "organize" and body.plan_id:
        previous = _public(service, read_plan(service, plan_id))
        if not previous["rejected"] and any(
            i.get("share_client_id") and not i.get("operation") for i in previous["items"]
        ):
            return _answer("clarify", "请先核对共享范围并确认或拒绝。", previous)
    if action in ("execute", "assign", "reject"):
        with decisions:
            guard()
            if action == "reject":
                return _answer("reject", "已取消未执行的计划项，已完成的操作保持不变。", _reject(service, plan_id))
            plan = read_plan(service, plan_id)
            if action == "assign":
                choice = assignment(text, plan["items"])
                if not choice:
                    return _answer("clarify", "请指定一份原件，例如“第2项放到课程”。")
                new = _assigned(service, plan_id, Assign(request_id=body.request_id, file_id=choice[0],
                                                         destination=choice[1]))
                return _answer("assign", "已更新该项的目标，请核对后执行。", _public(service, new))
            if any(i.get("share_client_id") for i in plan["items"]):
                return _answer("clarify", "请在计划中明确确认共享范围。", _public(service, plan))
    else:
        if current_folder and not body.prefix:
            return _answer("clarify", "请先在资料库选择收件箱或原件目录。")
        prefix = body.prefix or "00_inbox"
        if inbox:
            if body.prefix and body.prefix.startswith("sources/"):
                from .project_scope import project_for_prefix
                if project_for_prefix(service, body.prefix):
                    return _answer("clarify", "当前已限定项目，不能改用全库收件箱。")
            prefix = "00_inbox"
        elif sources:
            if prefix.startswith("sources/"):
                return _answer("clarify", "当前位于子目录，请明确选择整理当前目录还是整个 sources。")
            prefix = "sources"
        intelligent = classification_mode(text, action, allow_cloud and implicit_cloud)
        if action == "organize" and not intelligent and not re.search(r"按(?:照)?规则", text):
            return _answer("clarify", "自主整理需要本次登录授权模型。仅本地模式可先预览，或明确说“按规则整理收件箱”。")
        plan = _preview(service, Preview(request_id=body.request_id, prefix=prefix, intelligent=intelligent),
                        check_cloud, action=action, model=model, goal=text if intelligent else "", selected=selected)
        if action != "organize":
            return _answer("preview", "已生成整理建议，原件未移动。", _public(service, plan))
    with decisions:
        guard()
        # A previous identical request or another tab may have cancelled the plan.
        current = read_plan(service, plan["plan_id"])
        visible = _public(service, current) if _interrupted(current) else current
        # Ordinals refer to the immutable original order, never to a filtered list of ready items.
        items = visible["items"]
        if expected_count is not None and len(items) != expected_count:
            return _answer("preview", f"指令指定 {expected_count} 份，计划中实际有 {len(items)} 份，未移动。请核对范围。",
                           _public(service, current))
        if positions is not None:
            if (any(type(n) is not int or not 1 <= n <= len(items) for n in positions)
                    or len(set(positions)) != len(positions)):
                _fail("SCOPE", "请核对原计划中的项目编号。")
            items = [items[n - 1] for n in positions]
            if any(i["status"] != "ready" for i in items):
                _fail("NOT_READY", "请只选择计划中已核对的可归位项。")
        ready = [i["file_id"] for i in items if i["status"] == "ready"]
        if not ready:
            return _answer("preview", "没有可直接归位的原件，请检查计划或先同步目录。", _public(service, current))
        if current.get("autonomous") and action == "organize":
            check_cloud()
        result = _execute(service, current, ready, guard=guard)
        done = sum(i.get("operation", {}).get("state") == "COMPLETED" for i in result["items"])
        return _answer("execute", f"本计划已归位 {done} 份，另有 {len(result['items']) - done} 份未完成。", result)


def install_organization(app, require_owner, *, model=None):
    routes = APIRouter(prefix="/v1/workbench/organization", dependencies=[Depends(require_owner)])

    @routes.post("/preview")
    def preview(body: Preview, request: Request):
        service = app.state.service
        return _public(service, _preview(service, body, lambda: _model_access(request), model=model))

    @routes.get("/plans/{plan_id}")
    def read(plan_id: UUID):
        return get_plan(app.state.service, OWNER, plan_id)

    @routes.post("/plans/{plan_id}/assign")
    def assign(plan_id: UUID, body: Assign):
        service = app.state.service
        with service._organization_decisions:
            return _public(service, _assigned(service, str(plan_id), body))

    @routes.post("/plans/{plan_id}/execute")
    def execute(plan_id: UUID, body: Execute):
        service = app.state.service
        with service._organization_decisions:
            return _execute(service, read_plan(service, str(plan_id)),
                            [str(i) for i in body.file_ids], body.confirm_share)

    @routes.post("/plans/{plan_id}/reject")
    def reject(plan_id: UUID):
        with app.state.service._organization_decisions:
            return _reject(app.state.service, str(plan_id))

    @routes.post("/agent")
    def agent(body: Command, request: Request):
        # Bearer clients still need an explicit request for content classification.
        browser_cloud = getattr(request.state, "workbench_cloud", False) is True
        return run_command(app.state.service, OWNER, body, model=model, implicit_cloud=browser_cloud,
                           allow_cloud=browser_cloud or "authorization" in request.headers,
                           guard=lambda: _model_access(request) if browser_cloud else _owner_access(request))

    app.include_router(routes)
