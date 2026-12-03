# Markdown 原文定位

## 行号
Markdown 行号从 1 开始，行范围包含首尾两行。末尾换行结束当前行，不凭空增加新行。

## 接口示例
下面的标识符属于源代码，不能被当作标题。

```python
def sync_markdown(relative_path):
    return {"path": relative_path}
# code heading is not a document heading
```

## 表格
| 类型 | 定位 |
| --- | --- |
| PDF | 物理页码 |
| Markdown | 固定修订行范围 |
