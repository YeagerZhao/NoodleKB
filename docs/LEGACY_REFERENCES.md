# 旧工程参考范围

新仓库独立初始化，旧源码保持原处。G3-B首轮已适配旧版覆盖核对和局部修复纯算法，未迁入旧存储或任务系统。

蓝图03中的 services/noodle/... 是原工程内部的相对路径，现已保留为文字参考，不能当作新仓库存在的文件。来源仓库为 [JaegerZhao/Noodle_Agent](https://github.com/JaegerZhao/Noodle_Agent)。

本地定向阅读涉及的文件记录在 [哈希清单](legacy-reference-manifest.json)。其中有未提交修改，所以不能编造远端永久链接来代表相同版本；清单不包含个人绝对目录，也不包含源码或密钥。

后续移植步骤：

1. 在开发者自己的旧检出中确认相对路径和哈希，读取对应函数及依赖。
2. 只提取当前步骤必要机制，解释新旧数据模型及耦合差异。
3. 将获准引入的实现写入新 backend/frontend，记录来源与许可。
4. 用新契约验证并提交，再把架构/面试材料中的实现引用补为新仓库真实文件。

这不是旧知识库迁移方案，不要求把整份旧工程、私人 data 或解析缓存复制进新仓库。

## G3-B首轮实际复用

- 直接复用新版G1固定修订/解析视图回读、快照、引用编码及现有AnswerClient/ProviderHTTPClient；发布复用G3-A NoteService和操作记录。
- 适配旧`next/assembly_generation.py`的`checked_source_draft`：每个原文块明确归属或结构性排除，不悄悄丢弃；落到新版`generation_contracts.checked_plan`。
- 适配旧`apply_source_patch`按稳定身份替换并重新校验的思路，得到`apply_atom_patch`纯函数及对应测试。本轮没有接入自动返修循环，不将纯函数存在写成已交付自动修复。
- 借鉴旧checkpoint/输入兼容机制，在新PG任务/Atom结果上绑定原文、计划及模型/模板指纹；没有搬旧文件checkpoint存储或Worker。
- 未复用旧ATOMIC=完整独立笔记的模型、SQLite、Concept归并及旧发布调度；新版Atom是内部知识点，用户编辑的是Markdown笔记修订。

本轮相关旧文件指纹沿用上述清单；新实现的来源注释和测试写明适配关系，不以文字相似替代新版权限、来源和幂等验收。
