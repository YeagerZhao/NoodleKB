"""Local, project-scoped concept identities. No service or database required."""
import pytest

from noodlekb.concept_match import match_concept, normalize_name, rank_candidates


def _term(name, definition, *aliases):
    return dict(name=name, definition=definition, aliases=list(aliases))


def _known(key, *args):
    return dict(id=key, **_term(*args))


@pytest.mark.parametrize("name", [
    "支持向量机", "ＳＶＭ", "Support-Vector Machine", "Support Vector Machines", "Support Vector Machine(s)",
])
def test_bilingual_identity(name):
    existing = [_known("a", "支持向量机", "寻找最大间隔的分类超平面", "SVM", "Support Vector Machine")]
    assert match_concept(_term(name, "最大化间隔的分类器，决策边界是超平面。"), existing) == "a"


def test_initials_and_new_bilingual_terminology():
    forest = _known("b", "Random Forest Classifier", "对多棵决策树预测结果投票")
    assert match_concept(_term("RFC", "基于子样本训练多棵决策树，再投票。"), [forest]) == "b"
    assert match_concept(_term("随机森林分类器", "集成决策树并投票。", "Random Forest Classifier"), [forest]) == "b"
    assert match_concept(_term("RFC", "互联网协议规范文档。", "Request For Comments"), [forest]) is None


def test_existing_aliases_and_canonical_names():
    known = _known("low-rank", "低秩适配", "冻结权重，只训练低秩矩阵", "LoRA", "Low-Rank Adaptation")
    assert match_concept(_term("LoRA", "以低秩矩阵更新冻结的权重"), [known]) == "low-rank"
    variant = _term("QLoRA", "以低秩矩阵更新冻结的量化权重", "LoRA")
    assert rank_candidates(variant, [known]) == ["low-rank"]
    assert match_concept(variant, [known]) is None
    assert match_concept(_term("LoRA", known["definition"]), [dict(variant, id="q")]) is None
    assert match_concept(_term("低秩适配", "冻结权重，只训练低秩矩阵"), [known]) == "low-rank"


@pytest.mark.parametrize("first,second,query", [
    (_known("ml", "Transformer", "使用自注意力的序列模型"),
     _known("ee", "Transformer", "通过电磁感应进行电压变换"),
     _term("Transformer", "基于自注意力机制的序列编码器")),
    (_known("ml", "kernel", "在特征空间里计算内积", "核函数"),
     _known("os", "kernel", "操作系统中管理硬件、调度进程的核心", "操作系统内核"),
     _term("Kernel", "计算高维空间内的向量内积")),
])
def test_conflicting_senses_with_same_spelling(first, second, query):
    assert match_concept(query, [second]) is None
    assert match_concept(query, [second, first]) == first["id"]
    assert match_concept(_term(first["name"], ""), [first, second]) is None
    assert match_concept(query, [first, dict(first, id="other")]) is None


def test_acronym_conflict_despite_overlapping_descriptions():
    known = _known("rag", "RAG", "内部项目文档的检索增强生成", "Retrieval-Augmented Generation")
    traffic = _term("RAG", "内部项目文档的交通灯式状态标注", "Red Amber Green")
    assert match_concept(traffic, [known]) is None


def test_bilingual_shared_name_cannot_override_qualified_subject():
    architecture = _known("net", "Transformer 架构", "使用多头注意力的序列模型", "Transformer", "Transformer model")
    component = _known("part", "Transformer 自注意力", "序列建模的多头注意力组件",
                       "Self-Attention", "Transformer")
    assert match_concept(architecture, [component]) is None
    assert match_concept(component, [architecture]) is None
    assert match_concept(_term("Transformer", "使用多头注意力的序列网络"), [component, architecture]) == "net"
    assert match_concept(_term("Transformer 架构", "使用多头注意力的序列网络"), [architecture]) == "net"
    assert match_concept(_term("Transformer", "一种电压变换设备模型"), [architecture]) is None


def test_shared_full_translation_and_context_support_wording_variants():
    known = _known("self", "自注意力", "以查询参与同一序列元素的权重计算", "Self-Attention")
    assert match_concept(_term("自注意力机制", "同一序列内部查询与键计算权重", "Self-Attention"), [known]) == "self"
    alt = _known("adapt", "低秩适配", "冻结权重只训练低秩更新矩阵", "Low-Rank Adaptation")
    assert match_concept(_term("低秩适应", "低秩更新仅训练额外矩阵", "Low-Rank Adaptation"), [alt]) == "adapt"
    inflected = _known("h", "霍夫变换", "对参数空间投票检测直线", "Hough Transform", "Hough Transformation")
    assert match_concept(_term("Hough Transform", "在参数空间进行投票"), [inflected]) == "h"


def test_only_related_attention_concepts_keep_separate_identities():
    known = _known("self", "自注意力", "在同一序列内用查询与键的点积计算权重", "Self-Attention")
    other = _known("multi", "多头注意力", "并行计算多个注意力头，拼接投影结果")
    related = _term("相对位置表示", "让同一序列内的查询与键感知位置并改变权重。")
    assert match_concept(related, [known]) is None
    assert rank_candidates(related, [known]) == ["self"]
    query = _term("Self‑attention", "从输入序列的各个位置生成查询，计算注意力权重。")
    assert match_concept(query, [other, known]) == "self"
    assert rank_candidates(query, [other, known], 1) == ["self"]
    assert rank_candidates(query, [known], 0) == []


def test_name_normalization_preserves_significant_symbols_and_versions():
    assert normalize_name(" Ｃ＋＋ ") != normalize_name("C#")
    assert normalize_name("V2") != normalize_name("v3")
    assert normalize_name("Self‑attention") == normalize_name("self  attention")
