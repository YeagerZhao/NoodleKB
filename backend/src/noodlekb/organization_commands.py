"""File organization commands. Only an unambiguous imperative may trigger a move."""
import re
from pathlib import PurePosixPath

from .errors import KnowledgeError

# Explicit commands only. A question, negation, or arbitrary document text
# must not authorize a move, an external call, or a sharing decision.
_LOCATIONS = r"(?:收件箱(?:里|中|里的|中的)?|待整理区|00_inbox|当前目录|这个目录|当前文件夹|这个文件夹|sources)"
_VERBS = r"(?:整理|归档|归位|分类|归类|分拣)"
_ACTION = re.compile(
    rf"(?:按规则|按照规则|自动|直接|自主|智能|按主题|按内容|按学科|按类型|按领域)?(?:把|将)?(?:{_VERBS}(?:一下)?{_LOCATIONS}(?:的)?(?:文件|资料|原件)?|"
    rf"{_LOCATIONS}(?:的)?(?:文件|资料|原件)?(?:按规则|自动|自主|按主题|按内容|按类型)?{_VERBS})(?:吧)?(?:[，,]按(?:主题|学科|类型|内容|领域)分类)?", re.I)
_EXECUTE = re.compile(
    r"(?:确认|直接)?(?:执行|应用|运行|移动|归档|归位)(?:刚才的?|上次的?|这个|当前|本次)?"
    r"(?:可直接归位的?|可归位的?|可执行的?|安全的?)?(?:整理)?(?:计划|文件|资料|原件|项目|项|目标|操作)?")
_TARGETS = {"课程": "courses", "课件": "courses", "论文": "papers", "书籍": "books",
            "图书": "books", "项目": "projects"}
_ASSIGN = re.compile(
    r"(?:把|将)?(?:第(?P<number>\d+)(?:项|份|个)|(?P<name>[^/\\]{1,65}\.(?:md|pdf))|这份|这个)?"
    r"(?:放入|归到|移至|放到|移到|分到|指定为)(?P<folder>课程|课件|论文|书籍|图书|项目)(?:目录|文件夹|下面)?", re.I)


def intent(text, *, has_plan):
    if len(text) > 96 or re.search(r'[\r\n“”"「」]|笔记|小节|摘要|引用|问答|举例|怎么|如何|为什么|什么意思', text):
        return "unhandled"
    command = re.sub(r"\s+", "", text.strip()).rstrip("。！!")
    command = re.sub(r"^(?:请)?(?:帮我|给我)?", "", command)
    if re.fullmatch(r"继续整理(?:剩余(?:资料|文件|原件))?", command):
        return "continue" if has_plan else "clarify"
    if has_plan and re.fullmatch(r"(?:取消|拒绝|放弃)(?:本次|这次|这个|刚才的?)?(?:整理|归档|共享|计划)(?:计划|操作)?", command):
        return "reject"
    if has_plan and _ASSIGN.fullmatch(command):
        return "assign"
    if has_plan and _EXECUTE.fullmatch(command) and command not in ("归档", "移动", "运行"):
        return "execute"
    if _ACTION.fullmatch(command):
        if command.startswith(("智能分类", "智能归类")):
            return "intelligent"
        return "organize"
    if re.search("不许|不要|禁止|别动|不动|不执行|不移动|不整理|不上传|不外发|不调用|仅本地|离线|[?？]|吗|能否", command):
        return "preview"
    if has_plan and re.search("共享|执行|移动|归位|取消|拒绝|目标", command):
        if not re.search("预览|先看|只看|建议|别动|不动|不移动|不要|不执行", command):
            return "clarify"
    if not re.search(r"整理|归位|归档|分类|归类|移动|分拣|收纳|计划", command):
        return "unhandled"
    if not has_plan and not re.search(_LOCATIONS + r"|文件|资料|原件", command, re.I):
        return "unhandled"
    # Opt in to content analysis separately. Negative or uncertain expressions
    # always stay local; classification never executes model-chosen paths.
    if re.search("自主|智能|按内容|根据内容|分析内容|让模型", command) and not re.search("不|别|禁", command):
        return "intelligent"
    return "preview"


def classification_mode(text, action, cloud):
    """Separate permission to interpret content from permission to move files."""
    command = re.sub(r"\s+", "", text)
    if re.search("按(?:照)?规则|本地|本机|离线|不|别|禁|勿|无模型|无云|[?？]|吗|能否", command):
        return False
    if action == "intelligent":
        return True
    if action == "organize":
        return cloud or bool(re.search("自主|智能|按主题|按内容|按类型|按领域|按学科", command))
    return cloud and bool(re.search("先看|预览|看看|看一下|给.*建议|整理收件箱|整理当前文件夹|按.+(?:分类|归类)", command))


def assignment(text, items):
    command = re.sub(r"^(?:请)?(?:帮我|给我)?", "", re.sub(r"\s+", "", text.strip()).rstrip("。！!"))
    match = _ASSIGN.fullmatch(command)
    if not match:
        raise KnowledgeError("ORGANIZATION_ASSIGN", "请指明要归类的原件。", 422)
    if match["number"]:
        index = int(match["number"]) - 1
        choices = [items[index]] if 0 <= index < len(items) else []
    elif match["name"]:
        choices = [i for i in items if PurePosixPath(i["from_path"]).name == match["name"]]
    else:
        choices = [i for i in items if i["status"] in ("clarify", "suggested")]
    if len(choices) != 1:
        return None
    return choices[0]["file_id"], "sources/" + _TARGETS[match["folder"]]
