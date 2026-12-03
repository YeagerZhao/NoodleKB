# NoodleKB 后端：资料接入、受限回读与词法搜索

Markdown 支持历史版本和解析视图回读。单份 PDF 可登记为持久任务，待授权后交由 MinerU 解析，结果支持按物理页回读。真实服务验收和当前环境限制见 [PDF 实施报告](../docs/blueprint/execution/step-03-g1-pdf/REPORT.md)。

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
| MINERU_API_TOKEN | 选填，写入仓库根忽略的 .env.local，仅用于请求 MinerU；无凭证时可登记任务，任务留在 QUEUED |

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

迁移按版本创建和更新表结构。0001 创建四张资料业务表，0002 扩展文件类型及解析产物引用，并新增 pdf_parse_jobs 记录后台任务。旧 Markdown 记录获得 MARKDOWN 类型默认值，仍可按原来编号回读。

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

除健康检查外，都需要 Authorization: Bearer 凭证；读取和搜索可用独立客户端凭证，同步、解析授权及建立索引等管理操作需要本人凭证。请在本机工具中设置请求头，不把真实凭证粘进公开文档或日志。

同步没有改变的内容应复用当前版本；修改正文后保留旧内容，按旧 revision_id 仍能读回。单份接口处理明确路径，也可用本人专用目录同步扫描受管范围，不扫描整台电脑。记录下来的版本表示本次已经读取的内容，不保证尚未同步的外部修改已经被发现。

revision_id 固定内容版本，view_id 固定当时的解析结构。只传 view_id 时同时读取它绑定的源版本；同时传两者必须匹配，也必须属于请求的文件。未知或不匹配视图返回404；空版本或空视图参数返回422，不能把空串当成省略。

没有指定视图时，先选择该修订的当前解析规则；若只有一份旧规则结果，也兼容回读。存在多份旧结果且没有当前规则时返回409，要求明确选择。新解析规则不会覆盖旧视图，历史引用应保存并传入 view_id，以免标题结构随规则升级改变。

本轮不批量重解析。更新代码后，已有资料仍可读；下次显式同步才按新规则生成需要的新视图。若已有双视图，不要直接退回早期只允许单视图的读取代码，应保留兼容读取逻辑再评估回退。

## 5. 开发检查与限制

从 backend 目录启动云解析消费者时，在上述 Uvicorn 命令里同时加载两个环境文件：

~~~powershell
uv run --locked --env-file ../.env --env-file ../.env.local uvicorn noodlekb.api:create_app --factory --host 127.0.0.1 --port 8765
~~~

已有本地依赖环境可用 .local/tools 中的 uv，沿用上文的 --cache-dir 和 --no-sync。凭证修改后重新启动后端，启动时才读取凭证。

| PDF 操作 | 请求与结果 |
| --- | --- |
| POST /v1/sync-pdf | 提交相对路径和可选 allow_cloud，默认 false；202 返回 job_id、file_id 和 revision_id |
| GET /v1/pdf-jobs/{job_id} | 查看状态、许可、错误码、页数及已发布的 view_id |
| PUT /v1/pdf-jobs/{job_id}/permission | 传 allow_cloud 为 true 或 false，授权或暂停后续外发 |
| POST /v1/pdf-jobs/{job_id}/retry | 已授权任务可重试上传前的认证拒绝，或以同一批次恢复失败下载。兼容持有批次号的旧版 MINERU_REJECTED 和 MINERU_RESULT_LIMIT 记录 |
| GET /v1/files/{file_id}/read | PDF 可用 view_id 和 page，例如指定视图的物理第 2 页。返回该页的文字块与 visuals 图片引用 |
| POST /v1/files/{file_id}/pdf-images | 本人提供 view_id 和 visual_id，取并保存一张裁图，响应为图片字节。已有裁图从本地回读 |

放入资料目录的一份自建 PDF 可先用 {"relative_path":"guide.pdf"} 登记。确认可发送后，再用任务授权接口传 {"allow_cloud":true}，也可在首次登记时明确授权。重复登记复用任务，权限由独立接口修改。每次出站前检查授权，撤权无法撤回已发请求，也不会删除远端已有数据。

物理页从 1 开始，来自已保存的解析块。PDF 使用 page，Markdown 使用行号。图像的 bbox_candidate 是仍待核验的候选坐标，以物理页为阅读依据。原件上限为 50 MiB、600 页，解析服务的账户限制按实际响应处理。

读取 MinerU 结果时优先使用 HTTP Range 取得 V1 清单，兼容不支持 Range 的结果服务。裁图仅在明确请求时下载，单张上限 8 MiB。没有裁图或远端结果无法取回时，可以根据图片引用打开本地原件的对应页。按需下载与回读验证见 [第二轮 PDF 实施报告](../docs/blueprint/execution/step-03-g1-pdf/REPORT-02.md)。

~~~powershell
uv run --locked --env-file ../.env pytest
~~~

数据库集成测试需要 NOODLE_TEST_DATABASE_URL，指向允许创建临时测试结构的开发或测试库，不能指向正式用户库。未配置时会跳过这些测试；“跳过”不等于通过。本轮实际跑了哪些检查、是否通过，查看本轮 REPORT，本文不预写成绩。

当前资料接口只供本人凭证访问，默认 PRIVATE。本地 HTTP 端口监听 127.0.0.1。

## 6. 手动同步整个资料目录

本机服务启动后，用本人凭证向 `POST /v1/folder-sync` 发起无请求体的调用。扫描范围来自 `NOODLE_KNOWLEDGE_ROOT`。它会登记 Markdown 和 PDF，跳过内部目录、配置的数据目录和链接。该入口和单文件同步共用保存版本的逻辑。

结果中的 `files` 给出相对路径、文件和修订编号及 `outcome`。新文件为 `created`，同一文件的新修订为 `updated`，版本复用为 `unchanged`。PDF 另有任务编号，新版本需要独立授权。

`unsupported_file_count` 只统计发现的不支持格式的普通文件。部分目录或文件处理失败时，`status` 为 `partial`，逐项原因在 `errors`。明确的移动和撤回分别见 `moves` 和 `withdrawn`，需要等完整扫描再确认的路径见 `pending_paths`。

撤回后，资料退出默认列表。本人可指定历史修订或视图回读本地快照。已登记的文件变得不可读时，列表显示 `OBSERVATION_FAILED`。重新同步成功后清除错误。

从旧版升级时，先停服务，用原有资料根和快照目录配置运行迁移，再启动后台。一个 PostgreSQL 资料库绑定一对目录。若要使用另一套目录，使用另一套数据库配置。移动、撤回和任务授权验收见 [G1 收尾报告](../docs/blueprint/execution/step-05-g1-file-lifecycle/REPORT.md)。

## 7. 只读客户端和 MCP

本轮数据库版本为 `0004_read_clients`。沿用原启动命令，MCP 地址为 `http://127.0.0.1:8765/mcp/`。客户端和本人使用各自的 Bearer 凭证，客户端仅能列出和读取明确获授权的资料，管理操作需本人凭证。

| 本人管理接口 | 请求 |
| --- | --- |
| POST /v1/clients | 提交 client_id，返回客户端凭证一次。服务只保存摘要 |
| PUT /v1/clients/{client_id}/grants | 提交 file_id、revision_id、view_id 及 allowed，授予或撤销该组合的读取权 |
| PUT /v1/clients/{client_id}/enabled | 提交 enabled，可整体停用客户端 |

创建凭证后保存在本地私密配置或进程环境。首次授权前在原目录成功同步，以确认文件身份。授权具体修订不会自动开放未来修订或其他视图。已有文件移动后旧授权继续指向原 ID，旧路径上的新文件不继承。

HTTP `GET /v1/files` 和 MCP `list_files` 支持 prefix、limit、offset，先范围过滤再分页。HTTP `GET /v1/files/{file_id}/read` 和 MCP `read` 接受相同的修订、视图及页/行范围。OWNER 的历史回读与客户端的历史回读都核对版本归属，客户端另行核对精确授权。

公开或合成样例的联通方法与实际宿主验证范围见 [G2 第一轮报告](../docs/blueprint/execution/g2-retrieval-and-reading/ROUND-01-REPORT.md)。本轮没有在用户的宿主全局配置中保存客户端凭证。


## G2 第二轮：建立词法索引并搜索

已实现固定位置切片与PostgreSQL词法搜索。资料同步/解析成功后，由本人显式调用建索引；搜索不会自动写库或调用模型。依赖新增锁定的jieba0.42.1用于本地中文分词，排序为ts_rank_cd，不是BM25。

| 入口 | 使用方式 |
| --- | --- |
| POST /v1/index | 本人凭证，JSON为 `{}` 或 `{"prefix":"courses"}`；返回建立、复用、跳过及错误情况 |
| GET /v1/search | 独立客户端或本人凭证；query必填，prefix/kind可选，top_k为1～20，query最多512字符；kind仅MARKDOWN/PDF |
| MCP search | 与HTTP相同参数及授权规则，返回matches，每项含固定身份、正文、locator和read_args |

收到命中后，将read_args传给原read工具即可核对来源。指定修订和视图不能省略成当前版本。字符区间定义见 [本轮报告](../docs/blueprint/execution/g2-retrieval-and-reading/ROUND-02-REPORT.md)。默认搜索排除旧索引、撤回及观测失败资料；当前版本待索引时先建索引，旧版仍可显式历史回读。

当前只检索已摄入的SOURCE，不承诺尚未实现的NOTE元数据过滤或生成回答。用锁文件安装并执行 `alembic upgrade head` 后再启动；新迁移是0005_lexical_search。开发库升级前保留备份，本轮已做实际还原验证，不能删除数据卷代替迁移。

[公开诊断集](../evals/fixtures/g2-lexical/README.md)、[逐题结果](../evals/results/g2-lexical-v1.json)和 [评测脚本](../scripts/evaluate_lexical.py)用于复现基线。脚本仅接受本地测试库，并隔离临时schema；测试URL与本人凭证不入仓。完整RAG及重排实验安排见 [评测约定](../docs/blueprint/execution/g2-retrieval-and-reading/EVALUATION.md)。

## G2 第二轮修补说明

默认启动应用会给Uvicorn访问日志安装查询串过滤器，保留方法、路径和状态，不记录搜索词或目录参数。自定义反向代理及其他日志需要各自配置；`Cache-Control: no-store`只管响应缓存。

search无命中仍成功返回空结果；可见证据缺失/损坏返回 `EVIDENCE_UNAVAILABLE`（503），片段与原文不一致返回 `INDEX_EVIDENCE_MISMATCH`（409）。撤权及失效资料仍先剔除。索引构建后移出请求目录返回 `INDEX_SCOPE_CHANGED`，原有效索引不被本次操作覆盖。

测试与公开评测共用 `checked_test_database`：只接受明确的本地测试库、`postgresql+psycopg`及无查询参数的URL，数据库名中test须为独立名称段，如 `noodlekb_test`。显式固定地址、端口及UUID测试schema；冲突的PGHOSTADDR/PGPORT和启用的PGSERVICE/PGOPTIONS在创建引擎前拒绝。迁移与HTTP测试额外连接复用同一校验配置，不再靠全局PGOPTIONS切换。运行前自行准备独立测试库，不能用日常开发库代替。

切片配置已升为v2，更新后本人显式调用现有建索引接口，才会把旧配置重建为当前可搜版本；不重解析或改写历史原文。详见 [修补报告](../docs/blueprint/execution/g2-retrieval-and-reading/ROUND-02-REPORT-02.md)。
