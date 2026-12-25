"""Validate explicit file-move authority. Ordinary read and generation intents belong to the model."""
from dataclasses import dataclass
import re
from .organization_commands import intent
from .workbench_chat_followup import _number

# Only split at a supported read-only continuation. Never strip a restriction
# such as “先整理收件箱，但不要移动” before evaluating the command.
_SUMMARY_VERBS = r"总结|概括|介绍|归纳|概述"
_NEXT = re.compile(rf"(?:[，,。；;]\s*(?:然后|接着|并且|并|再)?|然后|接着|并且|再|并)\s*(?=(?:帮我|给我|为|给|把|用|打开|查看|读|{_SUMMARY_VERBS}|分别|逐一|找|搜|查找|列出|生成))")
_PLACE = re.compile(r"收件箱|待整理区|00_inbox|sources|(?:当前|这个)(?:目录|文件夹)", re.I)
_SELECTED = re.compile(r"所选|选中|选择的|勾选")
_ORG = re.compile(r"整理|分类|归类|归位|归档|分拣|收纳|移动")
_NUMBER = r"[\d一二三四五六七八九十两]+"
_POSITION = re.compile(rf"第({_NUMBER})[项份篇个]")
_EXECUTE = re.compile(rf"(?:请)?(?:帮我)?(?:只|仅)?(?:执行|归位|移动)(?:刚才的?|计划中的?)?(第{_NUMBER}(?:[、,，和及]第?{_NUMBER})*)[项份个](?:符合条件的项目|可归位的文件)?")
_NEGATIVE = re.compile(r"不|无需|(?<!分)别|禁止|勿|仅本地|离线|能否|是否|吗|[?？]|建议|只看|预览|模拟|假设")
_PLAN_ONLY = {"assign", "reject", "execute", "continue"}

# Whole-sentence local orders only. Both word orders must name the scope
# and the rule policy. A number describes the entire folder, never "first N".
_RULE = r"(?:就)?按(?:照)?(?:(?:已有|现有|原有|默认|当前)的?)?(?:整理)?规则(?:来)?"
_FOLDER = rf"(?:{_PLACE.pattern})(?:里|中|内)?的?(?:这批|所有|全部)?(?:这?{_NUMBER}[份个篇])?(?:文件|资料|原件|文档)?"
_VERB = r"(?:现在|马上|立即|直接)?(?:全部|都)?(?:整理|归位|归档|分类|分拣|搬到该去的地方)(?:一下|好)?"
_LOCAL_ORDER = re.compile(
    rf"(?:请)?(?:帮我)?(?:现在|马上|立即|直接)?(?:"
    rf"{_RULE}[，,]?(?:把|将)?{_FOLDER}{_VERB}"
    rf"|(?:把|将)?{_FOLDER}{_RULE}{_VERB}"
    rf"|{_RULE}{_VERB}{_FOLDER}"
    rf")(?:吧|就行)?(?:[，,](?:直接执行|不用再问我))?", re.I)

# A read-only follow-up on its own may be free-form. After a move imperative,
# consume the *entire* continuation before dispatch, so a condition or third
# step cannot disappear when the first command is sent to the file service.
_BATCH = r"(?:刚才|刚刚|本次)?(?:已?(?:归位|归档|整理)(?:好|成功)?的?)?"
_DOCUMENT = r"(?:资料|文件|文档|课件|讲义|论文|原件|PDF)"
_SOURCE = rf"{_BATCH}(?:第{_NUMBER}[项份篇个]|每[份篇]|这批|它们)?{_DOCUMENT}?"
# Limit free Chinese search terms to an explicit subject (e.g. 关于卷积的资料).
_TOPIC = r"(?:[a-z0-9][a-z0-9_+.-]{0,63}(?:相关)?的?|(?:有关|关于|包含|提到)[^\W的]{1,32}的)"
_CONFLICT = re.compile(r"删除|移动|共享|改名|覆盖|执行|取消|授权|重命名|会怎样|会有|如果|之前")
_CONTINUATION = re.compile(
    r"(?:帮我|给我)?(?:"
    rf"(?:分别|逐一)?(?:{_SUMMARY_VERBS})(?:一下)?{_SOURCE}(?:的?主要内容)?"
    rf"|(?:打开|查看|读){_SOURCE}的?(?:原文)?第?[0-9]{{1,7}}页"
    rf"|(?:给|为|把|用)?{_SOURCE}(?:生成|写|制作|整理成)(?:一份|一篇)?(?:学习|复习|课程)?笔记"
    rf"|(?:找出|查找|搜索|列出|筛选|找一下){_BATCH}{_TOPIC}?{_DOCUMENT}"
    r")", re.I)


def document_count(text):
    """Only enforce explicit counts of source documents. Concepts have no selection IDs."""
    match = re.search(rf"(?:这|所选|选中|勾选)(?:的)?({_NUMBER})[份篇个]{_DOCUMENT}", text, re.I)
    return _number(match[1]) if match else None


@dataclass(frozen=True)
class RequestPlan:
    action: str
    command: str = ""
    after: str = ""
    position: int | None = None
    positions: tuple[int, ...] = ()
    selected: bool = False
    count: int | None = None


def _folder_order(head, after=""):
    count = re.search(rf"({_NUMBER})[份个篇]", head)
    size = _number(count[1]) if count else None
    if size is not None and not 1 <= size <= 200:
        return RequestPlan("clarify")
    return RequestPlan("organize", "按规则整理" + _PLACE.search(head)[0], after, count=size)


# After a move instruction only accept a complete read-only suffix. A trailing
# restriction, second mutation or an unbound scope must never be discarded.
_FILTER_AND_CHECK = re.compile(
    rf"(?:找出|查找|搜索|筛选|列出)(?:其中|已归位的)?(?:包含|涉及|提到|关于|有关)?"
    rf"(?P<term>[\w+.-]{{1,64}}?)(?:相关)?的?{_DOCUMENT}[，,。；;]"
    r"(?:如果|若)?(?:还|尚)?(?:没有|无)(?:关联的?)?(?:正式)?笔记[，,]?(?:就|则)?(?:请)?"
    r"(?:准备)?(?:生成|制作|写)(?:一篇|一份|一个)?(?:学习)?(?:笔记)?", re.I)


def batch_condition(question):
    text = "".join(question.split()).rstrip("。！!")
    parts = _NEXT.split(text, maxsplit=1)
    if len(parts) != 2 or not (match := _FILTER_AND_CHECK.fullmatch(parts[1])):
        return None
    term = match["term"]
    if (_NEGATIVE.search(term) or _CONFLICT.search(term)
            or re.search(r"改名|修改|放弃|暂停|先问|等我|确认|跳过|仅限|只要|除了|排除|[别停勿]", term)):
        return None
    # Only an already supported, unconditional, whole-scope order grants movement.
    head = re.sub(r"^(请)?先", "", parts[0])
    if _LOCAL_ORDER.fullmatch(head):
        request = _folder_order(head, parts[1])
    elif intent(head, has_plan=False) == "organize" and _PLACE.search(head) and not _SELECTED.search(head):
        request = RequestPlan("organize", head, parts[1])
    else:
        return None
    return request, term


def parse_request(question):
    """Return a bounded organization command or no permission to move files."""
    text = re.sub(r"\s+", "", question).rstrip("！!。")
    if _LOCAL_ORDER.fullmatch(text):
        return _folder_order(text)
    if match := _EXECUTE.fullmatch(text):
        indexes = tuple(_number(x) for x in re.findall(_NUMBER, match[1]))
        return RequestPlan("execute", "执行刚才的计划", positions=indexes)
    index = _POSITION.search(text)
    position = _number(index[1]) if index else None
    directive = intent(text, has_plan=True)
    if directive in _PLAN_ONLY:
        return RequestPlan(directive, text)
    if (_ORG.search(text) or "计划" in text) and (_PLACE.search(text) or _SELECTED.search(text)):
        if re.search("整理成|整理为|整理.*笔记", text) and not _NEXT.search(text):
            return RequestPlan("chat")
        head, *tail = _NEXT.split(text, maxsplit=1)
        if tail:
            head = re.sub(r"^(请)?先", "", head)
            if (_NEGATIVE.search(text) or _CONFLICT.search(tail[0]) or _NEXT.search(tail[0])
                    or not _CONTINUATION.fullmatch(tail[0])):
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
        if tail and _LOCAL_ORDER.fullmatch(head) and not selected:
            return _folder_order(head, tail[0])
        action = intent(head, has_plan=False)
        if action in ("organize", "intelligent", "preview"):
            return RequestPlan(action, head, tail[0] if tail else "", selected=selected, count=count)
        return RequestPlan("clarify")
    return RequestPlan("chat", position=position)
