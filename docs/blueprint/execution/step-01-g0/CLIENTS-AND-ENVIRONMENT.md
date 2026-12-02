# G0：三个 Agent 怎样接入，先用什么环境

核对日期：2026-12-02。本轮只查看程序版本、命令帮助、公开文档和旧项目已安装包，不读取密钥或个人配置，不安装软件、启动服务或修改客户端设置。

## 1. 三个接入对象

MCP 可以理解为 Agent 调用知识库工具的一套共同连接方式。它不存资料，也不会自动同步各软件的聊天；资料仍由同一个 NoodleKB 后端管理。

| 对象 | 实际核对到什么 | 后续还要验证什么 |
| --- | --- | --- |
| Codex | 本机命令为 codex-cli 0.171.0-alpha.13.2；mcp add 帮助同时提供本地进程和 Streamable HTTP 连接 | 这是 CLI 版本，不等于桌面应用版本；G2 用用户实际桌面环境调用只读工具 |
| Antigravity | 本机有运行进程；可执行元信息和程序旁的版本文件未取得可确认的产品版本。官方文档支持本地进程和 Streamable HTTP | 记录产品版本后，在实际界面配置并验证连接；版本未知不冒称兼容测试通过 |
| DeepSeek Harness | 旧项目已安装 @deepseek-ai/dsh、dsh-mcp-client，均为 0.1.1-rc.2；客户端实现确有 stdio 和 streamable-http 两条分支 | 这是旧项目的包版本，不代表已接入 NoodleKB；G2 验证插件装配、工具发现和身份限制 |

Codex 依据是本机 codex --version、codex mcp --help、codex mcp add --help；[官方 MCP 说明](https://developers.openai.com/codex/mcp)用于核对连接类型。[Antigravity 官方说明](https://antigravity.google/docs/mcp)说明当前客户端连接方式，不能代替本机联通测试。

DSH 的本地证据是旧项目 node_modules/@deepseek-ai/dsh-mcp-client/lib/index.js 第40～47行的两条连接分支，以及相关 package.json。旧 src/http-provider.ts 则使用自定义 HTTP Provider；它与 MCP 不是同一个协议，不能把旧插件接通过程当作新 MCP 已完成。[DSH 官方仓库](https://github.com/deepseek-ai/deepseek-harness)

## 2. 首个连接候选

建议先验证三个 Agent 都通过本机 Streamable HTTP 连接同一个 NoodleKB 服务：可理解为访问同一个工具地址，各用自己的凭证。这样不会因启动三个 Agent 而复制三套索引和后台任务。

这是共同候选，不是已经冻结的可用结果。G2 先让三者分别调用列表、搜索或回读，确认识别工具和拒绝无权请求；G4 再做 A 保存、B/C 回读同一修订。若某个实际版本有阻碍，先定位再决定是否采用薄的本地代理，不同时建设两套完整连接产品。

## 3. 当前环境与首验建议

已取得默认 Python 3.10.19、Node.js 24.18.0、Git 2.42.0.windows.1、Docker CLI 29.9.3。psql 不在 PATH；这只能说明当前命令搜索路径找不到它，不能据此断言数据库没安装。Docker 引擎、Compose 和 pgvector 尚未启动验证。

G1 优先验证一条路径：Windows 上运行后端，数据库通过 Docker 运行 PostgreSQL/pgvector。这样文件读写先按实际 Windows 行为验证，数据库安装方式保持集中。若 Docker 引擎不可用，在 G1 先解决安装路径，不预建第二数据库后端。后端 Python 版本及独立开发环境在 G1 锁定；当前默认 Python 足够执行 G0 的资料与文档准备，不能据此宣称全部应用依赖兼容。

本轮完成的是接入条件核对，三个 Agent 尚未真正连接知识库，也没有调用模型或真实解析服务。
