# NoodleKB 后端：资料接入、受限回读与两档检索

Markdown 支持历史版本和解析视图回读。单份 PDF 可登记为持久任务，待授权后交由 MinerU 解析，结果支持按物理页回读。真实服务验收和当前环境限制见 [评测与验证范围](../evals/README.md)。

## 1. 环境与配置

后端使用 Python 3.12+。uv 用来安装项目依赖；uv.lock 记录本轮解析出的具体版本，安装时使用锁文件。PostgreSQL 使用 pgvector/pgvector:pg16 镜像；本机验收环境为 PostgreSQL 16.13、vector 0.8.2。G2 第三轮的 `0006_chunk_embeddings` 迁移启用 vector 扩展，保存1024维向量。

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

上述是常规安装方式。早期环境准备采用过锁定校验值的离线安装；第三轮已更新依赖锁和本机环境。临时 uv 工具保存在被忽略的 .local/tools 中。在 backend 可用以下命令复用已安装环境，不重新下载依赖：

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

读取 MinerU 结果时优先使用 HTTP Range 取得 V1 清单，兼容不支持 Range 的结果服务。裁图仅在明确请求时下载，单张上限 8 MiB。没有裁图或远端结果无法取回时，可以根据图片引用打开本地原件的对应页。按需下载与回读验证见 [评测与验证范围](../evals/README.md)。

~~~powershell
uv run --locked --env-file ../.env pytest
~~~

数据库集成测试需要 NOODLE_TEST_DATABASE_URL，指向独立且允许创建临时测试结构的本机测试库，数据库名须含独立 test 名称段，例如 noodlekb_test；不能使用日常开发资料库或正式用户库。未配置时会跳过这些测试；“跳过”不等于通过。本轮实际跑了哪些检查、是否通过，查看本轮 REPORT，本文不预写成绩。

资料默认 PRIVATE；本人可管理，独立客户端只能读取获授权的修订和解析视图。本地 HTTP 端口监听 127.0.0.1。

## 6. 手动同步整个资料目录

本机服务启动后，用本人凭证向 `POST /v1/folder-sync` 发起无请求体的调用。扫描范围来自 `NOODLE_KNOWLEDGE_ROOT`。它会登记 Markdown 和 PDF，跳过内部目录、配置的数据目录和链接。该入口和单文件同步共用保存版本的逻辑。

结果中的 `files` 给出相对路径、文件和修订编号及 `outcome`。新文件为 `created`，同一文件的新修订为 `updated`，版本复用为 `unchanged`。PDF 另有任务编号，新版本需要独立授权。

`unsupported_file_count` 只统计发现的不支持格式的普通文件。部分目录或文件处理失败时，`status` 为 `partial`，逐项原因在 `errors`。明确的移动和撤回分别见 `moves` 和 `withdrawn`，需要等完整扫描再确认的路径见 `pending_paths`。

撤回后，资料退出默认列表。本人可指定历史修订或视图回读本地快照。已登记的文件变得不可读时，列表显示 `OBSERVATION_FAILED`。重新同步成功后清除错误。

从旧版升级时，先停服务，用原有资料根和快照目录配置运行迁移，再启动后台。一个 PostgreSQL 资料库绑定一对目录。若要使用另一套目录，使用另一套数据库配置。移动、撤回和任务授权验收见 [评测与验证范围](../evals/README.md)。

## 7. 只读客户端和 MCP

客户端表由 `0004_read_clients` 引入；当前迁移版本为 `0006_chunk_embeddings`。沿用原启动命令，MCP 地址为 `http://127.0.0.1:8765/mcp/`。客户端和本人使用各自的 Bearer 凭证，客户端仅能列出和读取明确获授权的资料，管理操作需本人凭证。

| 本人管理接口 | 请求 |
| --- | --- |
| POST /v1/clients | 提交 client_id，返回客户端凭证一次。服务只保存摘要 |
| PUT /v1/clients/{client_id}/grants | 提交 file_id、revision_id、view_id 及 allowed，授予或撤销该组合的读取权 |
| PUT /v1/clients/{client_id}/enabled | 提交 enabled，可整体停用客户端 |

创建凭证后保存在本地私密配置或进程环境。首次授权前在原目录成功同步，以确认文件身份。授权具体修订不会自动开放未来修订或其他视图。已有文件移动后旧授权继续指向原 ID，旧路径上的新文件不继承。

HTTP `GET /v1/files` 保留 prefix、limit、offset 分页，`GET /v1/files/{file_id}/read` 保留修订、视图及页/行范围；目录浏览留给 HTTP/Web。MCP 的旧 read 改为 read_source，list_files、retrieve_context、ask_knowledge 不再注册。HTTP/SSE 和内部评测的问答能力继续保留，不以 G3 完成为撤销 MCP 注册的前置条件。后续拟复用生成核心建设共享有据问答；旧入口仅在新服务和调用方迁移验收后做薄适配或清理，不删除可复用的生成能力。OWNER 与客户端历史回读都核对版本归属，客户端另行核对精确授权。

阶段一两工具适配已通过30项契约测试、56项相关 PostgreSQL 测试；真实 Codex app-server（0.173.0-alpha.4.1）恰好发现 search/read_source，完成搜索、固定引用回读和未授权拒绝共3次调用，模型对话轮次0、云调用0。阶段二33项离线测试与2项新增 PostgreSQL 测试通过，缓存实验已完成；本轮候选均未满足零新增事实损失门槛，两档默认保持 off。宿主使用上述本地 MCP 地址、对应客户端 Bearer 凭证和 Streamable HTTP。先由本人建立索引，再发现以下两个工具；宿主凭证只存在本地私密配置。工具定义见 [MCP 入口](src/noodlekb/mcp_server.py)，实际宿主结果见 [评测说明](../evals/README.md)。

| MCP 工具 | 参数 | 成功结果 |
| --- | --- | --- |
| search | query 必填，1～512字符；prefix、preset 可选，preset 仅 fast/enhanced | `{"evidence":[{"text":"正文","source_name":"来源名","source_ref":"固定引用"}]}` |
| read_source | source_ref 必填，location 可选 | `{"text":"正文","source_name":"来源名","source_ref":"固定引用"}` |

仅非空时添加 `warnings`。模型不接收 request_id、answerability、used_preset、分数、重复 location 或原始 Top5；原始候选、排名和审计留在内部/HTTP评测。search 复用共享证据组装和权限复核，不生成答案；空证据不保证原文没有答案，服务错误和索引缺口仍明确报告。

`source_ref` 格式为 `noodlekb://sources/{file_id}/revisions/{revision_id}/views/{view_id}?page=8`，Markdown 改用 `?line_start=10&line_end=30`；三个身份均为 UUID。它固定原文修订及解析视图，只是定位，不是授权凭证。read_source 每次仍核验当前调用者权限。location 只允许 `{"page":8}` 或 `{"line_start":10,"line_end":30}`，行号从1开始、两端包含，位置必须与资料格式匹配。省略时沿用 ref 默认位置；ref 无位置则报错，不读取整本 PDF。显式覆盖位置后，返回 source_ref 对应实际回读范围。

模型侧不再提供 kind、mode、expansion、top_k 或 allow_*。MCP 原始候选上限固定5，证据另受服务预算控制，expansion 固定 none。两档检索算法保持不变；HTTP 的诊断与评测参数见后文。

### 配置 MCP 客户端的检索许可

在本地可信环境配置 `NOODLE_MCP_CLIENT_PROFILES`，JSON 键是已创建的 client_id；本人用 `$owner`。例如只允许本地检索：

~~~dotenv
NOODLE_MCP_CLIENT_PROFILES={"codex-reader":{"allowed_presets":["local_bm25"],"default_preset":"local_bm25"},"$owner":{"allowed_presets":["local_bm25"],"default_preset":"local_bm25"}}
~~~

allowed_presets 可包含 local_bm25、fast、enhanced；default_preset 必须在该列表中。未配置客户端（包括本人）默认 local_bm25；模型省略 preset 即使用连接默认，local_bm25 不作为模型可传的 preset。本人确认该客户端的外发范围后，才在可信配置中允许 fast/enhanced 并按需调整默认档位。配置变更需重启服务。

可信 profile 允许、原有全局云外发政策和当前资料读取授权必须共同满足，模型不能用参数授予自己许可。fast 需要查询向量许可，enhanced 还需要查询翻译及候选正文重排许可；不会把 allow_* 写死为 true 后绕过政策。显式 fast/enhanced 未配置或未获准时直接报错，不静默降级成本地检索。


## G2 第二轮：建立词法索引并搜索

已实现固定位置切片与 PostgreSQL 词法索引。资料同步/解析成功后，由本人显式调用建索引；搜索不会自动建立索引，词法模式不调用模型。中文使用锁定的 jieba 0.42.1 搜索模式、HMM=False，文档和问题采用同一套规范化规则。第五轮已把默认排序改为 BM25：PG 提供词项与匹配范围，服务按完整授权资料池计算真实词频、片长和词项稀有程度，使用 k1=1.2、b=0.75 和 Lucene IDF；分数并列沿路径、片段序号和ID确定顺序。旧 ts_rank_cd 只用于历史离线对照，原 mode 和过滤参数保留，排名和分数可以变化。

| 入口 | 使用方式 |
| --- | --- |
| POST /v1/index | 本人凭证，JSON为 `{}` 或 `{"prefix":"courses"}`；返回建立、复用、跳过及错误情况 |
| GET /v1/search | 独立客户端或本人凭证；query必填，prefix/kind可选，top_k为1～20，query最多512字符；kind仅MARKDOWN/PDF |
| MCP search | 仅 query/prefix/preset，交付最简 evidence；固定引用用 read_source 回读，见上节 |

HTTP 收到命中后，将 read_args 传给 HTTP 读取接口即可核对来源；MCP 使用 source_ref 调用 read_source。指定修订和视图不能省略成当前版本。位置规则见下方“固定引用的位置规则”。默认搜索排除旧索引、撤回及观测失败资料；当前版本待索引时先建索引，旧版仍可显式历史回读。

当前只检索已摄入的SOURCE，不承诺尚未实现的NOTE元数据过滤或生成回答。用锁文件安装并执行 `alembic upgrade head` 后再启动；词法索引由 `0005_lexical_search` 引入，第三轮的当前迁移为 `0006_chunk_embeddings`。开发库升级前保留备份，本轮已做实际还原验证，不能删除数据卷代替迁移。

[公开诊断集](../evals/fixtures/g2-lexical/README.md)、[逐题结果](../evals/results/g2-lexical-v1.json)和 [评测脚本](../scripts/evaluate_lexical.py)用于复现基线。脚本仅接受本地测试库，并隔离临时schema；测试URL与本人凭证不入仓。完整RAG及重排实验安排见 [评测与验证范围](../evals/README.md)。

## 固定引用的位置规则

- Markdown 按 UTF-8 解码后的正文读取；行号从 1 开始，起止行均包含。末尾换行结束当前行，不额外制造一行。解析、切片和回读共用 [markdown_lines](src/noodlekb/markdown.py)。
- 长行片段的 `char_start` / `char_end` 从 0 开始，左闭右开，表示解码后字符串的字符索引，不是 UTF-8 字节偏移。普通片段在回读行范围中截取；精确重建逻辑见 [retrieval.py](src/noodlekb/retrieval.py)。
- PDF 的 `page` 是从 1 开始的物理页码。`block_id` 及块内字符偏移属于指定解析视图；结构候选可用 `parts` 组合多个块，按记录的连接符还原。
- 使用命中返回的 `file_id`、`revision_id`、`view_id` 与 `read_args`，不要用当前文件路径或新解析结果替代历史引用。返回前再次核对权限与原文，证据不可用应报错，不能装作无命中。

## G2 第二轮修补说明

默认启动应用会给Uvicorn访问日志安装查询串过滤器，保留方法、路径和状态，不记录搜索词或目录参数。自定义反向代理及其他日志需要各自配置；`Cache-Control: no-store`只管响应缓存。

search无命中仍成功返回空结果；可见证据缺失/损坏返回 `EVIDENCE_UNAVAILABLE`（503），片段与原文不一致返回 `INDEX_EVIDENCE_MISMATCH`（409）。撤权及失效资料仍先剔除。索引构建后移出请求目录返回 `INDEX_SCOPE_CHANGED`，原有效索引不被本次操作覆盖。

测试与公开评测共用 `checked_test_database`：只接受明确的本地测试库、`postgresql+psycopg`及无查询参数的URL，数据库名中test须为独立名称段，如 `noodlekb_test`。显式固定地址、端口及UUID测试schema；冲突的PGHOSTADDR/PGPORT和启用的PGSERVICE/PGOPTIONS在创建引擎前拒绝。迁移与HTTP测试额外连接复用同一校验配置，不再靠全局PGOPTIONS切换。运行前自行准备独立测试库，不能用日常开发库代替。

切片配置已升为v2，更新后本人显式调用现有建索引接口，才会把旧配置重建为当前可搜版本；不重解析或改写历史原文。详见 [评测与验证范围](../evals/README.md)。


## G2 第五轮：快速与增强档

两个预设已在第五轮接入 HTTP/MCP 和共享证据服务，以下为该轮历史工程结果；本轮两工具适配结果见第7节。独立测试库迁移到0006后，导入24份资料的1779条既有缓存向量，核对3份课程PDF第2页固定回读；未重新发送文档做向量化。3对真实快/增强查询成功，真实Codex宿主（codex-cli 0.173.0-alpha.4.1）通过app-server完成14次工具调用：list一次、两档search各一次、10条固定引用read、一次无权读取拒绝，宿主模型对话轮次为0。本轮没有真实回答生成或MinerU调用。冻结输入回放、费用与尚未人工复核的质量边界见 [评测说明](../evals/README.md)。

| 调用档位 | 固定执行路径 |
| --- | --- |
| 快速 | 原query编码一次，纯向量取Top5，不翻译、不做BM25/RRF/重排 |
| 增强 | 原query及另一语言译文；双语BM25 L20＋两语分别编码后单位化合并的一次V20；RRF k10、词法:向量2:3取20；原query调用qwen3-rerank取Top5 |

HTTP `GET /v1/search` 把以下字段放在查询参数；MCP 只接收 query/prefix/preset，外发许可来自上述可信客户端配置：

~~~json
{"query":"示例中的两个条件是什么？","preset":"fast","top_k":5,"allow_cloud":true}
~~~

增强档把 `preset` 改为 `enhanced`，另传 `allow_rerank_cloud=true`。`POST /v1/retrieve-context`、`POST /v1/ask-knowledge`（含 SSE）使用同一底层预设，但查询外发字段名为 `allow_query_cloud`；ask 的生成仍另须 `allow_generation_cloud`。选择增强不会自动取得任何外发许可。

HTTP 预设不与 `mode` 同传，`top_k` 仅允许1～5，冲突返回422。`top_k=1` 仅缩短最终输出，增强内部仍召回 L20/V20 并重排融合前20条。未提供 preset 时，search 原有1～20范围、mode选择及省略mode时的明确降级规则保留；context/ask 仍限1～5。fast 即使传了重排许可，也不执行翻译、BM25、RRF 或重排。

增强另需配置独立的查询翻译服务：

| 配置 | 作用 |
| --- | --- |
| QUERY_TRANSLATION_API_KEY / QUERY_TRANSLATION_BASE_URL | 凭证及 HTTPS OpenAI 兼容根地址；服务追加 `/chat/completions` |
| QUERY_TRANSLATION_MODEL / QUERY_TRANSLATION_PROVIDER_ID | 明确模型和提供方；deepseek 会关闭 thinking |
| NOODLE_QUERY_TRANSLATION_ALLOW_CLOUD | 本机查询翻译政策，默认 false；同时核对本次查询外发许可 |

翻译只发送原问题，不发送资料正文，也不请求答案、补充定义或动态选权；中文译为英文、英文反向译为中文。只接受一次有界的结构化译文，无自动修复或重试。它不借用回答生成许可，也不因生成许可为 true 而开放。原问题和译文优先同批向量编码，文档向量共用，向量查询仅执行一次。候选正文重排另外核对 `NOODLE_RERANK_ALLOW_CLOUD` 与本次重排许可。

两个档位共用现有目录、授权和固定修订/解析视图回读。HTTP/内部响应增加 `requested_preset`、`actual_preset`、`preset_completed`、`search_profile_hash` 和各阶段状态；这些表示本次链路，不保证全库索引覆盖完整。必经步骤失败在共享 search 中抛出错误，context/ask 同步停止，生成次数为零；增强不会把未重排结果当成功档位交付。无当前获准资料可成功返回空列表；有合法资料但完全没有兼容向量时返回 `VECTOR_INDEX_NOT_READY`。部分向量覆盖可返回已核验结果，同时给出 `vector.status=partial`，不能据此判断全库无答案。旧无 preset 的显式 hybrid 重排降级仍按下节说明保留。

模板仍用 `v2 + lexical`、云默认关闭。900/135 与 v4/1024 是已选并评测的配置；按下节自行准备 tokenizer、切片和文档向量后再查询，不在 search 中暗中建索引。切片配置未变且输入兼容时复用已有向量，无需为增强档再建一份。

## G2 第三轮：向量与 RRF 检索

三种模式使用同一份切片、权限与固定版本回读：`lexical` 按词语匹配，`vector` 按语义相似度排序，`hybrid` 用 RRF 合并两路名次。向量保存在同一个 PostgreSQL 中，先用精确余弦排序；未引入近似索引；可显式选择独立授权的重排，问答入口见下文。实际评测、候选选择和宿主验收见 [评测与验证范围](../evals/README.md)。

### 配置向量服务

在忽略的 `.env.local` 中设置 `EMBEDDING_API_KEY`、`EMBEDDING_BASE_URL`，并按 [.env.example](../.env.example) 配置模型、provider 标识及1024维输出。本轮验证模型为 `text-embedding-v4`，不代表任意兼容端点均支持它。重新启动后端时同时加载 `.env` 和 `.env.local`。

两类外发分别授权：

- 建文档向量：本人调用 `POST /v1/index/embeddings`，明确传 `allow_cloud=true`；仅覆盖本次固定资料和配置。PDF 的解析许可不替代这次许可。
- 建查询向量：先在本地配置 `NOODLE_EMBEDDING_ALLOW_QUERY_CLOUD=true`，HTTP 搜索再传 `allow_cloud=true`；MCP 由可信客户端 profile 允许对应档位。这只允许发送本次搜索句（增强档还包含译文），不重新发送原文。

请求沿用用户已有系统代理和证书配置，保留 TLS 校验，禁止重定向；每批最多10条输入，连接及读写等待分别设为30秒，无自动重试；这不是整批总耗时保证。失败需本人检查后重新调用，已完整发布且输入与配置未变的文档向量可以复用。

### 同步、切片、向量化的顺序

| 操作 | 请求与结果 |
| --- | --- |
| 同步和解析 | 沿用 Markdown/PDF 接口，先得到固定修订与解析视图 |
| 建切片和词法索引 | 本人向 `POST /v1/index` 传 `{}` 或 `{"prefix":"courses"}` |
| 建文档向量 | 本人向 `POST /v1/index/embeddings` 传 `{"prefix":"courses","allow_cloud":true}`；也可省略 prefix 处理全部符合条件的资料 |
| 搜索并核对 | HTTP search 命中的 read_args 传给 HTTP 读取接口；MCP search 的 source_ref 传给 read_source |

向量构建在网络返回后复核修订、解析视图、目录和完整切片集合，按一份文件完整发布。正文、解析或切片配置变化后，旧向量不再算当前索引；只移动文件、不改内容时可复用。中途失败不会把半份结果标成完成。开发库升级前先备份，迁移不等于重新解析或自动向量化用户资料。

### 选择搜索模式

以下旧 mode 仅保留在 HTTP/内部入口，MCP 使用上节两工具契约。HTTP `GET /v1/search` 可传 `{"query":"最大间隔分类器","mode":"vector","allow_cloud":true,"top_k":5}`；实际 HTTP 调用把这些字段放在查询参数中。

| 调用 | 行为 |
| --- | --- |
| 省略 mode，未允许查询外发 | 保持本地词法，兼容旧调用 |
| 显式 `mode=vector` 或 `hybrid` | 必须满足两层查询许可；拒绝许可时零外发，临时失败也不伪装成词法成功 |
| 省略 mode，允许查询外发 | 采用 `NOODLE_DEFAULT_SEARCH_MODE` 偏好；若选 vector/hybrid，临时服务故障可明确降级词法 |

模板偏好仍为 `lexical`。确认自己语料上的效果后，可在本地把 `NOODLE_DEFAULT_SEARCH_MODE` 改为 `vector` 或 `hybrid`；RRF 不保证优于单路。响应给出 `requested_mode`、`actual_mode` 和 `degraded_reason`，不要只凭有命中判断实际用了哪种算法。

向量响应的 `vector` 包含 `eligible_files`、`indexed_files`、`complete` 和 `status`。覆盖统计只针对本次授权范围内、当前配置已完成词法索引的资料，`coverage_scope` 为 `current_authorized_lexical_index`；不是整个文件夹的摄入完整率。向量尚未全量建立时返回明确的 `partial`；没有可用向量时不发送搜索句，不把空结果解释为“知识库没有答案”。

### 显式选择重排

在忽略的本地配置中设置 `RERANK_API_KEY`、`RERANK_ENDPOINT`（获准的完整 HTTPS 原生接口 URL）和 `RERANK_MODEL=qwen3-rerank`。`NOODLE_RERANK_ALLOW_CLOUD` 默认 false；只有本机政策与本次 `allow_rerank_cloud=true` 同时许可，且使用旧 `mode=hybrid` 或 `preset=enhanced`，才会把问题及当前授权候选正文发送给重排服务。查询向量化、正文生成和重排许可彼此独立。

HTTP 搜索可传 `{"query":"示例条件","mode":"hybrid","allow_cloud":true,"allow_rerank_cloud":true,"top_k":5}`。服务先取词法和向量各20片，按片段身份去重，以等权RRF k10排列并截取前20片交给重排，再取最终命中；不会先截成5片。两路各20、重排最多20、默认输出5分别控制不同步骤；RRF的k10是排名公式常数，不是候选数。未选择这条路径时，原 hybrid 等权 k60 保持不变。

重排响应给出 `rerank.requested`、`rerank.actual` 与 `rerank.degraded_reason`。旧无 preset 调用中，重排预算拒绝、超时或无效响应可明确降级到同一候选池的等权 k10，`actual=false`；这不算实际完成重排。增强预设固定重排，遇到这些错误直接失败，不返回可用于后续生成的部分命中。权限、版本或外发政策变化拒绝交付。发送前、响应后和最终交付前复核整个送出候选池。参考计数超过4000 tokens的输入拒绝发送，不静默截断；本地参考计数不等于提供方精确分词或账单。请求保留 TLS 校验和系统代理、禁止重定向与自动重试。

### 可选的900-token结构切片

开源模板保留 `NOODLE_CHUNK_MODE=v2`，无需下载 tokenizer。第三轮另实现 `structured-token-v1`：按章节、页内结构组织片段，以900个参考 token、135个重叠 token 起步，并保留原页/块或行号。MinerU V1 JSON 仍提供结构与出处，不强制下载 Markdown 或完整 ZIP。

此模式需要本人下载固定版本的 [Qwen3-Embedding tokenizer.json](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B/blob/97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3/tokenizer.json)，保存在自己选定的本机资产目录，例如 `C:/NoodleKB-assets/qwen3-embedding-tokenizer.json`。该文件不随仓库打包，也不要求存在维护者的 `.local` 目录。文件 SHA-256 应为 `def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a`；启动时会校验，代码不会自动下载模型。

从 backend 启动时，本地配置示例为：

~~~dotenv
NOODLE_CHUNK_MODE=structured-token-v1
NOODLE_TOKENIZER_PATH="C:/NoodleKB-assets/qwen3-embedding-tokenizer.json"
NOODLE_TOKENIZER_SHA256=def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a
~~~

该 tokenizer 是公开的**参考计数器**，不是已证明与云端 `text-embedding-v4` 一致的计数器。实际服务用量另记，不能把参考计数当作账单。切换切片配置后重新调用 `/v1/index`，再明确建立文档向量；不重写历史原文和旧引用。


## G2阶段性有界问答

`POST /v1/ask-knowledge` 和内部评测共用一次搜索、固定修订回读、至多一次生成；ask_knowledge 不再注册 MCP。请求示例（公开合成问题）：

~~~json
{"query":"示例中的两个条件是什么？","top_k":5,"mode":"lexical","allow_query_cloud":false,"allow_generation_cloud":true}
~~~

先配置 `ANSWER_API_KEY`、`ANSWER_BASE_URL`（HTTPS 的 OpenAI 兼容根地址，服务追加 `/chat/completions`）、`ANSWER_MODEL`。`ANSWER_PROVIDER_ID=deepseek` 会显式关闭 thinking；其他服务不额外发送该字段。`NOODLE_ANSWER_ALLOW_GENERATION_CLOUD` 默认 false，须本机政策与本次 `allow_generation_cloud` 同时许可，才会把问题及实际上下文发送给回答服务。查询向量化另由 `NOODLE_EMBEDDING_ALLOW_QUERY_CLOUD` 和本次 `allow_query_cloud` 管理；只允许生成不会自动允许向量外发。问答请求另可显式传 `allow_rerank_cloud=true`，在旧 hybrid 模式或 enhanced 预设及 `NOODLE_RERANK_ALLOW_CLOUD=true` 下启用上述重排；其实际状态保留在 `retrieval.rerank`。

`ANSWER_INPUT_TOKEN_LIMIT=16000` 是配置的模型总窗口参考预算，包含提示和输出预留；`ANSWER_MAX_OUTPUT_TOKENS=1200`、`ANSWER_TIMEOUT_SECONDS=45` 可按实际服务设置。上下文另限6000参考tokens，含标题与固定引用标签。结构模式复用已固定的本地参考 tokenizer，v2默认用保守UTF-8字节计数；它们都不是云模型的精确token计费。领域调用可注入 `service.answer_token_counter`。实际提供方用量保留在 `usage`，缺失记 `unknown`。

上下文只合并真实页块/行字符位置重叠，超预算按排名从末尾舍弃完整单元，返回 `context.included_chunk_ids`、`dropped_chunk_ids` 和预算前后参考计数。模型返回带引用编号的 `claims` 和 `evidence_gaps`；服务生成 `answer` 与完整 `citations`，引用固定文件/修订/视图/页行和必要字符范围。运行时验证身份与授权，语义是否真正支持结论仍须评测或人工核对。

`POST /v1/ask-knowledge/stream` 接受相同请求，返回 SSE `progress`，仅在正文完成格式、引用及当前权限/版本检查后发一个 `result`。任一证据撤权、撤回、观测失败、索引或已观察版本变化都会拒绝整份交付；`error` 不携带模型正文。没有证据或完整单元超过预算时不请求生成。此功能不追加搜索、不重试生成、不实现外层 Agent Loop；请求拒绝外发时调用数为零，所有回答接口均需有效客户端凭证。


## 不生成答案的共享证据入口

HTTP `POST /v1/retrieve-context` 一次检索后组装证据，不需要回答模型或生成许可；MCP 新 search 复用同一组装层，不再注册 retrieve_context。例：

~~~json
{"query":"示例中的适用条件","mode":"lexical","expansion":"adjacent"}
~~~

它返回原始 `retrieval` 与预算后的 `context.units/audit`。`expansion` 仅允许 `none`（默认）或 `adjacent`：Markdown同一保存标题区间、PDF同一物理页及标题位置，前后各至多一个完整段/块。单命中扩展1800参考tokens，整次6000；原命中优先，邻段不能挤掉原本预算内的独立证据，过长邻段整体跳过。原Top5、分数及定位不改；新增内容用真实span引用，`origin_chunk_ids`标出触发命中，不伪造邻段chunk身份。没有邻段或新增内容已被命中覆盖时，扩展可没有实际增量。

向量/重排仍分别要求已有本机及本次请求许可；这个入口不会隐式调用生成。组装前、后及发生读取错误时复查当前权限、修订和索引状态，包括实际已发送的完整重排池。上下文返回不替外部宿主保证其之后的改写。

`ask_knowledge` 的 HTTP/SSE 现也接受相同 `expansion`，仍最多生成一次，默认不扩展。该入口保留既有G2问答验收和后续必要联调；后续复用其生成适配和校验，建设内外Agent共用的有据合成核心。当前ask未注册MCP，HTTP/SSE/评测保留；新核心及调用方通过验收后才适配或清理旧入口，不重复建设第二套长期生成路径。

评测 `evaluate_answers.py --expansion none|adjacent` 使用v2冻结契约，记录上下文schema、策略hash、1800/6000上限及计数器；历史v1冻结只配合历史代码复现，当前运行明确拒绝，不能把旧none成绩当新adjacent结果。三层实际证据仅在内部trace取得；正式工具不返回预算前扩展全文。效果与尚未实测项见 [评测说明](../evals/README.md)。


## 本轮离线证据筛选的边界

MCP 两工具适配已完成阶段一必要验证；阶段二33项离线、2项新增 PostgreSQL 测试通过，并已复用旧题与候选缓存完成零生成对照。只在原始 Top5 后筛选：fast 比较余弦分数，enhanced 比较 rerank_score；不增加早期 BM25/向量过滤，本轮候选均有新增事实损失，未获采纳，两档默认保持 off。候选排序、完整重排池和两档算法不因后置筛选改变。

可选分数下限由可信本地配置控制，不是 MCP 模型参数；本轮实验没有选出可上线的数值，保留空值：

~~~dotenv
NOODLE_FAST_MIN_SCORE=
NOODLE_ENHANCED_MIN_SCORE=
~~~

空值表示 off。`NOODLE_FAST_MIN_SCORE` 比较 fast 原始 Top5 的余弦 `score`，`NOODLE_ENHANCED_MIN_SCORE` 比较 enhanced 原始 Top5 的 `rerank_score`，二者不可共用标尺。配置数值后按 `score >= threshold` 保留原有顺序，不保底留下 Top1；筛选发生在证据合并和预算裁剪之前，本地 BM25 不套用这两个下限。它们不增加 `min_score` 或 `answerability` 等 MCP 参数/结果字段；普通 MCP 证据仍只有 text/source_name/source_ref。修改配置需重启服务。

本轮 fast 回放150题，enhanced 严格子集143题（排除7道历史翻译回退）。最低候选阈值分别造成2题丢4个必要事实、1题丢1个必要事实，虽然减少参考 token，仍不满足采纳门槛。保持 off 时，两档14道候选原件缺证题均返回非空证据；fast 另有27道、enhanced 20道可答题未找齐必要事实但仍非空。因此不能把非空证据视为答案完整，也不能用单分数阈值证明可靠识别 partial 或正确拒答。原始/预算后覆盖、候选阈值和分母见 [评测说明](../evals/README.md)。

旧真实资料题已曝光，问答对仅作开发与分组回放；人工语义标注未完成，增强缓存另有7道历史翻译回退。只有 query、完整有序候选池、输入正文/模板及模型指纹一致才复用分数。无对应缓存的新题记待验，本轮不新增向量、重排、真实问答生成或模型裁判调用。离线事实覆盖和格式检查不能证明能可靠识别所有缺证，也不代替最终回答的引用支撑评测。Web/G3 尚未开始。


## 共享有据问答的下一步（仅计划）

当前可调用接口及默认配置仍以上述说明为准。代码尚为search/read_source两工具；下列变化均待后续实现，不新增本轮启动命令或配置。

1. **A：结构化合成。** 固定现有查询、候选和预算后证据，在一次回答中返回逐事项结论、合法引用和具体缺项，程序派生完整/部分/不足。复用qa.py、context_service/qa_context和qa_state；首轮不改HTTP既有schema或MCP注册。仅假模型验证只能说明机制可用，真实质量仍待授权。
2. **B：Query拆分改写。** A真实质量验证并冻结后，固定合成方式再比较原问题检索和一次有界规划。子问题只检索，不分别生成子答案；增强规划可与翻译合并，快速检索保持原query。新query或新候选池不能借用旧分数，未获选时不启用。
3. **C1：外部接口收敛。** 目标外部MCP仅search(query,prefix?,preset?)，取消read_source的MCP注册；内部领域服务和HTTP精准读取保留，未来LangGraph可包装内部read工具。此项是独立零模型改动，可单独排期，不参与A/B质量收益归因。目标证据三字段为text/source_path/source_ref：source_path为资料根相对路径，替代仅标题的source_name；页/行及固定身份留在source_ref，不增加通用文件读取能力。当前输出尚未迁移。宿主需自行配置资料根映射及文件访问；无本机访问时仍可使用返回正文。外部自己读的当前文件不算NoodleKB的历史回读验收。
4. **C2：内部接入。** 基于A/B结论把共享核心接入受限内部入口和后续Web/LangGraph，保留纯证据服务，避免重复合成。生成依然须核对独立本机政策与授权；外部MCP首版不暴露answer模式，外部有据回答扩展另行定契约。

本轮不修改代码或调用真实模型。未来只在实际C1迁移时更新宿主发现清单和输出schema；历史两工具验收保留当时语义，不能当成未来单工具验收。只跑受影响测试，复用同版同环境结果，不重跑无关全后端或云服务。评测标准见[评测安排](../evals/README.md)。
