# G1 首步后端：保存 Markdown 并读回指定版本

当前为本地开发版本。首步已有实际 HTTP 演示，本轮修补通过16项后端测试（含真实 PostgreSQL 与接口验证），详情见 [修补报告](../docs/blueprint/execution/step-02-g1/REPORT-02.md)。首步只做 Markdown 的文件编号、版本保存、标题/行位置及本人认证回读；PDF、后台解析任务、检索、Agent、Web 和 MCP 后续逐步实现。

## 1. 环境与配置

后端使用 Python 3.12+。uv 用来安装项目依赖；uv.lock 记录本轮解析出的具体版本，安装时使用锁文件。PostgreSQL 先采用本机缓存的 pgvector/pgvector:pg16；当前实际环境为16.13，vector 0.8.2 只是可用，首步不启用它。

先在仓库根目录把 .env.example 复制为 .env，在本机填好：

| 配置 | 作用 |
| --- | --- |
| NOODLE_DB_PASSWORD | 新项目开发数据库的密码；Compose 使用 |
| NOODLE_DATABASE_URL | 后端连接地址，用户名为 noodlekb、数据库为 noodlekb_dev；密码与上一项相同，默认本机端口15432 |
| NOODLE_OWNER_KEY | 本人调用接口的凭证，至少32个随机字符；不要给外部 Agent 当通用凭证 |
| NOODLE_KNOWLEDGE_ROOT | 允许读取的资料目录 |
| NOODLE_DATA_DIR | 内部快照目录，用来保留旧内容；不要与资料目录相同 |

模板不含可用密码。数据库密码与连接地址中的密码需要一致；若密码含有特殊 URL 字符，需先做 URL 编码。可以使用随机生成的字母、数字、连字符和下划线，减少手工配置出错。

模板里的路径相对于启动命令所在目录：以下后端命令均从 backend 运行，所以 ../knowledge 指向仓库根的 knowledge。用户资料仍建议放仓库外；根 knowledge 和 .env 已被忽略，不能强制提交。

Windows 路径包含空格时请加双引号，并使用正斜杠，例如 "D:/My Knowledge"；这样环境文件解析器不会把反斜杠误认为转义符。

## 2. 先启动独立的开发数据库

从仓库根目录运行：

~~~powershell
docker compose -f compose.g1.yml up -d db
~~~

Compose 只把数据库端口绑定到本机127.0.0.1:15432，使用独立数据库和数据卷，不连接旧项目数据库。数据库已有数据时，修改 .env 中的密码不会自动修改数据库内部密码；遇到连接失败先核对配置，不要删除数据卷来碰运气。

本次环境需要独立 Docker 配置和特定引擎地址的情况，在实施报告中记录；上面是常规 Docker Desktop 已可用时的开发命令。

## 3. 安装、迁移，再启动

从仓库根目录进入 backend 后运行：

~~~powershell
cd backend
uv sync --locked --group dev
uv run --locked --env-file ../.env alembic upgrade head
uv run --locked --env-file ../.env uvicorn noodlekb.api:create_app --factory --host 127.0.0.1 --port 8765
~~~

“迁移”是按版本建立数据库表。必须先执行它，应用启动不会偷偷建表。当前迁移只有 files、file_revisions、parsed_views、evidence_anchors 四张表，分别记录文件、内容版本、读取结构和出处位置。

上述是常规安装方式。本轮在线安装受网络影响未完整通过，实际采用锁定校验值的离线安装；当前本机独立环境已装好，临时 uv 工具保存在被忽略的 .local/tools 中。在 backend 可用以下命令复用已安装环境，不重新下载依赖：

~~~powershell
../.local/tools/uv.exe --cache-dir ../.local/uv-cache run --no-sync --env-file ../.env alembic upgrade head
../.local/tools/uv.exe --cache-dir ../.local/uv-cache run --no-sync --env-file ../.env uvicorn noodlekb.api:create_app --factory --host 127.0.0.1 --port 8765
~~~

这个本地工具不随开源仓库分发；其他维护者需要自行安装 uv。

资料目录需要事先存在，并放入一份 .md 文件。可以复制 G0 的公开 guide.md 到自己选定的资料目录；已有同名文件时不要覆盖它。

## 4. 接口怎样使用

| 接口 | 作用 |
| --- | --- |
| GET /health | 仅报告服务存活，不返回资料或路径 |
| POST /v1/sync-markdown | 提交 relative_path，例如 guide.md，记录这次读取的内容版本 |
| GET /v1/files | 查看已经记录的资料 |
| GET /v1/files/{file_id}/read | 回读选定资料；可带 revision_id、view_id、line_start 和 line_end |

除健康检查外，都需要 Authorization: Bearer 加本人凭证。请在本机工具中设置请求头，不把真实凭证粘进公开文档或日志。

同步没有改变的内容应复用当前版本；修改正文后保留旧内容，按旧 revision_id 仍能读回。接口目前只接受明确的一份 Markdown，不扫描整台电脑。记录下来的版本表示本次已经读取的内容，不保证尚未同步的外部修改已经被发现。

revision_id 固定内容版本，view_id 固定当时的解析结构。只传 view_id 时同时读取它绑定的源版本；同时传两者必须匹配，也必须属于请求的文件。未知或不匹配视图返回404；空版本或空视图参数返回422，不能把空串当成省略。

没有指定视图时，先选择该修订的当前解析规则；若只有一份旧规则结果，也兼容回读。存在多份旧结果且没有当前规则时返回409，要求明确选择。新解析规则不会覆盖旧视图，历史引用应保存并传入 view_id，以免标题结构随规则升级改变。

本轮不批量重解析。更新代码后，已有资料仍可读；下次显式同步才按新规则生成需要的新视图。若已有双视图，不要直接退回早期只允许单视图的读取代码，应保留兼容读取逻辑再评估回退。

## 5. 开发检查与限制

~~~powershell
uv run --locked --env-file ../.env pytest
~~~

数据库集成测试需要 NOODLE_TEST_DATABASE_URL，指向允许创建临时测试结构的开发或测试库，不能指向正式用户库。未配置时会跳过这些测试；“跳过”不等于通过。本轮实际跑了哪些检查、是否通过，查看本轮 REPORT，本文不预写成绩。

当前所有资料只供本人凭证访问，默认 PRIVATE；没有实现外部客户端分享规则、PDF 解析、向量检索或笔记生成。端口只监听本机也不能替代凭证；尚无多用户或面向公网的部署方案。
