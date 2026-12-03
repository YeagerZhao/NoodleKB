# NoodleKB

本地文件夹驱动的个人知识管理 Agent，面向资料整理、阅读笔记、引用问答和多个桌面 Agent 共用知识库。

**G1 资料接入底座已通过验收。** Markdown 支持历史回读，PDF 可在后台解析，手动目录同步支持明确的移动和撤回。真实 MinerU 验收已用原 SVM 批次完成下载失败恢复、52 页回读和一张无图注裁图的按需保存。公式保真仍有缺口。

G2 第一轮已支持独立客户端授权和只读 MCP，HTTP 与 MCP 共用固定版本回读。真实 Codex app-server 调用已通过，详情见 [第一轮实施报告](docs/blueprint/execution/g2-retrieval-and-reading/ROUND-01-REPORT.md)。

G2 第二轮已完成带位置的切片和 PostgreSQL 词法搜索，HTTP/MCP 共用授权与固定回读；后续六项修补已验证，包含测试库隔离、证据故障区分与默认日志保护。最新验证范围与v2小型诊断基线见 [修补报告](docs/blueprint/execution/g2-retrieval-and-reading/ROUND-02-REPORT-02.md)。第三轮已实现向量与RRF，支持HTTP/MCP显式选择策略并固定回读。真实课程开发/留出对照中纯向量优于本轮RRF；开源模板仍默认本地词法，向量需要显式外发许可和本人建索引。数据、验收与限制见 [第三轮报告](docs/blueprint/execution/g2-retrieval-and-reading/ROUND-03-REPORT.md)。引用问答尚未实现。

## 当前已有与计划能力

| 内容 | 状态 |
| --- | --- |
| 独立 MVP 需求、架构、决策和验收蓝图 | 已建立 |
| 本地 Git、忽略规则、协作与发布说明 | 已建立 |
| 文档检查脚本与 CI 配置 | 已建立；远端运行结果另行核对，不据配置宣称通过 |
| Markdown 编号、版本快照、回读和最小 HTTP 接口 | 本地验证通过；支持指定历史解析视图；见 [G1 修补报告](docs/blueprint/execution/step-02-g1/REPORT-02.md) |
| 单份 PDF 持久解析任务与按页回读 | 真实课件的下载恢复、按页回读及按需保存裁图通过。范围下载优先取 V1 清单，见 [第二轮 PDF 实施报告](docs/blueprint/execution/step-03-g1-pdf/REPORT-02.md) |
| 手动目录同步 | 本地验证通过，可发现和更新 Markdown、PDF，识别明确移动，撤回已移出资料。见 [G1 收尾报告](docs/blueprint/execution/step-05-g1-file-lifecycle/REPORT.md) |
| 客户端授权与只读 MCP | 支持按文件、修订和视图授权、撤权，Codex 实际工具调用通过，其他宿主状态见 G2 第一轮报告 |
| 切片与词法搜索 | 已验证；本人显式建立索引后，通过 HTTP/MCP search 搜索当前获授权原文并固定回读 |
| 向量与RRF | 已实现；真实课程对照及固定回读已验证，词法默认保留；未验证全课程规模 |
| 引用问答与重排 | 问答待第四轮；重排按候选排名失败及成本决定是否引入 |
| 按规则整理、内部原子生成、章节 Markdown 组装 | 规划中 |
| Web 原文—笔记阅读、内置多轮 Agent 及轻量导航图 | 规划中 |
| Codex / Antigravity / DSH 共用知识库、授权与恢复 | 规划中 |

TXT、Word/DOCX、工具内部自主循环检索、实时监听、复杂重排和多 Worker 不属于首版。轻量图谱属于 MVP，但只从共享笔记生成 Source、Note、TopicHub 及源自、主题、显式双链关系。

## 产品主线

~~~text
本地原件 → 解析及版本 → 原文检索与回读
                 └→ 内部知识点原子 → 多篇章节笔记 → 阅读与导航
Web / MCP ────────────── 共用一个本地领域服务
~~~

Inbox 是可选投递缓冲，默认 PRIVATE；资料归位不自动公开。每份原文可对应多篇笔记，原子单元保存在内部，最终章节保存为 Markdown。

MVP 规划提供两种 Agent 入口。只开 Web 即可用内置 LangGraph 对话问答、精读、归档或局部改笔记。外部桌面 Agent 在自己的对话中通过 MCP 调用同一知识服务。两者都能向 `ask_knowledge` 提问，取得候选回答、引用及证据缺口，再用已有证据回答或说明缺口、追问并等待用户；MVP 不规划证据不足后的自主追加检索或阅读。任务检查点仅供内部恢复，外部写入进度凭业务回执查询。见 [MVP 架构图与工具契约](docs/blueprint/02-opensource-benchmark-and-architecture.md)。

MVP 中，外部 Agent 可显式委托同一笔记生成流程，也可直接提交带合法来源的 Markdown，无需构造内部原子清单。普通授权新建和规则内整理自动执行；修改人工笔记、扩大共享等风险操作等待确认。来源笔记跟随原文权限，不单独分享；委托任务可恢复，外部凭自己的业务回执查询结果。这些写入能力仍待 G3 实现。

## 从哪里开始

- [MVP 蓝图入口](docs/blueprint/README.md)：五份主文档及当前范围。
- [执行工作区](docs/blueprint/execution/README.md)：每步先规划和解释，交付后共同复盘。
- [后端开发说明](backend/README.md)：当前后端环境、配置、迁移、HTTP 与只读 MCP 的开发入口。
- [源码来源记录](docs/LEGACY_REFERENCES.md)：旧生成机制的参考范围，业务代码尚未移植。
- [贡献与本地 Git](CONTRIBUTING.md)：提交粒度、README 同步要求和必要检查。
- [开源与发布方案](docs/OPEN_SOURCE_AND_RELEASE.md)：预览版与 MVP 的发布条件。
- [开源仓库组织参照](docs/REPOSITORY_DESIGN_REFERENCE.md)：学习 Adaptive-rag 的代码、文档与评测组织，不改变当前产品设计。
- [变更记录](CHANGELOG.md)、[安全与资料边界](SECURITY.md)、[第三方来源说明](THIRD_PARTY_NOTICES.md)。

## 本地可运行的检查

仅运行下列文档检查需要 Python 3.10+ 和 Git，不需要模型密钥或数据库。后端开发另需 Python 3.12+、uv 和 PostgreSQL 16，见后端开发说明。

~~~shell
python scripts/check_docs.py
git status --short
git log --oneline -5
~~~

此检查验证文档与仓库边界，不能证明业务能力。GitHub Actions 当前只运行同一个文档检查；后端测试在本地按专用数据库配置运行，尚未接入远端 CI。

检查范围为 Git 已跟踪文件及未被忽略的新增文件。被忽略的本地 .env、知识目录和缓存可正常存在；若被强制加入跟踪，仍检查私密路径。该工具不扫描密钥内容，也不校验所有标题锚点。

## 开发与发布节奏

G0 样例和准备报告已交付。G1 已完成 Markdown 版本回读、单份 PDF 任务和真实样例核对。后续按实际结果推进：G2 检索阅读及只读 MCP → G3 整理、原子与章节生成 → G4 导航图、三方及可发布 MVP。

G2 提前验证三个接入对象只读兼容；G3 从不依赖模型的笔记保存/编辑开始，再接内部生成与自主整理。G0 实际结果见 [实施报告](docs/blueprint/execution/step-01-g0/REPORT.md)。G0 前最后修复见 [记录](docs/blueprint/execution/PRE-G0-FIXES-2026-12-02.md)。

[单份 PDF 接入报告](docs/blueprint/execution/step-03-g1-pdf/REPORT.md) 记录后台任务、页码定位、真实调用与质量核对结果。G1 的文件身份、版本和撤回验收见 [G1 收尾报告](docs/blueprint/execution/step-05-g1-file-lifecycle/REPORT.md)。

源码已公开到 [YeagerZhao/NoodleKB](https://github.com/YeagerZhao/NoodleKB)，后续持续维护。代码公开与应用版本发布分开：当前仍在开发，未发布完整 MVP。可独立试用后再考虑预览版本，MVP 验收通过后才发布 v0.1.0。

## README 的维护约定

每个功能交付同时更新本文件的状态、使用方式和限制；配置、启动步骤、支持格式、接口或部署行为变化时，同一提交更新相应说明。状态只能从真实实现和验证结果得出，不能因为合并设计文档就标已完成。

功能细节放在专门文档，README 保持为新用户的简明入口。CHANGELOG 记录用户可见变化，执行报告记录过程和证据；发布时检查三者一致。

## 许可

沿用原项目的 [AGPL-3.0 许可证](LICENSE)。依赖、模型、解析服务与未来移植代码的来源分别记录，参见 [第三方来源说明](THIRD_PARTY_NOTICES.md)。
