from noodlekb.generation_reading_export import export_reading


def test_export_separates_evidence_without_touching_math_code_or_images():
    raw = """# 示例

## 快速导航

- 重复目录内容

## 间隔
<!-- noodlekb-block:margin/s/task -->
距离由 $|w^Tx+b|$ 决定（p2-b6, p2-v7）。&#x20;
`p2-b6` 不是普通句中的括号型标注。
> 说明：OCR 缺符号。
[原文 PDF 第 2 页](noodlekb://sources/1?page=2)
![原文图示：PDF 第 2 页](images/original.jpg)

~~~~python
# preserve code p2-b6
print("&#x20;")
~~~~
$$
f(x)=x
$$
## 算法
### 待补
未能可靠完成：算法。
[待补原文 PDF 第 3 页](noodlekb://sources/1?page=3)
PDF 第 3 页原文摘录

    audit text
## 原文处理说明
- PDF 第 1 页 `p1-b1`：页码。
"""
    content, refs = export_reading(raw, "source.pdf")
    assert "距离由 $|w^Tx+b|$ 决定。" in content
    assert "p2-v7" not in content and "noodlekb-block" not in content and "OCR" not in content
    assert "原文处理说明" not in content and "audit text" not in content
    assert "快速导航" not in content and "重复目录内容" not in content
    assert 'print("&#x20;")' in content
    assert "f(x)=x" in content and "![配图](images/original.jpg)" in content
    assert "尚未完整覆盖：算法" in content
    assert "source.pdf#page=2" in refs and "source.pdf#page=3" in refs


def test_reader_policy_binds_clean_output_and_preserves_trace_metadata():
    from hashlib import sha256
    from noodlekb.generation_reading_export import READER_POLICY, apply_reader_policy

    raw = "# 标题\n\n## 快速导航\n\n- 重复\n\n## 概念\n正文\n\n[原文 PDF 第 2 页](noodlekb://sources/a?page=2)\n"
    note = {"markdown": raw, "manifest": {"atoms": [{"atom_key": "concept"}]}, "refs": ["original"]}
    actual = apply_reader_policy(note, {"reader_policy": READER_POLICY})
    assert apply_reader_policy(note, {}) == note
    assert "## 概念" in actual["markdown"] and "快速导航" not in actual["markdown"]
    assert actual["manifest"]["source_pages"] == [2]
    assert actual["manifest"]["atoms"] == note["manifest"]["atoms"]
    assert actual["manifest"]["markdown_sha256"] == sha256(actual["markdown"].encode()).hexdigest()
    assert actual["manifest"]["evidence_render_sha256"] == sha256(raw.encode()).hexdigest()
