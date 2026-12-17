# NoodleKB

**把 PDF 和 Markdown 留在自己的文件夹里，让助手按内容整理、带着出处回答问题，并把课件写成可编辑的笔记。**

[快速开始](docs/QUICKSTART.md) · [无需模型的测试](docs/QUICKSTART.md#只跑离线用例) · [工作台](web/README.md) · [接入 MCP](backend/README.md#配置mcp客户端) · [实验记录](docs/TECHNICAL-SELECTION.md) · [English overview](#english-overview)

[![Application smoke checks](https://github.com/YeagerZhao/NoodleKB/actions/workflows/application.yml/badge.svg?branch=main)](https://github.com/YeagerZhao/NoodleKB/actions/workflows/application.yml)
[![Documentation](https://github.com/YeagerZhao/NoodleKB/actions/workflows/docs.yml/badge.svg?branch=main)](https://github.com/YeagerZhao/NoodleKB/actions/workflows/docs.yml)

> **Windows 本地开发版** · 原件、笔记、历史快照和数据库保存在本机。阅读 Markdown 和关键词查找无需模型。PDF 解析、向量化、重排和生成可能发送资料到外部服务，需要配置与授权。

![工作台正在阅读第 2 版笔记，右栏回答移动文件是否会自动共享，并标出 PDF 第 2 页的英文原句](docs/media/reading-citations.png)

*“移动私有文件会让它自动变成共享文件吗？”* 在笔记旁提问，右栏给出了英文原句。点击 **打开原文 · 第 2 页**，就能核对当时引用的那一版课件。

## 先试一次本地搜索

准备 Python 3.12、uv、Node.js 24 和 Docker Desktop。在全新的 Windows 检出中运行下列命令。已有资料库请先看[升级与目录约束](backend/README.md)，保留原配置。

```powershell
git clone https://github.com/YeagerZhao/NoodleKB.git
Set-Location NoodleKB
python scripts/init_demo.py
```

初始化脚本会生成本机配置并复制一份[公开样例](evals/fixtures/g0/source/guide.md)。看到 `Created` 后，按 **[启动数据库、API 与 Web](docs/QUICKSTART.md#从工作台开始)** 继续。登录选择“仅本地阅读与查找”，同步目录、建立本地索引，再按 `Ctrl+K` 搜索 **指纹**。点开第一章，核对一句话为什么需要文件身份和内容版本来定位。

只有 Python 环境也可以[跑三条离线测试](docs/QUICKSTART.md#只跑离线用例)，看排名如何合并、重复段落怎样被剔除，以及同一页的表格和正文如何保留各自的引用。

## 工作台里的三件事

想看完整流程，可按[分章阅读、个人记录与知识导航](docs/WORKFLOWS.md)试用。已有库请先查看[备份与升级](docs/WORKFLOWS.md#备份与升级)，新版本需要迁移到 `0014_navigation`。

### 从新文件到问答

将资料放入配置好的文件夹，点“同步目录”。Markdown 随同步解析，PDF 要先确认发送给 MinerU。可读后通过行末的 **更多操作 → 资料准备与索引** 检查当前版本。先建立本地索引，需要 Fast 或 Enhanced 时再建立向量索引。更新原件后重新同步并检查新修订，搜索不会自动重建索引。

打开资料时，右栏跟随当前原文，也能固定一份资料或限定到目录。检索按授权范围取证，引用记录文件、修订、解析视图和页码或行号。原件受控移动后仍能按权限回读旧引用。详见[工作台操作](web/README.md)与[固定引用的位置规则](backend/README.md#固定引用的位置规则)。

### 生成笔记与接续修改

授权后，选一份已解析的 PDF，发送 **生成笔记**。核对底栏预览和保存路径。刷新后从“任务记录”继续查看原任务。等到“笔记已保存”，在同一对话发送 **第二节改短**，核对差异后确认写入新版。原文可以关联多篇笔记。

<details>
<summary>查看笔记与 PDF 对照阅读的实测截图</summary>

![左侧目录选中第二节，中间对照显示笔记与 PDF 第 2 页](docs/media/side-by-side.png)

两张阅读截图来自隔离工作台的浏览器验收，使用自编讲义的三页版本和已核对的解析快照。仓库中的[公开 PDF](evals/fixtures/g0/source/reading-guide.pdf)有四页。阅读支持整页切换，也可以开启对照与同步滚动。

</details>

### 在右栏整理原件

设置 `00_inbox` 和 `sources` 后同步。在右栏说 **智能分类收件箱** 先看建议，或在授权后说 **按主题整理收件箱**，让助手自动归位依据充分的资料。也可用 **按规则整理收件箱** 执行本地前缀规则。

同一对话可以接着问“第三项为什么没移动？”，也可以说“按主题整理收件箱，再分别总结刚才归位的资料”。助手会先核对移动回执，再从可读的原件中取证。批量概述最多读取五份资料的 PDF 首页或 Markdown 开头，并标明范围。选择“查看整理计划”可查看逐项状态。

<details>
<summary>查看真实整理结果 · 两份天体物理讲义归位，一份资料待澄清</summary>

![两份讲义归入同一个新目录，只有“稍后补充”的文件留在原处](docs/media/organize-result.png)

三份资料均为自编样例。模型读取标题和必要摘录，可以补读并建议新目录。程序核实原文依据、目标、版本与冲突。批次中断时，未复核的建议停在预览。更多资料可继续分批预览。

</details>

当前自动移动限 Windows 同卷，保留原名且不覆盖。整理不改变共享范围，扩大共享需要单独确认。详见[执行与恢复边界](backend/README.md#原件整理)。

## 一个问题如何找到原文

```mermaid
flowchart TD
    Web["React + TypeScript 工作台"] --> API["FastAPI · 会话与授权"]
    API --> Agent["统一 Agent Runtime · 对话、工具选择与回执"]
    Host["外部 Agent"] --> MCP["MCP Server · 客户端授权"]
    MCP --> RAG["共享检索服务 · Fast / Enhanced"]
    Agent --> QA["问答与引用核验"]
    QA --> RAG
    Agent --> Intent["提出 PDF 生成请求"]
    Intent -->|本人确认设置| Job
    API --> Job["PDF 笔记生成任务"]
    Agent --> Edit["笔记提案与确认"]
    Job --> Save["保存与版本回执"]
    Edit --> Save
    Agent --> Move["分类复核与文件移动"]
    RAG --> Store["本地文件与快照 · PostgreSQL + pgvector"]
    Move --> Store
    Save --> Store
```

- [统一对话入口](backend/src/noodlekb/workbench_agent.py)在同一线程内调度[问答](backend/src/noodlekb/workbench_chat_graph.py)、[小节修改](backend/src/noodlekb/workbench_chat_edit.py)和[原件整理](backend/src/noodlekb/organization_graph.py)。权限、版本、写入和恢复由业务服务核对。可跟读[复合任务和旧标签页的回归测试](backend/tests/test_workbench_agent.py)。
- [笔记生成](backend/src/noodlekb/generation.py)有独立的任务号和固定阶段，包括图文取证、规划、分节起草、审阅与保存。任务受理、候选完成和正式保存分别记录。可查看[写入后丢失任务回执的恢复用例](backend/tests/test_note_generation.py)。
- Web 与外部宿主复用[检索服务](backend/src/noodlekb/rag_search.py)。首页本地关键词查找可以直接打开片段。右栏问答还会生成回答并校验引用编号。

| 原文取证 | 召回、排序与筛选 | 返回结果的含义 |
| --- | --- | --- |
| Fast（默认） | 原问题向量 Top 5，校验来源、严格分数过滤、同页去重。MCP 默认阈值 0.60 | 最多 5 段。命中表示通过粗筛，取证阶段不调用生成模型 |
| Enhanced | 最多 3 个子问，双语 BM25 与向量各取 20，按名次融合后取 20，去重、重排取 5，再逐问选证 | 最多 15 段，保留子问关联。支持程度由模型判断，可能误判 |

### MCP 怎样使用

默认工具为 `NoodleKB_Search`。外部宿主自行维护对话并组织答案。每个客户端有独立的资料范围和外发许可，浏览器授权不会传给外部客户端。跨端查找正式笔记时使用 `target="notes"`，不要带 `preset`。

```json
{"query":"移动文件会自动共享吗？","prefix":"sources","preset":"enhanced"}
```

返回的 `source_path` 可供宿主打开当前文件，`source_ref` 标识固定版本的位置。精确历史回读通过内部服务或受限 HTTP 完成。可选的宿主视觉、候选与发布工具要独立启用并授权。[连接配置和返回示例](backend/README.md#配置mcp客户端)

## 证据与限制

| 已做的对照或验收 | 观察到的结果 | 适用范围 |
| --- | --- | --- |
| 136 道中文可答题，同一双语混合候选池直接取前五与重排后取前五 | 必要事实宏平均 Recall@5 从 86.27% 到 89.09%，前五找齐从 111 题到 114 题 | 评估检索阶段，参考事实由 AI 拟定，未测最终回答准确率 |
| 一份课件，8 道可答题，比较重排前是否去重 | 重排输入从 260 段到 237 段，找齐事实从 6 题到 7 题 | 单样本，无法证明普遍提速 |
| 16 份 PDF 隔离副本，复用冻结解析 | 13 份归位且旧引用均可读，3 份留在原处 | 记录自动执行覆盖。分类参考未经人审 |

查看[技术选型与验证记录](docs/TECHNICAL-SELECTION.md)和[评测方法](evals/README.md)。上表为分阶段实验记录，公开样例可以验证机制。私人语料和逐题轨迹不随仓库分发。CI 覆盖文档、演示初始化、部分离线测试和前端构建。真实模型、PostgreSQL 集成与 Windows 文件操作需独立验收。

**当前边界**　独立工作台已用自编 6 页小册实测真实解析、两档问答和两章生成。第二章草稿受阻后，在同一任务中单独重做并保存。独立笔记、来源目录、共享导航、固定版本链接和 Codex 检索撤权也已验证。真实长书质量、三种桌面宿主的完整对照和正式发行仍待验证。详见[实测记录](docs/TECHNICAL-SELECTION.md)。

## English overview

NoodleKB is a local-first workspace for PDF and Markdown. Organize files with a reviewable agent, open citations at the original revision, and turn a lecture into editable notes. The [Windows demo](docs/QUICKSTART.md) starts with a public Markdown sample and local search. PDF parsing, embeddings, reranking and generation require separately configured services and permissions.

## 文档与参与

[后端与 API](backend/README.md) · [前端工作台](web/README.md) · [贡献指南](CONTRIBUTING.md) · [变更记录](CHANGELOG.md) · [安全与数据边界](SECURITY.md) · [开源与发布](docs/OPEN_SOURCE_AND_RELEASE.md) · [第三方来源](THIRD_PARTY_NOTICES.md) · [旧工程参考](docs/LEGACY_REFERENCES.md) · [AGPL-3.0](LICENSE)
