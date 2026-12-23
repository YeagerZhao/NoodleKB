"""Project local, read-only topic candidates from the current published note."""
import re
import unicodedata

from .generation_reading_export import FENCE
from .markdown import parse_markdown


# An alias nominates a subject. Distinct content cues must support the intended
# meaning in the same section, even when the alias occurs in the note title.
_TOPICS = (
    ("rag", "检索增强生成（RAG）",
     r"rag|检索增强(?:式)?生成|retrieval[ ‐‑–-]augmented generation",
     r"检索|召回|重排|知识库|向量库|上下文|证据|生成|retriev\w*|rerank\w*|context|generat\w*"),
    ("svm", "支持向量机（SVM）",
     r"svms?|支持向量机|support[ -]vector machines?",
     r"超平面|分隔面|间隔|分类|支持向量|核函数|核技巧|松弛变量|对偶|hyperplanes?|margins?|classif\w*|kernel|support vectors?"),
    ("cnn", "卷积神经网络（CNN）",
     r"cnns?|卷积神经网络|convolutional neural networks?",
     r"卷积|池化|特征图|感受野|权重共享|局部连接|图像|convol\w*|pooling|feature maps?|filters?|receptive field"),
    ("transformer", "Transformer 架构",
     r"transformers?|变换器架构",
     r"注意力|编码器|解码器|位置编码|残差连接|序列|attention|encoders?|decoders?|positional|sequence"),
    ("multi-head-attention", "多头注意力",
     r"多头(?:自)?注意力|multi[ -]?head(?:ed)? (?:self[ -])?attention",
     r"投影|并行|拼接|子空间|缩放|点积|查询|线性变换|project\w*|parallel|concatenat\w*|subspaces?|dot.product|quer\w*"),
    ("self-attention", "自注意力",
     r"自注意力|self[ -]attention|intra[ -]attention",
     r"序列|位置|依赖|查询|权重|注意力矩阵|点积|sequence|positions?|dependencies|quer\w*|weights?|dot.product"),
    ("positional-encoding", "位置编码",
     r"位置编码|positional encodings?",
     r"正弦|余弦|顺序|序列|相对位置|绝对位置|嵌入|sinusoid\w*|cosine|sequence|order|embedding"),
    ("hough-transform", "霍夫变换",
     r"霍[夫弗]变换|hough ?(?:transform|变换)",
     r"直线|边缘|投票|参数空间|参数平面|极坐标|累加器|共线|lines?|edges?|vot\w*|parameter|accumulator"),
    ("vector-search", "向量检索",
     r"向量(?:相似[度性]?)?检索|向量搜索|vector (?:similarity )?(?:search|retrieval)",
     r"余弦|嵌入|距离|相似度|近邻|向量库|索引|cosine|embedding|distance|similarity|nearest|index"),
)

_SKIP = re.compile(
    r"^[\d.、 ]*(?:目录|快速导航|目次|原文处理说明|参考(?:资料|文献|阅读)|引用(?:列表|来源|资料)?$|延伸阅读|"
    r"待补|失败|附录|对比表|基线对比|references?\b|bibliography\b|table of contents\b|todo\b)", re.I)
_INCIDENTAL = re.compile(
    r"待补|未能可靠完成|生成失败|仅作(?:为)?对比|不(?:讨论|展开|涉及)|顺带提|仅提及|作为基线|"
    r"^(?:参见|另见|可参考|参考文献|引用来源|\[\d+\])|"
    r"\b(?:todo|tbd|for comparison only)\b", re.I)
_MARKUP = re.compile(r"!?\[\[[^\]]*\]\]|!?\[[^\]]*\]\([^)]*\)|`+[^`]*`+|<[^>]*>|https?://\S+")


def _clean(markdown):
    markdown = re.sub(r"\A\ufeff?---[ \t]*\r?\n.*?^---[ \t]*(?:\r?\n|\Z)", "", markdown, count=1, flags=re.M | re.S)
    markdown = re.sub(r"<!--.*?-->|<table\b[^>]*>.*?</table>", "", markdown, flags=re.I | re.S)
    fence = None
    for line in markdown.splitlines():
        marker = FENCE.match(line)
        if marker:
            run = marker[1]
            if not fence:
                fence = run
            elif run.startswith(fence) and not line[marker.end():].strip():
                fence = None
            continue
        if fence or line.startswith(("    ", "\t")) or line.lstrip().startswith((">", "[^")) or line.count("|") >= 2:
            continue
        yield " ".join(_MARKUP.sub(" ", line).replace("**", "").split())


def _sections(markdown, manifest):
    # Compare headings by name, never by ordinal. A partial delivery can omit
    # empty sections and a later user edit can have no assembly manifest at all.
    omitted = set()
    if manifest and manifest.get("sections"):
        adopted = {a["atom_key"] for a in manifest.get("atoms", ()) if a.get("evidence_ids")}
        for section in manifest["sections"]:
            if "atom_keys" in section and not (set(section["atom_keys"]) & adopted):
                omitted.add(section["title"])
    lines = list(_clean(markdown))
    _, heads, _ = parse_markdown("\n".join(lines), "")
    headings = {h["line_start"]: h for h in heads}
    heading, body, skip = "", [], False
    for i, line in enumerate(lines, 1):
        if head := headings.get(i):
            if body:
                yield heading, " ".join(body)
            # A reader-facing section may contain only subheadings with prose.
            # Preserve that section's subject through its children.
            heading, body = " ".join(head["section_path"]), []
            skip = any(_SKIP.search(part) or _INCIDENTAL.search(part) or part in omitted
                       for part in head["section_path"])
        elif not skip and line and not _INCIDENTAL.search(line) and not line.endswith(("?", "？")):
            body.append(line)
    if body:
        yield heading, " ".join(body)


def extract_topics(title: str, markdown: str, manifest: dict | None = None) -> list[tuple[str, str]]:
    """Rank supported title/lead subjects before topics of individual sections."""
    sections = [(unicodedata.normalize("NFKC", heading), unicodedata.normalize("NFKC", body))
                for heading, body in _sections(markdown, manifest)]
    title = " ".join(unicodedata.normalize("NFKC", title).split())
    found = []
    for slug, label, aliases, cues in _TOPICS:
        alias = re.compile(r"(?<![a-z0-9_])(?:" + aliases + r")(?![a-z0-9_])", re.I)
        context = re.compile(cues, re.I)
        named = bool(alias.search(title))
        for index, (heading, body) in enumerate(sections):
            in_heading = bool(alias.search(heading))
            if not in_heading and not (named and (index == 0 or alias.search(body))):
                # Without a named heading, a passing mention in the lead
                # cannot borrow contextual cues from an unrelated paragraph.
                if index or not alias.search(body[:180]):
                    continue
                lead = re.split(r"[。！？!?]|\.\s", body[:360])
                related = [sentence for sentence in lead if alias.search(sentence)]
                if not related:
                    continue
                body = " ".join(related)
            content = alias.sub("", body).casefold()
            if len(content) < 12 or len(set(context.findall(content))) < 2:
                continue
            found.append((0 if named else 1 if not in_heading else 2, index, slug, label))
            break
    return [(slug, label) for _, _, slug, label in sorted(found)]
