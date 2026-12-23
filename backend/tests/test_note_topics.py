"""Published note interpretation only. No library, database or model calls."""
import pytest

from noodlekb.note_topics import extract_topics


@pytest.mark.parametrize("title,body", [
    ("ＲＡＧ 基础", "先从知识库检索材料，把返回的证据放入上下文，最后生成答案。"),
    ("Retrieval-Augmented Generation", "A retriever collects documents and a generator uses them as context."),
    ("检索增强生成的优化", "## 证据筛选\n对召回的段落做重排，避免低相关度片段占据生成模型的上下文。"),
])
def test_same_topic_for_intro_and_advanced_lectures_without_query_rewriting(title, body):
    assert extract_topics(title, body) == [("rag", "检索增强生成（RAG）")]


@pytest.mark.parametrize("name", ["Support Vector Machine", "Support Vector Machines", "SVM", "支持向量机"])
def test_subject_not_determined_by_language(name):
    assert extract_topics(name, "二分类时寻找一个超平面，令最近点与它的间隔最大。") == [
        ("svm", "支持向量机（SVM）")]


def test_section_subjects_need_local_support_and_are_ranked_after_main_topic():
    markdown = """# 编码器实验
Transformer 用注意力连接序列的不同位置，并对编码器输出做残差连接。

## Multi-head attention
分别做多组线性投影，并行计算点积，再将各子空间的结果拼接。

## 位置编码
序列嵌入加入正弦与余弦信号后保留了相对位置。

## 多头注意力实现
先将权重投影到不同子空间，最后拼接多组结果。
"""
    assert [key for key, _ in extract_topics("实验", markdown)] == [
        "transformer", "multi-head-attention", "positional-encoding"]


def test_parent_subject_can_be_explained_in_nested_sections():
    body = "## CNN\n### 图像表示\n卷积核对局部图像做运算，再用池化缩小特征图。"
    assert extract_topics("视觉方法", body) == [("cnn", "卷积神经网络（CNN）")]


def test_delivered_sections_not_unpublished_plan_or_placeholder():
    manifest = {
        "sections": [
            {"title": "CNN", "atom_keys": []},
            {"title": "SVM", "atom_keys": ["missing"]},
            {"title": "Hough 变换", "atom_keys": ["saved"]},
        ],
        "atoms": [{"atom_key": "saved", "evidence_ids": ["p2-b8"]}],
    }
    body = """# 多种方法
## CNN
图像用卷积提取特征图，再做池化。
## SVM
分类时可选择间隔最大的超平面以区分不同样本。
## Hough 变换
每个边缘点在参数空间投票，累加器中峰值对应图像上的直线。
### 待补
RAG 先从库中检索，将召回证据交给生成模型。
"""
    assert extract_topics("图像处理", body, manifest) == [("hough-transform", "霍夫变换")]
    # A later edit may have no manifest. Only the new body is authoritative.
    assert extract_topics("图像处理", "## CNN\n图像通过卷积层和池化层提取不同尺度的特征图。") == [
        ("cnn", "卷积神经网络（CNN）")]


@pytest.mark.parametrize("title,body", [
    ("RAG", "Status labels follow a red, amber, green traffic light system."),
    ("CNN", "The network reported the election results during its evening broadcast."),
    ("Transformer", "绕组匝数比决定电压变化。利用电磁感应实现电压变换。"),
    ("课程目录", "# 目录\n## SVM\n超平面、最大间隔和支持向量机分类条件。"),
    ("讲义", "## 参考文献\nSupport Vector Machines: classification with maximum margin."),
    ("RAG", "## 尚待补全\n检索上下文后再根据召回证据生成回答。"),
    ("讲义", "## SVM\n生成失败，分类超平面与间隔的推导待补。"),
    ("算法对照", "| 算法 | 说明 |\n|---|---|\n| SVM | 找到分类间隔最大的超平面。 |"),
    ("实验", "模型精度提升了几个百分点。SVM 只作为基线进行分类间隔对比。"),
    ("实验", "课前读物也列出了 SVM。另一种方法通过分类间隔和超平面计算误差。"),
    ("检索", "## 查询改写\n根据意图拆分为多种子问题，扩展语义召回范围。"),
    ("课程", "### SVM\n\n仅作对比。\n## 另一个算法\n分类任务里会出现间隔与超平面两个术语。"),
    ("图像", "SVM SVM SVM SVM SVM SVM SVM"),
    ("提纲", "---\ntopics: [RAG]\n---\n[[SVM]]\n检索到证据后由模型生成答案。"),
    ("提纲", "~~~md\n## SVM\n这种分类算法会选择间隔最大的超平面。\n~~~\n"),
    ("笔记", "> SVM 要求分类时能找到间隔最大的超平面。"),
    ("笔记", "## 同名片段\nBRAG 先检索事实再利用这些证据生成答案。"),
    ("不在词表中的常见标题", "一些正文内容，篇幅足够但并不包含已知专题。"),
])
def test_ambiguity_and_incidental_references_are_not_subjects(title, body):
    assert extract_topics(title, body) == []
