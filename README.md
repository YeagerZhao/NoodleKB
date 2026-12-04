# NoodleKB

本地文件夹驱动的个人知识管理 Agent，面向资料整理、阅读笔记、引用问答和多个桌面 Agent 共用知识库。

**项目正在开发，尚未发布完整 MVP。** 当前可运行的是资料接入、历史回读、授权和检索后端；Web、内置 LangGraph Agent、笔记生成及知识图谱仍在规划中。

## 当前可以做什么

| 能力 | 当前状态与限制 |
| --- | --- |
| Markdown 版本管理 | 登记资料、保存正文修订，按指定修订及解析视图回读 |
| PDF 解析与阅读 | 获准后交由 MinerU 后台解析，按物理页回读；优先按范围取 V1 清单，图片按需保存；公式保真仍有缺口 |
| 手动目录同步 | 发现和更新 Markdown/PDF，识别明确移动及撤回，区分读取失败与确实缺失 |
| 独立客户端授权 | 按文件、修订及视图授予或撤销读取权，移动不改变文件身份 |
| HTTP / MCP 检索 | 词法、向量及 RRF 三种模式，命中携带固定修订、位置及回读参数 |
| 云端调用控制 | PDF 解析、文档向量化及查询向量化分别授权；模板默认本地词法 |
| 引用问答、Web、笔记与导航图 | 尚未实现，见 [MVP 蓝图](docs/blueprint/README.md) |

当前仅支持 Markdown 和 PDF。检索需要本人显式建索引；返回原文片段不等于生成答案。真实课程小样本中，纯向量优于本轮 RRF，因此没有把 RRF 设为默认。评测口径、成绩和可复现范围见 [评测说明](evals/README.md)。

Codex app-server 已实测 MCP 工具调用与固定回读；DSH 仅完成工具发现探针，Antigravity 实连待验。不能据此宣称所有桌面宿主已兼容。

## 开始使用与开发

当前运行入口见 [后端开发说明](backend/README.md)：Python 3.12+、uv、PostgreSQL 16，以及按需配置的解析和向量服务。配置从 [.env.example](.env.example) 开始，真实凭证只放本地。

仅检查仓库文档需要 Python 3.10+ 和 Git：

~~~shell
python scripts/check_docs.py
~~~

GitHub Actions 当前只运行文档检查，后端测试尚未接入远端 CI。文档检查通过不表示产品已完成验收。

## 产品主线与后续路线

~~~text
本地原件 → 解析及版本 → 检索与固定回读 → 引用问答
                 └→ 内部知识点单元 → 章节笔记 → Web 阅读与导航
Web 内置 Agent / 外部 Agent 的 MCP ── 共用一个本地领域服务
~~~

整理和索引独立：已有目录可以直接接入；Inbox 是可选投递缓冲，不要求先归档再检索。每份原文可对应多篇章节笔记，原子单元仅在内部保存，章节笔记保存为 Markdown。

G1 资料底座及 G2 前三轮检索已交付。接下来完成有界检索质量优化和引用问答、Web 阅读；再交付整理、笔记生成/编辑、内置 Agent 和轻量导航图。图谱只表达来源、主题和显式双链，不做跨源知识归并或 GraphRAG。

内置 Agent 与外部宿主共用知识服务，外部宿主管理自己的对话。MVP 不规划证据不足后的自主追加检索或阅读。普通授权操作自动执行，风险修改等待确认；这些写入能力尚待实施。

## 文档导航

- [MVP 需求、架构、路线与决策](docs/blueprint/README.md)
- [后端配置、接口、授权和 MCP](backend/README.md)
- [公开样例、评测结果与限制](evals/README.md)
- [贡献指南](CONTRIBUTING.md)、[开源资料边界与发布方案](docs/OPEN_SOURCE_AND_RELEASE.md)
- [变更记录](CHANGELOG.md)、[安全说明](SECURITY.md)、[第三方来源](THIRD_PARTY_NOTICES.md)
- [旧工程参考与来源记录](docs/LEGACY_REFERENCES.md)

公开文档服务于使用、贡献和复现。日常 PLAN、Review、学习复盘、求职材料和私人运行输出只在本地维护；源码与选定评测继续随实现更新。

## 许可

沿用原项目的 [AGPL-3.0 许可证](LICENSE)。第三方代码、资源、模型和服务的条件分别记录，见 [第三方来源说明](THIRD_PARTY_NOTICES.md)。
