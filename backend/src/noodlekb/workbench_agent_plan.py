"""Translate the user's own words into bounded actions. No document or model can request a move."""
from dataclasses import dataclass
import re
from typing import Literal

from pydantic import Field

from .organization_commands import intent
from .workbench_chat_followup import _number
from .workbench_chat_graph import Contract, GENERATE_NOTE, PAGE_REQUEST

# Only split at a supported read-only continuation. Never strip a restriction
# such as “先整理收件箱，但不要移动” before evaluating the command.
_NEXT = re.compile(r"(?:[，,。；;]\s*(?:然后|接着|并且|并|再)?|然后|接着|并且|再|并)\s*(?=(?:帮我|给我|为|给|把|用|打开|查看|读|总结|概括|介绍|分别|找|搜|查找|列出|生成))")
_PLACE = re.compile(r"收件箱|待整理区|00_inbox|sources|(?:当前|这个)(?:目录|文件夹)", re.I)
_SELECTED = re.compile(r"所选|选中|选择的|勾选")
_ORG = re.compile(r"整理|分类|归类|归位|归档|分拣|收纳|移动")
_REF = re.compile(r"刚才|刚刚|上一批|上次|这批|那批|刚(?:整理|归档|移动)|已(?:整理|归档|归位|移动)|这[些几两]|它们|其中|剩下|剩余|第[一二三四五六七八九十\d]+[项份篇个]")
_STATUS = re.compile(r"没(?:有)?(?:被)?(?:移动|归档|整理|归位|分类)|未(?:移动|归档|整理|归位|分类)|失败|原因|进度|结果|状态|去哪|放[在到哪]|移到|待定|待确认|剩下|还剩|为什么|为何|多少份")
_MOVE_STATUS = re.compile(r"(?:没(?:有)?|未)动(?:了|过)?[？?]?$|(?:是否|有没有).{0,10}(?:移动|归档|归位)")
_NUMBER = r"[\d一二三四五六七八九十两]+"
_POSITION = re.compile(rf"第({_NUMBER})[项份篇个]")
_EXECUTE = re.compile(rf"(?:请)?(?:帮我)?(?:只|仅)?(?:执行|归位|移动)(?:刚才的?|计划中的?)?(第{_NUMBER}(?:[、,，和及]第?{_NUMBER})*)[项份个](?:符合条件的项目|可归位的文件)?")
_SUMMARY = re.compile(r"总结|概括|介绍|归纳|概述|讲了什么|主要内容|摘要")
_FIND = re.compile(r"找出|查找|搜索|列出|筛选|找一下|有哪些|看看")
_GENERATE = re.compile(r"(?:生成|写|制作|整理成).{0,8}笔记")
_NEGATIVE = re.compile(r"不|无需|(?<!分)别|禁止|勿|仅本地|离线|能否|是否|吗|[?？]|建议|只看|预览|模拟|假设")
_PLAN_ONLY = {"assign", "reject", "execute", "continue"}


@dataclass(frozen=True)
class RequestPlan:
    action: str
    command: str = ""
    after: str = ""
    position: int | None = None
    positions: tuple[int, ...] = ()
    selected: bool = False
    count: int | None = None


class ReadChoice(Contract):
    action: Literal["status", "summarize", "search", "clarify"]
    position: int | None = Field(default=None, ge=1, le=200)


READ_PROMPT = (
    "根据用户这句话为已存在的整理计划选择一个只读工具，只输出 JSON。"
    "查询归位、冲突、数量、原因用 status，介绍内容用 summarize，按原文提问用 search，"
    "要求改变文件、需要猜测或指代不明用 clarify。position 只可填写用户明确指出的第几项，"
    '不明确时为 null。格式 {"action":"status","position":null}。'
)


def read_action(text):
    if _GENERATE.search(text) and not _NEGATIVE.search(text):
        return "generate"
    if _SUMMARY.search(text):
        return "summarize"
    if _FIND.search(text) and not re.search("为什么|如何|怎么", text):
        return "find"
    if re.search(r"(?:打开|查看|回读|读).*第?\d+页", text):
        return "read"
    return "search"


def parse_request(question):
    """Fast path for explicit actions; ambiguous receipt questions go to the read-only selector."""
    text = re.sub(r"\s+", "", question).rstrip("！!。")
    if GENERATE_NOTE.fullmatch(text) or PAGE_REQUEST.fullmatch(text):
        return RequestPlan("chat")
    if match := _EXECUTE.fullmatch(text):
        indexes = tuple(_number(x) for x in re.findall(_NUMBER, match[1]))
        return RequestPlan("execute", "执行刚才的计划", positions=indexes)
    index = _POSITION.search(text)
    position = _number(index[1]) if index else None
    directive = intent(text, has_plan=True)
    if directive in _PLAN_ONLY:
        return RequestPlan(directive, text)
    if re.fullmatch(r"(?:先)?(?:请)?(?:帮我)?(?:看看|查看|列出|预览)(?:一下)?(?:收件箱|待整理区|00_inbox)(?:里|中)?(?:的)?(?:文件|资料|原件)?", text):
        return RequestPlan("preview", "预览整理收件箱")
    if re.fullmatch(r"(?:查看|查询|显示)?(?:上次|刚才的?)?整理(?:计划|进度|状态|结果)", text):
        return RequestPlan("status")
    if _REF.search(text) and (
        (position and _MOVE_STATUS.search(text))
        or (_STATUS.search(text) and (_ORG.search(text) or re.search("第.+项|计划|上次|这批|剩下|还剩", text)))
    ) and not _SUMMARY.search(text) and not re.search("原文|文中|论文|课件|内容", text):
        return RequestPlan("status", position=position)
    if (_ORG.search(text) or "计划" in text) and (_PLACE.search(text) or _SELECTED.search(text)):
        if re.search("整理成|整理为|整理.*笔记", text) and not _NEXT.search(text):
            return RequestPlan("chat")
        head, *tail = _NEXT.split(text, maxsplit=1)
        if tail:
            head = re.sub(r"^(请)?先", "", head)
            # Never promote the first half of an advisory or unknown sentence into a move.
            if (_NEGATIVE.search(text) or read_action(tail[0]) == "search"
                    or re.search(r"删除|移动|共享|改名|覆盖|执行|取消|授权|重命名|会怎样|会有|如果|之前", tail[0])):
                return RequestPlan("uncertain")
        selected = bool(_SELECTED.search(head))
        count = None
        if selected:
            # No model-inferred selection. The actual IDs come from the submitted fixed scope.
            match = re.search(rf"(?:我)?(?:刚才)?(?:选中|选择的|勾选|所选)(?:的)?(?:这)?(?:({_NUMBER})[份篇个])?(?:文件|资料|原件|文档)?", head)
            if not match or _PLACE.search(head):
                return RequestPlan("clarify")
            count = _number(match[1]) if match[1] else None
            head = head[:match.start()] + "当前目录" + head[match.end():]
        action = intent(head, has_plan=False)
        if action in ("organize", "intelligent", "preview"):
            return RequestPlan(action, head, tail[0] if tail else "", selected=selected, count=count)
        return RequestPlan("clarify")
    if (_REF.search(text) or "整理计划" in text) and (
        _ORG.search(text) or _SUMMARY.search(text) or _FIND.search(text)
        or _GENERATE.search(text) or "第" in text or "计划" in text or "这批" in text
    ):
        action = read_action(text)
        return RequestPlan("refer" if action != "search" or position else "choose", after=text, position=position)
    if _ORG.search(text) and re.search(r"文件|资料|原件|目录", text) and "笔记" not in text:
        return RequestPlan("clarify")
    return RequestPlan("chat")
