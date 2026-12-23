# 工作台模块与数据流

[使用说明](README.md)介绍操作步骤，[设计约定](DESIGN.md)说明布局和交互。下表按用户动作列出 `src/` 下的代码入口。

| 用户动作 | 入口 | 数据与边界 |
| --- | --- | --- |
| 登录、选择项目、返回资料库 | [main.tsx](src/main.tsx)、[ProjectSpace.tsx](src/ProjectSpace.tsx)、[projectService.ts](src/projectService.ts) | 读取会话与项目列表。切换项目时重新挂载工作区，避免沿用上一项目的选区、对话和生成回执 |
| 打开资料、准备索引 | [LibraryHome.tsx](src/LibraryHome.tsx)、[Preparation.tsx](src/Preparation.tsx) | 文件树和列表共用已加载的资料。选定原文后可检查解析、关键词与向量索引状态 |
| 管理项目文件 | [ProjectFiles.tsx](src/ProjectFiles.tsx)、[ProjectRuns.tsx](src/ProjectRuns.tsx) | 添加、确认移出、恢复和资料准备分别读取服务端结果。移出前展示关联笔记的影响 |
| 问答、追问、修改笔记 | [AgentChat.tsx](src/AgentChat.tsx)、[chatRuntime.ts](src/chatRuntime.ts)、[workbenchChatTransport.ts](src/workbenchChatTransport.ts) | 对话首页与阅读右栏共用组件。按轮次订阅阶段事件，断线后凭游标和回执恢复。小节修改先显示差异，确认后读取保存版本 |
| 直接搜索 | [Discovery.tsx](src/Discovery.tsx)、[discoveryTransport.ts](src/discoveryTransport.ts) | `Ctrl+K` 单独打开搜索框，查原文或已保存笔记。调用 `/v1/workbench/search`，不创建对话轮次 |
| 核对整理计划和外部任务 | [OrganizationPanel.tsx](src/OrganizationPanel.tsx)、[organization.ts](src/organization.ts)、[HostActivity.tsx](src/HostActivity.tsx) | 整理按计划与逐项回执展示。外部客户端的归位、候选和发布记录在「外部任务」中核对 |
| 生成和打开笔记 | [GenerateBar.tsx](src/GenerateBar.tsx)、[generationActions.ts](src/generationActions.ts)、[BatchGeneration.tsx](src/BatchGeneration.tsx) | 底栏显示单任务阶段、耗时和恢复操作。项目批量生成逐份核对与提交，分别显示保存结果和正文缺口 |
| 浏览关联 | [KnowledgeMap.tsx](src/KnowledgeMap.tsx)、[ProjectGraph.tsx](src/ProjectGraph.tsx)、[SpatialGraph.tsx](src/SpatialGraph.tsx) | 资料库知识导航和项目图谱共用来源定位。项目列表和三维视图使用同一组关系，切换视图不重新提取主题 |

## 从一条引用跟到原文

1. 在 [AgentChat.tsx](src/AgentChat.tsx) 的 `Reply` 查看段落中的证据编号。搜索结果也沿用 [discoveryTransport.ts](src/discoveryTransport.ts) 定义的 `Evidence`。
2. [main.tsx](src/main.tsx) 的 `openEvidence` 把文件、修订、解析视图和页码或行范围传给阅读器。若包含笔记及其修订，优先打开指定版本。
3. [Reader.tsx](src/Reader.tsx) 统一处理笔记、原文与对照模式。[ArticlePane.tsx](src/ArticlePane.tsx) 负责 Markdown 和章节定位，[PdfPane.tsx](src/PdfPane.tsx) 通过 [pdfBytes.ts](src/pdfBytes.ts) 读取并校验 PDF 字节。只有映射明确时才同步滚动。
4. 引用无法回读时显示错误。权限与版本是否仍然有效由后端核验，共用的同源请求和错误处理见 [api.ts](src/api.ts)。
