# NoodleKB 的 MCP 选型与验证边界

日期：2026-12-03。调研档位：standard。范围：核对当前蓝图、G0 记录、G2 第一轮实测，以及官方协议和宿主资料。本轮只形成选型说明，没有新增产品能力或重跑宿主验收。

## 结论

MCP 已在 ADR-11 中确定为外部 Agent 的主要工具接口；当前实现采用本机 Streamable HTTP。选择依据足以支持 MVP 继续实施，尚不足以宣称三个宿主已完成端到端知识协作。

共享能力来自同一个知识服务、数据库、资料身份、修订与权限检查。MCP 统一工具发现和调用方式；各宿主继续自行规划，聊天记录各自管理。

## 仓内证据

| 文档或代码 | 已确定的内容 | 证据边界 |
| --- | --- | --- |
| [ADR-11](../blueprint/05-key-design-decisions.md#adr-11mcp-主接口与统一领域执行) | MCP 是主要外部接口，CLI 承担必要维护；必要的 DSH HTTP Provider 或 stdio 代理调用同一服务 | 是设计取舍，不代表所有宿主通过验收 |
| [架构文档](../blueprint/02-opensource-benchmark-and-architecture.md) | Web、内置 Agent、MCP 共用领域服务；外部保存 Markdown 无需理解内部原子清单 | 文件放置、笔记保存及交接仍在后续阶段 |
| [G0 接入条件](../blueprint/execution/step-01-g0/CLIENTS-AND-ENVIRONMENT.md) | 核对本机命令、DSH 包实现、官方宿主文档 | 是当时基线，不能替代 G2 的实测 |
| [G2 第一轮报告](../blueprint/execution/g2-retrieval-and-reading/ROUND-01-REPORT.md) | 已有精确修订授权、撤权、列表和回读；48 项相关测试通过 | 宿主、协议客户端和模型任务的证据分别记录 |
| [MCP 入口](../../backend/src/noodlekb/mcp_server.py) | 官方 Python SDK，当前只注册 list_files 和 read，使用无状态 HTTP 与 JSON 响应 | search、place_file、save_note、status 尚未开放 |

## 为什么适合这个项目

用户希望 Codex、Antigravity 和 DeepSeek Harness 自行决定怎么完成任务，同时复用一套持续积累的资料。用一组职责明确的知识库工具开放能力，比为每个宿主复制检索、解析及写入逻辑更容易维护。工具参数约定包括资料 ID、实际修订、解析视图和操作范围，宿主无需了解底层 SQL 或内部原子生成格式。

MCP 与普通 HTTP 并非互斥选项。现在 MCP 本身就通过 HTTP 传输，Web 的应用接口和 MCP 适配层均调用同一服务。协议 SDK 处理消息和工具发现；普通领域代码处理授权、文件身份与历史回读。

| 方案 | 适合的用途 | 本项目取舍 |
| --- | --- | --- |
| CLI 加结构化输出 | 人工维护、自动化脚本、能够运行命令的 Agent | 完全可行；当前只做必要维护，避免同时维护完整的第二套外部工具表面 |
| 普通 HTTP API | Web、程序集成、自定义插件 | 继续作为应用接口；自定义 Agent 集成需要另行约定工具描述及装配 |
| MCP | 具备 MCP 客户端的多个宿主发现并调用工具 | 作为主要 Agent 入口；仍需验证实际版本、传输和凭证配置 |

这是按当前目标作出的工程判断，没有测出 MCP 比 CLI 更快、更省 Token 或检索更准。CLI 也能调用同一服务并复用权限和版本规则。

## 为什么优先 Streamable HTTP

一个本机常驻后端处理多个客户端，各自携带独立凭证，有利于保持一套索引、任务和写入协调。stdio 通常由宿主启动子进程；若某个宿主必须使用它，可让子进程仅转发到同一后端，避免重复启动完整知识服务。

当前 JSON 响应属于 Streamable HTTP 的允许用法，无需为了名称而增加 SSE。MCP 的传输和未来 Web 问答的进度事件是不同用途。

## 官方资料补查

以下资料在 2026-12-03 查阅。协议引用使用明确版本；在线宿主文档和主分支源码可能继续更新，不能当成本机安装版本的验收。

| 一手来源 | 可以支持的结论 |
| --- | --- |
| [MCP 架构](https://modelcontextprotocol.io/docs/learn/architecture)、[工具规范](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) | 客户端与服务端分工；工具发现、参数 Schema 和结构化结果；协议不规定宿主如何规划任务 |
| [传输规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) | stdio 与 Streamable HTTP；后者可由独立进程处理多客户端，允许 JSON 响应；本机监听、Origin 和认证要求 |
| [Codex MCP 文档](https://developers.openai.com/codex/mcp/) | 官方说明支持 stdio、Streamable HTTP、Bearer 凭证及自定义 HTTP 头 |
| [Antigravity MCP 文档](https://antigravity.google/docs/mcp) | 官方说明支持本地进程、Streamable HTTP、自定义认证头；文档能力不代表本机连接通过 |
| [DSH 官方 transport 源码](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/src/transport.ts)、[插件包说明](https://github.com/deepseek-ai/deepseek-harness/tree/master/packages/mcp/mcp-client) | stdio 和 streamable-http 分支，自定义 headers 传入 HTTP 请求；主分支不等于本机旧包 |
| [HomeKB 架构](https://github.com/do-md/homekb/blob/main/docs/ARCHITECTURE.md) | 学习一个引擎供不同入口使用，远程 relay 和配对服务不纳入本项目 MVP |
| [QMD README](https://github.com/tobi/qmd#MCP-Server) | CLI 与 MCP 可以并存，提供查询和回读工具，并支持常驻 HTTP；这是实践参照，不是两种接口的性能对照实验 |

## 当前真实验证到哪里

| 接入对象 | 已有证据 | 仍缺什么 |
| --- | --- | --- |
| 官方 Python MCP 客户端 | 初始化、发现、授权回读、未授权拒绝 | 不能代替桌面宿主体验 |
| Codex app-server | 临时配置和会话中真实列工具、列资料、固定修订与视图回读及越权拒绝；正文指纹一致 | 尚未验证模型自主选择工具或跨宿主交接；报告记录的是配套 CLI 版本 |
| DSH 0.1.1-rc.2 桥接库 | 已发现 list_files/read | 完整宿主读取及拒绝、正常退出；已有 Windows libuv 退出断言待定位 |
| Antigravity | 官方连接能力和本机进程存在 | 本机版本、实际配置、工具发现、授权回读及拒绝 |
| 三宿主交接 | 蓝图已规定 A 保存、B 检索、C 固定回读 | 等笔记保存和搜索实现后真实验收 |

G0 和部分架构文字仍保留早期“候选”“未接通”的状态。当前以 G2 第一轮报告为实测依据，按现有五轮计划补验即可，本轮没有改写历史记录。

## 还需要明确的工程边界

1. 当前认证是本机预配置 Bearer 凭证，数据库保存摘要并在服务层检查精确授权。尚未实现完整 OAuth 发现及授权流程，不能宣称所有只支持 OAuth 流程的客户端均能直接使用。[MCP 授权规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)
2. MCP 传输中的客户端凭证不代替业务范围检查。只知道资料 ID 不应获得权限，后续搜索、写笔记和后台任务都应复用领域校验。
3. 模型或宿主可能重试工具调用。后续写操作仍需稳定操作身份、基础修订校验和恢复对账；协议本身不保证业务只执行一次。
4. 撤权限制后续服务访问，无法抹掉外部宿主已经取得的内容。以同一操作系统用户身份直接读盘的程序也不受应用接口权限约束。
5. 当前目标是多个 Agent 复用知识库。不交付跨宿主任务调度、聊天上下文同步或 Agent 相互分工协议。
6. 当前 SDK 固定为 mcp 1.30.0。新宿主和规范更新时应按实际协商版本及最小工具契约验证，不因在线文档变化就自动扩大首版实现。

## 最小补验与后续节奏

- 按原 G2 计划，对 Antigravity 和 DSH 各使用一个独立凭证、同一公开样例，记录版本、工具发现、固定回读、拒绝访问及正常退出。只有实际连接受阻，才增加薄代理或适配。
- search 交付后验证范围过滤与 read 一致，并从命中项按固定修订读取同一证据。
- G3 写能力就绪后，用两个宿主从同一基础修订修改笔记，确认后提交者被提示版本冲突，重试不重复生效。
- G4 按蓝图完成 A 保存、B 检索、C 回读同一修订；记录模型参与的真实使用流程。权限不同的客户端不要求返回相同结果，跨客户端更新以索引完成为可检索边界。
- 开源说明明确本机连接、配置方式和已验收宿主版本。远程网络、完整 OAuth 和更多协议组合按真实需求再决定。

无需为本次说明重新运行已有 48 项测试或启动桌面宿主。最小下一步仍是原 G2 后续轮次，MCP 的未验部分随对应能力补齐。
