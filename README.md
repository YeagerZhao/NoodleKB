# NoodleKB

**一个面向 PDF 和 Markdown 的本地知识管理 Agent。** 在自己的文件夹里整理资料，跨文档提问，沿引用回到原文，把课件和论文写成可编辑的笔记。

[快速开始](docs/QUICKSTART.md) · [无需模型的测试](docs/QUICKSTART.md#只跑离线用例) · [工作台](web/README.md) · [接入 MCP](backend/README.md#配置mcp客户端) · [实验记录](docs/TECHNICAL-SELECTION.md) · [English overview](#english-overview)

[![Application smoke checks](https://github.com/YeagerZhao/NoodleKB/actions/workflows/application.yml/badge.svg?branch=main)](https://github.com/YeagerZhao/NoodleKB/actions/workflows/application.yml)
[![Documentation](https://github.com/YeagerZhao/NoodleKB/actions/workflows/docs.yml/badge.svg?branch=main)](https://github.com/YeagerZhao/NoodleKB/actions/workflows/docs.yml)

> **Windows 本地开发版** · 原件、笔记、历史快照和数据库保存在本机。阅读 Markdown 和关键词查找无需模型。PDF 解析、向量化、重排和生成可能发送资料到外部服务，需要配置与授权。

![工作台正在阅读第 2 版笔记，右栏回答移动文件是否会自动共享，并标出 PDF 第 2 页的英文原句](docs/media/reading-citations.png)

*图中为早期工作台实测，使用自编资料。当前版本登录后先进入对话首页，侧栏可进入资料库。*

*“移动私有文件会让它自动变成共享文件吗？”* 在笔记旁提问，右栏给出了英文原句。点击 **打开原文 · 第 2 页**，就能核对当时引用的那一版课件。

## 先试一次本地搜索

准备 Python 3.12、uv、Node.js 24 和 Docker Desktop。在全新的 Windows 检出中运行下列命令。已有资料库请先看[升级与目录约束](backend/README.md)，保留原配置。

```powershell
git clone https://github.com/YeagerZhao/NoodleKB.git
Set-Location NoodleKB
python scripts/init_demo.py
```

初始化脚本会生成本机配置并复制一份[公开样例](evals/fixtures/g0/source/guide.md)。看到 `Created` 后，接着[启动数据库、API 与 Web](docs/QUICKSTART.md#从工作台开始)，跳过已执行的初始化命令。双击 [Open-NoodleKB.cmd](Open-NoodleKB.cmd) 登录，选「仅本地阅读与查找」。在对话首页打开「资料库」，同步目录，为 `guide.md` 建立本地索引，再按 `Ctrl+K` 搜索 **指纹**。

只有 Python 环境也可以[跑三条离线测试](docs/QUICKSTART.md#只跑离线用例)，看排名如何合并、重复段落怎样被剔除，以及同一页的表格和正文如何保留各自的引用。

## 工作台里的三件事

已有库请先[备份与升级](docs/WORKFLOWS.md#备份与升级)，核对 `0021_agent_checkpoints (head)`。新用户可跟着[项目操作示例](docs/WORKFLOWS.md#从一个项目开始)试用。

### 从新文件到问答

在对话首页点「新建项目」，浏览或粘贴完整文件夹路径，再点「打开文件夹」。已有目录原地打开，新路径自动创建，重复选择同一目录回到已有项目。打开「资料准备 → 仅盘点」先看文件清单。「开始准备」可以同步、解析、归类并建立索引。**新项目默认不移动原件。** 想归类时先开启项目移动权限，再勾选按内容分类。 在逐项报告里分别核对已解析、已归位、本地可搜和向量就绪。单份文件也能从「资料库 → 更多操作 → 资料准备与索引」处理。

项目对话默认查当前项目，打开资料后右栏可跟随阅读或固定选区。引用绑定文件、修订、解析视图和页码或行号。原件受控移动后仍能按权限回读旧引用。详见[工作台操作](web/README.md)和[固定引用](backend/README.md#固定引用的位置规则)。

### 生成笔记与接续修改

授权后选一份已解析的 PDF，发送 **生成笔记**，在底栏核对预览与保存路径。刷新后从「任务记录」查看原任务。等到「笔记已保存」，检查是否有待补正文。要改一节，可在同一对话发送 **第二节改短**，核对差异后确认写入新版。

也可从「项目文件」勾选多份 PDF，逐份核对后批量提交。打开「图谱」能从共享主题找到相关笔记和原文。一个主题至少要有两份内容不同的可见原件支持。同一 PDF 的多篇笔记只算一份。查看项目图谱无需共享资料。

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
    API --> Agent["LangGraph 运行时 · 范围、权限与回执"]
    Agent <-->|复合任务进度与人工确认| CP["LangGraph 检查点 · PostgreSQL"]
    Agent -->|可用工具与观察结果| Decide["模型选择下一步"]
    Decide -->|下一动作、澄清或结束| Agent
    Host["外部 Agent"] --> MCP["MCP Server · 客户端授权"]
    MCP --> RAG["共享检索服务 · Fast / Enhanced"]
    Agent --> QA["问答与引用核验"]
    QA --> RAG
    Agent -->|预览并由本人确认| Job["PDF 笔记生成任务"]
    API --> Job
    Agent --> Edit["笔记提案与确认"]
    Job --> Save["保存与版本回执"]
    Edit --> Save
    Save -->|核对原任务和修订| Agent
    Agent --> Move["分类复核与文件移动"]
    MCP -->|可选项目委托| Move
    MCP -->|可选宿主写作与发布| Save
    RAG --> Store["本地文件与快照 · PostgreSQL + pgvector"]
    Move --> Store
    Save --> Store
```

- [统一对话入口](backend/src/noodlekb/workbench_agent.py)在同一线程内调度[问答](backend/src/noodlekb/workbench_chat_graph.py)、[小节修改](backend/src/noodlekb/workbench_chat_edit.py)和[原件整理](backend/src/noodlekb/organization_graph.py)。本人启用模型时，[主循环](backend/src/noodlekb/workbench_agent_loop.py)根据当前目标、限定历史和工具结果逐步选择动作。权限、版本、写入和恢复由业务服务核对。可跟读[同一句话遇到不同笔记数量时的测试](backend/tests/test_model_loop_pg.py)。
- [跨轮任务](backend/src/noodlekb/workbench_agent_tasks.py)支持「有正式笔记就改短第二节，否则准备生成」和「生成笔记，保存后再改短第二节」。后一种请求只跟随这次生成的正式回执。在已授权的活动对话中可以自动出差异，确认后才保存修改。[操作与恢复](web/README.md#使用右栏资料助手)
- [笔记生成](backend/src/noodlekb/generation.py)有独立的任务号和固定阶段，包括图文取证、规划、分节起草、审阅与保存。任务受理、候选完成和正式保存分别记录。可查看[写入后丢失任务回执的恢复用例](backend/tests/test_note_generation.py)。
- Web 和外部宿主复用[检索服务](backend/src/noodlekb/rag_search.py)。启用模型后，工作台对话默认「自动 · 模型选择」。模型可直接选 Enhanced，也可在 Fast 正常返回空结果时改用一次 Enhanced。固定档位或服务故障不会自动切换。MCP 默认 Fast，只接受以下两档。

| 原文取证 | 召回、排序与筛选 | 返回结果的含义 |
| --- | --- | --- |
| Fast | 原问题向量 Top 5，校验来源、严格分数过滤、同页重复文本去重。MCP 默认阈值 0.60 | 最多 5 段。命中表示通过粗筛，取证阶段不调用生成模型 |
| Enhanced | 最多 3 个子问，双语 BM25 与向量各取 20，按名次融合后取 20，去重、重排取 5，再逐问选证 | 最多 15 段，保留子问关联。支持程度由模型判断，可能误判 |

工作台里的「本轮执行记录」分开显示检索结果、引用来源和任务进度。自动模式遇到 Enhanced 部分命中时，模型可选一个证据不足的子问，在同一授权范围内用本地关键词补读一次，再统一回答。手选档位、G2 和 MCP 不执行这次补读。参见[同档位前后对照和边界](docs/TECHNICAL-SELECTION.md#工作台工具反馈与循环结束)。

### MCP 怎样使用

在本人工作台打开 **外部授权 → 新建客户端**，为每个宿主单独选择操作和资料。在「目录限制」中可以只允许指定目录、排除私人子目录。审批、撤权和最近调用记录都在同一入口。升级至迁移 0019 后，旧 HTTP 凭证不能再用于 MCP，请按[客户端接入步骤](backend/README.md#配置mcp客户端)重新配置专用令牌。

外部宿主自行维护对话并组织答案。原文检索使用 `NoodleKB_Search`。有来源笔记授权时使用 `target="notes"`，不要带 `preset`。宿主还可以按授权归类资料、利用自己的模型看图写作、提交一处笔记改稿供本人确认。

```json
{"query":"移动文件会自动共享吗？","prefix":"sources","preset":"enhanced"}
```

这个例子需要客户端获准使用 Enhanced。返回的 `source_path` 指向当前文件，`source_ref` 固定引用版本和位置。精确历史回读通过内部服务或受限 HTTP 完成。另行委托后，宿主可用 [ManageFiles](backend/README.md#可选的项目内文件整理) 在指定项目内归类，或用自己的模型看图、写稿并[申请发布新笔记](docs/WORKFLOWS.md#从外部宿主回到原文)。

## 证据与限制

[Agent 任务评测](evals/agent/README.md)分别检查指令约束、实际文件变更和最终内容。仓库提供 14 类任务和[工作台对照题本](evals/agent/paired-v1/README.md)，后者覆盖跨文档比较、隔轮指代、受控写入和中断恢复。可从公开样例复核评分条件，真实模型结果会随服务和输入变化。

| 已做的对照或验收 | 观察到的结果 | 适用范围 |
| --- | --- | --- |
| [24 条新表达的选路对照](evals/agent/ROUTES.md) | 混合选路与模型主循环分别选对 16、21 条，选路总 token 为 2,171、11,859 | 固定初态、真实模型，统计首个目标动作。每组一次，未独立人审，完整任务另验 |
| 136 道中文可答题，同一双语混合候选池直接取前五与重排后取前五 | 必要事实宏平均 Recall@5 从 86.27% 到 89.09%，前五找齐从 111 题到 114 题 | 评估检索阶段，参考事实由 AI 拟定，未测最终回答准确率 |
| 一份课件，8 道可答题，比较重排前是否去重 | 重排输入从 260 段到 237 段，找齐事实从 6 题到 7 题 | 单样本，无法证明普遍提速 |
| 16 份 PDF 隔离副本，复用冻结解析 | 13 份归位且旧引用均可读，3 份留在原处 | 记录自动执行覆盖。分类参考未经人审 |

查看[技术选型与验证记录](docs/TECHNICAL-SELECTION.md)和[评测方法](evals/README.md)。上表为分阶段实验记录，公开样例可以验证机制。私人语料和逐题轨迹不随仓库分发。CI 覆盖文档、演示初始化、部分离线测试和前端构建。真实模型、PostgreSQL 集成与 Windows 文件操作需独立验收。

**当前边界**　独立工作台已用自编 6 页小册实测真实解析、两档问答和两章生成。第二章草稿受阻后，在同一任务中单独重做并保存。独立笔记、来源目录、共享导航、固定版本链接和 Codex 检索撤权也已验证。真实长书质量、三种桌面宿主的完整对照和正式发行仍待验证。详见[实测记录](docs/TECHNICAL-SELECTION.md)。

## English overview

NoodleKB is a local-first workspace for PDF and Markdown. Organize files with a reviewable agent, open citations at the original revision, and turn a lecture into editable notes. The [Windows demo](docs/QUICKSTART.md) starts with a public Markdown sample and local search. PDF parsing, embeddings, reranking and generation require separately configured services and permissions.

## 文档与参与

[后端与 API](backend/README.md) · [前端工作台](web/README.md) · [贡献指南](CONTRIBUTING.md) · [变更记录](CHANGELOG.md) · [安全与数据边界](SECURITY.md) · [开源与发布](docs/OPEN_SOURCE_AND_RELEASE.md) · [第三方来源](THIRD_PARTY_NOTICES.md) · [旧工程参考](docs/LEGACY_REFERENCES.md) · [AGPL-3.0](LICENSE)
