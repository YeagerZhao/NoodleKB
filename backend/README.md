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

### 原件整理

升级前先停止本机 API，使用当前库配置运行上文的 `alembic upgrade head`。迁移 0011 保存移动回执和客户端撤权版本，0012 保存整理计划。若更换资料根，应使用单独的数据库和内部数据目录，不可直接替换旧库绑定。原库的客户端授权不会跨库继承。

所有路径以 `/v1/workbench/organization` 开头，要求本人身份。浏览器沿用工作台同源会话。外部 MCP 未增加整理工具。

| 方法与相对路径 | 用途 |
| --- | --- |
| `POST /preview` | 传入 UUID 格式的 `request_id`，可选 `prefix`、`file_ids`、`intelligent` 或 `share_client_id`。默认只预览已登记的 `00_inbox`。计划号即请求号，重复请求复用结果 |
| `GET /plans/{plan_id}` | 查询原计划、逐项状态和回执，刷新不执行写入 |
| `POST /plans/{plan_id}/assign` | 传新 `request_id`、`file_id` 和可选清单内的 `destination`。自主计划改选一项后生成单项计划，原批次其余项仍可执行 |
| `POST /plans/{plan_id}/execute` | 仅提交原计划可执行的 `file_ids`。共享提案还须本人核对客户端、来源修订与关联笔记版本并显式提交 `confirm_share=true` |
| `POST /plans/{plan_id}/reject` | 取消未执行的项，已完成的移动与授权保持不变 |
| `POST /agent` | 传 `request_id`、`text`，可带当前 `prefix` 和 `plan_id`。只有明确指令触发普通归位，问答和笔记任务沿用原入口 |

[目录清单](src/noodlekb/organization_plan.py)只接受 `00_inbox` 和 `sources` 树下已登记的普通 Markdown、PDF 原件。不从资料中执行脚本或读取规则，不整理受管笔记。`intelligent=false` 的本地预览与“按规则整理收件箱”只用前缀，目标仍为四个已存在的一级目录。默认前缀为“课程- / 课件- / Lecture”“论文- / Paper”“书籍- / Book”“项目- / Project”。

`intelligent=true` 或已授权会话的“整理收件箱”走[自主规划](src/noodlekb/organization_graph.py)，覆盖所有符合条件的候选。按需把整理目标、分类目录名、文件名、标题和必要摘录提供给已配置的模型。每份读开头最多 900 字，可再取一段，PDF 限物理前两页。未解析的 PDF 仅凭文件名不能自动移动。分类依据必须来自本次固定版本。多个候选属于相同大类时，可用标题和已核实依据统一主题。复核不能提升未决项或改写第一层类别。模型可提出一个新子目录名，服务核对后绑定已存在的父目录，限制在 `sources` 下最多三级分类。预览不建目录。执行时若目录已建而移动失败，会保留空目录。

每次智能规划上限为 24 次模型调用、24 次真实发送和 120 秒活动时间，含补读、占用调整和主题复核。超出时间的分类结果不采纳，网络调用本身不保证严格墙钟中断。目录发现最多保留 64 个候选（包括根）。逐份规划在开始下一份前为主题复核预留一次调用。补读、重试等仍可能用尽预算。若模型异常、用尽预算或复核失败导致中断，未复核的分类降为 `review_pending` 建议，不能直接批量移动。响应格式、无效目录、引文缺失、长度异常和原文未命中分别提示。

`remaining_count` 表示 `pending_classification` 项的数量。本人在授权会话向 `POST /agent` 发送“继续整理剩余资料”、原 `plan_id`、新的 `request_id`，可选择传相同的 `prefix`。新一轮只预览原计划未处理的资料，重新核对身份、路径、修订与解析视图，不包含新增文件、已判定项或共享提案。核对后再执行。通过 `previous_plan_id` 与 `next_plan_id` 回查相邻批次，同一请求回读原结果。已受理的操作从对应计划查回执。刷新或切换批次不发起新推理。外部 MCP 不增加写权限。

[移动服务](src/noodlekb/organization_operations.py)使用计划号与文件 ID 标识一次操作。每项独立提交，逐项重验身份、内容、规则、授权与占用。Windows 同卷移动不覆盖、不静默更名。已受理的 `PREPARED` 从原计划核对，`COMPLETED` 表示已登记，`CONFLICT` 需排除冲突后重新预览，`NEEDS_REVIEW` 保留现场及路径供人工核对。不要删除记录或盲目重新移动。中断的模型规划不会因查询自动重发。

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

MCP使用Streamable HTTP共连同一后端，地址为 `http://127.0.0.1:8765/mcp/`；身份来自Bearer凭证，不由模型填写。先由本人同步/解析并显式建索引，当前迁移为0007_note_storage；它新增独立笔记三表，不重建原件或向量索引。

| 本人管理接口 | 请求 |
| --- | --- |
| POST /v1/clients | client_id；只返回一次客户端凭证，服务保存摘要 |
| PUT /v1/clients/{client_id}/grants | file_id、revision_id、view_id及allowed，授予/撤销精确组合 |
| PUT /v1/clients/{client_id}/enabled | enabled，整体启用/停用客户端 |

凭证仅存本地私密配置。首次授权前在原目录成功同步确认身份；授权旧修订不自动开放新修订或其他视图，移动后授权指向原ID，旧路径新文件不继承。HTTP `GET /v1/files` 保留prefix/limit/offset分页；`GET /v1/files/{file_id}/read` 保留固定修订、视图及页/行读取，并继续实时授权。

当前恰好一个工具：

| 工具 | 参数 | 返回 |
| --- | --- | --- |
| NoodleKB_Search | query必填，1～512字符；prefix可选目录；preset可选fast/enhanced | 统一preset/status/questions/results；片段含text、question_ids、source_path、source_ref |

prefix是资料根下的相对路径，例如courses/ml限定该目录及子目录，courses/ml/SVM.pdf限定单个文件；不传则搜索当前调用者有权访问且已索引的资料。推荐用/分隔，不填盘符绝对路径；它不增加权限，也不自动扫描或建索引。

~~~json
{"preset":"fast","status":"matched","questions":["原问题"],"results":[{"text":"真实原文","question_ids":[1],"source_path":"sources/example.pdf","source_ref":"固定修订、解析视图及页码引用"}]}
~~~

无结果仍返回preset/questions、status=no_results及空results；未执行规划时questions=[原问]。fast只有matched/no_results，matched仅表示粗筛有返回结果；enhanced保留matched/partial/no_results，分别对应模型判断全部/部分支持及空结果。字段格式统一，状态集合按档位区分；不返回supports、内部selected_ids、missing、分数或答案。故障走错误通道，不伪装缺证。

read_source不再注册MCP；列表留HTTP/Web，精准固定版本读取留内部/受限HTTP和未来LangGraph。source_path是资料根相对路径，宿主自行配置根映射并读取当前文件。source_ref仍为noodlekb://sources/{file_id}/revisions/{revision_id}/views/{view_id}?page=8，Markdown用line_start/line_end；它不是凭证，也不保证宿主自己读到历史版本。

### 配置MCP客户端

可信本地NOODLE_MCP_CLIENT_PROFILES以client_id为键，本人用$owner。产品只有fast/enhanced、默认fast；以下示例保留默认关闭的正文外发许可：

~~~dotenv
NOODLE_MCP_CLIENT_PROFILES={"codex-reader":{"allowed_presets":["fast"],"default_preset":"fast","allow_evidence_cloud":false}}
~~~

明确允许云证据服务时，可配置：

~~~dotenv
NOODLE_MCP_CLIENT_PROFILES={"codex-reader":{"allowed_presets":["fast","enhanced"],"default_preset":"fast","allow_evidence_cloud":true}}
~~~

allowed_presets仅接受fast/enhanced，default_preset必须在其中；allow_evidence_cloud默认false，仅enhanced需要该许可。未知客户端默认fast，仍需全局查询Embedding许可和配置，不因此取得正文外发许可。含local_bm25的旧profile需人工迁移，显式未获准档位不静默换档；MCP fast状态为matched/no_results，enhanced保留matched/partial/no_results；唯一工具名NoodleKB_Search，旧search不保留别名，服务重载后宿主需刷新工具发现。

fast只需查询Embedding许可与兼容向量索引，不需要ANSWER或正文生成许可。enhanced仍需allow_evidence_cloud=true、ANSWER服务及全局生成政策，一次规划用QUERY_TRANSLATION配置与许可，另外需查询Embedding和重排政策；各许可独立，模型不传allow_*，读权不等于任意云外发权。

### 两档在MCP内部怎样执行

增强档结果示意（问题编号从1开始，模型不分配题号）：

~~~json
{"preset":"enhanced","status":"matched","questions":["第一个子问","第二个子问"],"results":[{"text":"真实原文","question_ids":[1,2],"source_path":"sources/example.pdf","source_ref":"固定版本及位置引用"}]}
~~~

- fast：原query编码一次，向量Top5→核固定来源→严格score大于可信fast_min_score（未设置时MCP默认0.60）→有界补齐/合并→返回0～5段；不补足5条、不调用生成LLM。questions只有原问题，question_ids由代码填[1]。
- enhanced：一次规划最多3个子问及双语表达；每子问BM25 L20＋两语单位化合并向量V20，2:3 RRF k10前20→重排取5；有界组织原文，不设固定全局6000裁剪→按本路命中分配→至多3路并行筛选ID→代码绑定问题编号和去重，最终最多15段；不机械截5而丢掉已选互补证据。

MCP fast的默认0.60按 `score = 1 - cosine_distance` 比较，严格大于，恰等于也剔除。`NOODLE_FAST_MIN_SCORE`可由可信配置覆盖；留空时MCP采用0.60，兼容HTTP仍保留空=off和>=的历史规则，不修改旧评测阈值。原始Top5固定来源错误会明确报错，不因低分被隐去。该初值仅有v4/1024、900/135旧真实语料的权衡证据，换Embedding或资料需重新校准。增强每路LLM判断留audit，wire透传现有聚合matched/partial，并将内部no_match映成no_results；题号由代码从supports映为question_ids，fast仍只有两状态。

原文组织补齐命中所在Markdown结构段或PDF块，固定同一修订/解析视图，Markdown不跨标题、PDF不跨页；单命中扩展1800参考token，不设固定全局总量裁剪；各次实际筛选消息在发送前检查配置预算。原始独立命中优先，合并真实位置重叠，不默认整章读取。相同源快照在请求内缓存，模型调用前数据库快照事务已关闭。

入口一次捕获获准chunk、版本、路径和兼容向量，整个请求复用；撤权/资料更新从新请求生效，在途请求沿初始范围完成。HTTP旧search/context/ask保留实时复查和旧输出，不会因MCP迁移自动调用规划/证据模型；后台写入仍在发布前核对当前权限与版本。

### 提供方失败与有界重试

Embedding、回答（含规划、证据判断和旧ask）、重排、旧查询翻译四个客户端的提供方请求，遇临时网络、超时、限流或HTTP 502/503/504时最多重试一次。短等待有上限，原请求timeout预算限制第二次发送是否启动，返回时已超预算的结果不交付。HTTPX同步IO使用连接、读写等阶段超时，不能保证按总墙钟时间强制中断或固定总等待。每次发送前重新检查外发许可和预算；资料授权仍遵循上述MCP入口快照或HTTP实时检查规则。

鉴权失败、参数错误和坏响应不重试；只有明确的提供方计费码或HTTP 402才提示计费阻断，超时不能称为欠费。公开错误格式为`阶段失败（提供方=安全provider_id；模型=安全model；分类=固定中文原因；HTTP=状态或无；尝试=实际发送次数）`，不透出原始响应。任何入口都不因云失败退回词法或未重排候选，也不把服务故障写成no_results。

未重试的成功请求保留原usage；重试后成功时整次usage记unknown，不能因只取得第二次用量而把首次未知费用记0。此处是当前行为契约，不代表本轮新增真实模型、质量或耗时验证；历史实测和日期记录保留当时结果。

历史两工具/Codex结果保留当时语义，本轮新单工具和真实质量另验，见[评测说明](../evals/README.md)。

## G2 第二轮：建立词法索引并搜索

已实现固定位置切片与 PostgreSQL 词法索引。资料同步/解析成功后，由本人显式调用建索引；搜索不会自动建立索引，词法模式不调用模型。中文使用锁定的 jieba 0.42.1 搜索模式、HMM=False，文档和问题采用同一套规范化规则。第五轮已把默认排序改为 BM25：PG 提供词项与匹配范围，服务按完整授权资料池计算真实词频、片长和词项稀有程度，使用 k1=1.2、b=0.75 和 Lucene IDF；分数并列沿路径、片段序号和ID确定顺序。旧 ts_rank_cd 只用于历史离线对照，原 mode 和过滤参数保留，排名和分数可以变化。

| 入口 | 使用方式 |
| --- | --- |
| POST /v1/index | 本人凭证，JSON为 `{}` 或 `{"prefix":"courses"}`；返回建立、复用、跳过及错误情况 |
| GET /v1/search | 独立客户端或本人凭证；query必填，prefix/kind可选，top_k为1～20，query最多512字符；kind仅MARKDOWN/PDF |
| MCP NoodleKB_Search | 仅query/prefix/preset，交付status/results，见第7节；内部精准读取不注册MCP |

HTTP 收到命中后，将 read_args 传给 HTTP 读取接口即可核对来源；MCP交付固定source_ref，外部宿主用自己的文件工具打开当前原件；内部/HTTP保留历史回读。指定修订和视图不能省略成当前版本。位置规则见下方“固定引用的位置规则”。默认搜索排除旧索引、撤回及观测失败资料；当前版本待索引时先建索引，旧版仍可显式历史回读。

当前只检索已摄入的SOURCE，不承诺尚未实现的NOTE元数据过滤或生成回答。用锁文件安装并执行 `alembic upgrade head` 后再启动；词法索引由 `0005_lexical_search` 引入，向量由 `0006_chunk_embeddings` 引入，当前 `0007_note_storage` 另加笔记保存表。开发库升级前保留备份，本轮已做实际还原验证，不能删除数据卷代替迁移。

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

两个预设已在第五轮接入 HTTP/MCP 和共享证据服务，以下为该轮历史工程结果；当前单工具NoodleKB_Search契约见第7节。独立测试库迁移到0006后，导入24份资料的1779条既有缓存向量，核对3份课程PDF第2页固定回读；未重新发送文档做向量化。3对真实快/增强查询成功，真实Codex宿主（codex-cli 0.173.0-alpha.4.1）通过app-server完成14次工具调用：list一次、两档search各一次、10条固定引用read、一次无权读取拒绝，宿主模型对话轮次为0。该轮没有真实回答生成或MinerU调用。冻结输入回放、费用与尚未人工复核的质量边界见 [评测说明](../evals/README.md)。

| 调用档位 | 固定执行路径 |
| --- | --- |
| 快速 | 原query编码一次，纯向量取Top5，不翻译、不做BM25/RRF/重排 |
| 增强 | 原query及另一语言译文；双语BM25 L20＋两语分别编码后单位化合并的一次V20；RRF k10、词法:向量2:3取20；原query调用qwen3-rerank取Top5 |

HTTP `GET /v1/search` 把以下字段放在查询参数；MCP 只接收 query/prefix/preset，外发许可来自上述可信客户端配置：

~~~json
{"query":"示例中的两个条件是什么？","preset":"fast","top_k":5,"allow_cloud":true}
~~~

增强档把 `preset` 改为 `enhanced`，另传 `allow_rerank_cloud=true`。`POST /v1/retrieve-context`、`POST /v1/ask-knowledge`（含 SSE）使用同一底层预设，但查询外发字段名为 `allow_query_cloud`；ask 的生成仍另须 `allow_generation_cloud`。选择增强不会自动取得任何外发许可。

HTTP 预设不与 `mode` 同传，`top_k` 仅允许1～5，冲突返回422。`top_k=1` 仅缩短最终输出，增强内部仍召回 L20/V20 并重排融合前20条。未提供 preset 时，search 原有1～20范围和底层mode选择保留，但云失败不再自动降级；context/ask 仍限1～5。fast 即使传了重排许可，也不执行翻译、BM25、RRF 或重排。

增强另需配置独立的查询翻译服务：

| 配置 | 作用 |
| --- | --- |
| QUERY_TRANSLATION_API_KEY / QUERY_TRANSLATION_BASE_URL | 凭证及 HTTPS OpenAI 兼容根地址；服务追加 `/chat/completions` |
| QUERY_TRANSLATION_MODEL / QUERY_TRANSLATION_PROVIDER_ID | 明确模型和提供方；deepseek 会关闭 thinking |
| NOODLE_QUERY_TRANSLATION_ALLOW_CLOUD | 本机查询翻译政策，默认 false；同时核对本次查询外发许可 |

翻译只发送原问题，不发送资料正文，也不请求答案、补充定义或动态选权；中文译为英文、英文反向译为中文。只接受有界的结构化译文，不自动修复坏响应；临时传输失败仅按第7节的有界规则重试。它不借用回答生成许可，也不因生成许可为 true 而开放。原问题和译文优先同批向量编码，文档向量共用，向量查询仅执行一次。候选正文重排另外核对 `NOODLE_RERANK_ALLOW_CLOUD` 与本次重排许可。

两个档位共用现有目录、授权和固定修订/解析视图回读。HTTP/内部响应增加 `requested_preset`、`actual_preset`、`preset_completed`、`search_profile_hash` 和各阶段状态；这些表示本次链路，不保证全库索引覆盖完整。必经步骤失败在共享 search 中抛出错误，context/ask 同步停止，生成次数为零；增强不会把未重排结果当成功档位交付。无当前获准资料可成功返回空列表；有合法资料但完全没有兼容向量时返回 `VECTOR_INDEX_NOT_READY`。部分向量覆盖可返回已核验结果，同时给出 `vector.status=partial`，不能据此判断全库无答案。旧无preset调用也遵循同一失败边界，不再退回词法或未重排池。

切片模板仍用v2，旧HTTP诊断偏好为lexical；MCP默认fast，云许可仍默认关闭。900/135 与 v4/1024 是已选并评测的配置；按下节自行准备 tokenizer、切片和文档向量后再查询，不在 search 中暗中建索引。切片配置未变且输入兼容时复用已有向量，无需为增强档再建一份。

## G2 第三轮：向量与 RRF 检索

以下三种是旧HTTP/内部诊断和评测模式，不是产品档位；它们使用同一份切片、权限与固定版本回读：`lexical` 按词语匹配，`vector` 按语义相似度排序，`hybrid` 用 RRF 合并两路名次。向量保存在同一个 PostgreSQL 中，先用精确余弦排序；未引入近似索引；可显式选择独立授权的重排，问答入口见下文。实际评测、候选选择和宿主验收见 [评测与验证范围](../evals/README.md)。

### 配置向量服务

在忽略的 `.env.local` 中设置 `EMBEDDING_API_KEY`、`EMBEDDING_BASE_URL`，并按 [.env.example](../.env.example) 配置模型、provider 标识及1024维输出。本轮验证模型为 `text-embedding-v4`，不代表任意兼容端点均支持它。重新启动后端时同时加载 `.env` 和 `.env.local`。

两类外发分别授权：

- 建文档向量：本人调用 `POST /v1/index/embeddings`，明确传 `allow_cloud=true`；仅覆盖本次固定资料和配置。PDF 的解析许可不替代这次许可。
- 建查询向量：先在本地配置 `NOODLE_EMBEDDING_ALLOW_QUERY_CLOUD=true`，HTTP 搜索再传 `allow_cloud=true`；MCP 由可信客户端 profile 允许对应档位。这只允许发送本次搜索句（增强档还包含译文），不重新发送原文。

请求沿用用户已有系统代理和证书配置，保留TLS校验，禁止重定向；每批最多10条输入。提供方临时失败仅按第7节规则有界重试；预算限制第二次发送启动并阻止过期结果交付，不是同步IO的硬截止保证。已完整发布且输入与配置未变的文档向量可以复用。

### 同步、切片、向量化的顺序

| 操作 | 请求与结果 |
| --- | --- |
| 同步和解析 | 沿用 Markdown/PDF 接口，先得到固定修订与解析视图 |
| 建切片和词法索引 | 本人向 `POST /v1/index` 传 `{}` 或 `{"prefix":"courses"}` |
| 建文档向量 | 本人向 `POST /v1/index/embeddings` 传 `{"prefix":"courses","allow_cloud":true}`；也可省略 prefix 处理全部符合条件的资料 |
| 搜索并核对 | HTTP search 命中的 read_args 传给 HTTP 读取接口；MCP NoodleKB_Search返回固定source_ref与相对路径，宿主可自行打开当前原件 |

向量构建在网络返回后复核修订、解析视图、目录和完整切片集合，按一份文件完整发布。正文、解析或切片配置变化后，旧向量不再算当前索引；只移动文件、不改内容时可复用。中途失败不会把半份结果标成完成。开发库升级前先备份，迁移不等于重新解析或自动向量化用户资料。

### 选择搜索模式

以下旧 mode 仅保留在 HTTP/内部入口，MCP使用第7节单工具契约。HTTP `GET /v1/search` 可传 `{"query":"最大间隔分类器","mode":"vector","allow_cloud":true,"top_k":5}`；实际 HTTP 调用把这些字段放在查询参数中。

| 调用 | 行为 |
| --- | --- |
| 省略 mode，未允许查询外发 | 保持本地词法，兼容旧调用 |
| 显式 `mode=vector` 或 `hybrid` | 必须满足两层查询许可；拒绝许可时零外发，临时失败也不伪装成词法成功 |
| 省略 mode，允许查询外发 | 采用 `NOODLE_DEFAULT_SEARCH_MODE` 偏好；若选vector/hybrid，临时服务故障报错，不降级词法 |

旧HTTP诊断模式的模板偏好仍为 `lexical`，不改变MCP默认fast。确认自己语料上的效果后，可在本地把 `NOODLE_DEFAULT_SEARCH_MODE` 改为 `vector` 或 `hybrid`；RRF 不保证优于单路。响应给出 `requested_mode`、`actual_mode` 和 `degraded_reason`，不要只凭有命中判断实际用了哪种算法。

向量响应的 `vector` 包含 `eligible_files`、`indexed_files`、`complete` 和 `status`。覆盖统计只针对本次授权范围内、当前配置已完成词法索引的资料，`coverage_scope` 为 `current_authorized_lexical_index`；不是整个文件夹的摄入完整率。向量尚未全量建立时返回明确的 `partial`；没有可用向量时不发送搜索句，不把空结果解释为“知识库没有答案”。

### 显式选择重排

在忽略的本地配置中设置 `RERANK_API_KEY`、`RERANK_ENDPOINT`（获准的完整 HTTPS 原生接口 URL）和 `RERANK_MODEL=qwen3-rerank`。`NOODLE_RERANK_ALLOW_CLOUD` 默认 false；只有本机政策与本次 `allow_rerank_cloud=true` 同时许可，且使用旧 `mode=hybrid` 或 `preset=enhanced`，才会把问题及当前授权候选正文发送给重排服务。查询向量化、正文生成和重排许可彼此独立。

HTTP 搜索可传 `{"query":"示例条件","mode":"hybrid","allow_cloud":true,"allow_rerank_cloud":true,"top_k":5}`。服务先取词法和向量各20片，按片段身份去重，以等权RRF k10排列并截取前20片交给重排，再取最终命中；不会先截成5片。两路各20、重排最多20、默认输出5分别控制不同步骤；RRF的k10是排名公式常数，不是候选数。未选择这条路径时，原 hybrid 等权 k60 保持不变。

重排响应保留requested/actual等内部诊断。选择重排后，预算拒绝、最终超时或无效响应都使本次调用失败；旧无preset调用和增强档均不退回未重排候选，不返回可供后续生成的部分命中。权限、版本或外发政策变化拒绝交付，HTTP路径仍在发送前、响应后和最终交付前复核整个候选池。参考计数超过4000 tokens的输入拒绝发送，不静默截断；本地参考计数不等于提供方精确分词或账单。请求保留TLS校验和系统代理、禁止重定向；临时失败的有界重试见第7节。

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

`ANSWER_INPUT_TOKEN_LIMIT=16000` 是配置的模型总窗口参考预算，包含提示和输出预留；`ANSWER_MAX_OUTPUT_TOKENS=1200`、`ANSWER_TIMEOUT_SECONDS=45` 可按实际服务设置。不再按内部引用渲染文本另限6000参考tokens。MCP先保留有界补齐后的原文，再逐次计入实际系统提示、问题、证据JSON、128参考token余量和输出预留；超出配置预算则发送前报 `EVIDENCE_INPUT_TOO_LONG`，不静默丢片或伪装缺证。增强档每个子问单独检查，检查完成后才并行发送。兼容HTTP问答仍按其模型剩余预算组织上下文。结构模式复用已固定的本地参考 tokenizer，v2默认用保守UTF-8字节计数；它们都不是云模型的精确token计费。领域调用可注入 `service.answer_token_counter`。实际提供方用量保留在 `usage`，缺失记 `unknown`。

上下文只合并真实页块/行字符位置重叠，超预算按排名从末尾舍弃完整单元，返回 `context.included_chunk_ids`、`dropped_chunk_ids` 和预算前后参考计数。模型返回带引用编号的 `claims` 和 `evidence_gaps`；服务生成 `answer` 与完整 `citations`，引用固定文件/修订/视图/页行和必要字符范围。运行时验证身份与授权，语义是否真正支持结论仍须评测或人工核对。

`POST /v1/ask-knowledge/stream` 接受相同请求，返回 SSE `progress`，仅在正文完成格式、引用及当前权限/版本检查后发一个 `result`。任一证据撤权、撤回、观测失败、索引或已观察版本变化都会拒绝整份交付；`error` 不携带模型正文。没有证据或完整单元超过预算时不请求生成。此功能不追加搜索、不重新生成或自动修复坏响应，不实现外层Agent Loop；临时传输失败只按第7节有界重试，请求拒绝外发时调用数为零，所有回答接口均需有效客户端凭证。


## 不生成答案的共享证据入口

HTTP `POST /v1/retrieve-context` 一次检索后组装证据，不需要回答模型或生成许可；MCP复用原文组装，fast无生成LLM、enhanced按子问并行选择。HTTP入口保持原契约，不因为MCP变更自动调用规划/筛选。例：

~~~json
{"query":"示例中的适用条件","mode":"lexical","expansion":"adjacent"}
~~~

它返回原始 `retrieval` 与预算后的 `context.units/audit`。`expansion` 仅允许 `none`（默认）或 `adjacent`：Markdown同一保存标题区间、PDF同一物理页及标题位置，前后各至多一个完整段/块。单命中扩展1800参考tokens，不设固定整次上限；可信内部调用方仍可传非负整数预算。原命中优先，邻段不能挤掉原本预算内的独立证据，过长邻段整体跳过。原Top5、分数及定位不改；新增内容用真实span引用，`origin_chunk_ids`标出触发命中，不伪造邻段chunk身份。没有邻段或新增内容已被命中覆盖时，扩展可没有实际增量。

向量/重排仍分别要求已有本机及本次请求许可；这个入口不会隐式调用生成。组装前、后及发生读取错误时复查当前权限、修订和索引状态，包括实际已发送的完整重排池。上下文返回不替外部宿主保证其之后的改写。

`ask_knowledge` 的 HTTP/SSE 现也接受相同 `expansion`，仍最多生成一次，默认不扩展。该入口保留既有G2问答验收和后续必要联调；后续复用其生成适配和校验，建设内外Agent共用的有据合成核心。当前ask未注册MCP，HTTP/SSE/评测保留；新核心及调用方通过验收后才适配或清理旧入口，不重复建设第二套长期生成路径。

评测 `evaluate_answers.py --expansion none|adjacent` 继续使用既有冻结文件协议，记录上下文schema、策略hash、单命中1800边界、可空的总预算及计数器。当前上下文策略为 `fixed-source-context-v3`，固定全局上限为空；旧6000/v2上下文策略只能配合历史代码复现，当前冻结校验会拒绝混用，不能把旧none成绩当新adjacent结果。三层实际证据仅在内部trace取得；正式工具不返回预算前扩展全文。效果与尚未实测项见 [评测说明](../evals/README.md)。


## 历史分数筛选实验的边界

历史MCP两工具适配曾完成阶段一必要验证；当时阶段二33项离线、2项新增 PostgreSQL 测试通过，并已复用旧题与候选缓存完成零生成对照。只在原始 Top5 后筛选：fast 比较余弦分数，enhanced 比较 rerank_score；不增加早期 BM25/向量过滤，本轮候选均有新增事实损失，未获采纳，两档默认保持 off。候选排序、完整重排池和两档算法不因后置筛选改变。

可选分数下限由可信本地配置控制，不是 MCP 模型参数；本轮实验没有选出可上线的数值，保留空值：

~~~dotenv
NOODLE_FAST_MIN_SCORE=
NOODLE_ENHANCED_MIN_SCORE=
~~~

兼容HTTP的空值仍表示off：NOODLE_FAST_MIN_SCORE比较原始Top5余弦score，NOODLE_ENHANCED_MIN_SCORE比较最终rerank_score，按>=保序且无Top1兜底。新MCP fast复用可信配置值，但为空时采用0.60初值，比较符严格>；增强MCP仍只做语义筛选，不套用此旧重排阈值。MCP模型不能传min_score或allow_*，新契约见第7节，修改配置需重启服务。

历史阈值比较轮fast回放150题，enhanced严格子集143题（排除7道翻译回退），最低候选阈值分别造成2题丢4事实、1题丢1事实，当时不满足无损采纳门槛而关闭。当前用户选择fast无生成LLM后，重新用原保存分数严格>0.60复算并采用保守初值；不是推翻旧实验或声称它可靠拒答。新旧事实覆盖与缺证清空结果见评测说明。enhanced阈值保持off。

旧真实资料题已曝光，问答对仅作开发与分组回放；人工语义标注未完成，增强缓存另有7道历史翻译回退。只有 query、完整有序候选池、输入正文/模板及模型指纹一致才复用分数。无对应缓存的新题记待验，本轮不新增向量、重排、真实问答生成或模型裁判调用。离线事实覆盖和格式检查不能证明能可靠识别所有缺证，也不代替最终回答的引用支撑评测。Web/G3 尚未开始。


## 本轮证据服务验证与后续衔接

单工具NoodleKB_Search、原文补齐、Query规划和证据选择在同一轮实现和验证。固定Top5比较补齐前后，固定上下文比较未筛与一次LLM选择，再冻结选择方法比较原query与规划；每项单独记录输入指纹、事实覆盖、误收/误拒、引用、延迟和费用。不额外生成答案，也不缺证补搜。

真实模型调用沿已授权资料及已配服务，费用记录可保留；用户已取消实验预算硬限，只在明确欠费或余额不足时提醒。新题和参考事实由Agent据真实来源构建，明确未经人工金标审核；私人文本和逐题输出不入仓。实测状态见[评测说明](../evals/README.md)。G3再接统一Web和LangGraph，当前不提前实施。


## 检索计时与执行方式

单工具NoodleKB_Search在服务内部记录入口资料准备、规划、检索、原文组织、证据选择及清理耗时，MCP输出仍只有status/results。完整调用包括授权和范围准备，不能提前构造scope后省掉这部分等待。增强检索顶层只记retrieval_seconds墙钟时间，可与其他互不重叠的阶段相加；Embedding/BM25重叠区间的embedding_lexical_wall_seconds及各项work留在detail。work是子任务各自耗时，不能再与wall相加当作用户等待。

### 启动、连接复用与关闭

FileService.start只用公开短句预热本地jieba和参考token计数器，service.warmup_timing单独记录这部分时间；不扫描OWNER语料，不发送云请求保温。BM25仍只保留原有单槽缓存；准备过程细分缓存命中、指纹、分词及PG词流计时。词频减少一次冗余深拷贝，仍为每次请求保留私有副本，不引入LRU或query cache。

Embedding、回答、重排和查询翻译四个provider按需创建HTTPX客户端并复用连接池，标准planner借用TranslationClient的池。FileService.stop只释放数据库启动互斥（DB guard），可再次启动；FileService.close是最终关闭，回收全部provider，包括注入的planning_client。API和拥有云provider的评测入口使用close；启动预热单独计时；首次请求仍可能建连，后续请求才可能复用连接，不能把启动工作藏到查询之外后宣称消失。

### 请求内并行与清理

向量排名仍使用pgvector精确余弦。入口事务把获授权向量直接复制到本连接的临时表，Python只保留chunk/原文身份及元数据；后续只发送查询向量，避免每子问传输整库向量。捕获提交后用autocommit查询；网络等待时没有活动事务。请求成功或失败都在finally删除临时表并释放连接；清理失败使该连接失效，私有临时表不回连接池。

云两档需要数据库用户具备TEMP权限且允许创建临时表，不能把应用连接设置为只读事务；默认本地Docker数据库配置满足。每个云请求在完成前占用一个连接池名额，适合当前单机个人资料规模，不代表已经验证高并发。纯本地BM25不创建向量临时表。

fast不准备不用的BM25词频。enhanced完成许可检查后，由网络worker一次编码≤3个子问的≤6条中英表达，主线程同时逐问计算BM25 L20；向量返回后，主线程再查PG向量V20及RRF前20。之后沿用最多3路并行重排、每问取5及按子问顺序汇合；本轮未做候选一就绪便送重排。内置客户端以只读parallel_safe声明能力：默认HTTP池安全，注入transport须明确声明安全。自定义客户端本身须显式声明parallel_safe=True，否则默认串行且Embedding留在调用线程；不得仅因缺少_transport属性就推断安全。所有客户端仍须正确管理生命周期；任一阶段失败即停止后续处理，等待已启动worker结束后再释放scope。

该轮性能对照当时保持模型、提示、双语单位向量合并、L20/V20、2:3 RRF k10、rerank5和原文1800/6000参考token预算不变，不增加工具或查询缓存，只调整执行顺序、连接复用和本地准备。其后的独立预算修改已取消固定全局6000裁剪，不能把旧耗时当作新策略对照。

各轮性能对照的真实耗时、冻结证据回放和费用见[评测说明](../evals/README.md)，新增优化不沿用旧轮数字。网络波动、批处理服务端差异、首次分词准备单列，不能以缓存回放时间冒充真实提速，也不能把性能优化宣称为召回策略升级。

## 来源笔记保存（G3-A）

本步接收已经写好的Markdown，负责可靠保存，不调用模型生成。原文保持只读；一份原文可以对应多篇笔记，笔记也有自己的历史。保存元数据在PG，当前正文在资料根的notes目录，旧正文复用G1内部快照。尚不支持笔记索引、Atom、YAML导出或Web。

升级前备份并核对可恢复性，再运行上文的 `alembic upgrade head` 并重启服务加载代码；不要删库或删除数据卷。本步验收没有自动重启用户常驻服务。

| 接口 | 权限与含义 |
| --- | --- |
| POST /v1/notes | 本人创建；201返回operation_id、note_id、revision_id、version、relative_path及COMPLETED |
| PUT /v1/notes/{note_id} | 本人提交完整正文和base_revision_id；旧版本不能覆盖新版本 |
| GET /v1/notes/{note_id}?revision_id=... | 按原文的实际修订及解析视图授权读取；省略版本读取当前，指定版本读取历史 |
| GET /v1/note-operations?idempotency_key=... | 本人凭原请求幂等键找回操作；未知键404，不返回正文或内部payload |
| GET /v1/note-operations/{operation_id} | 本人查看状态、错误码及保存回执，不含正文 |
| POST /v1/note-operations/{operation_id}/recover | 本人继续未完成保存；已完成则返回原回执 |
| POST /v1/note-operations/{operation_id}/cancel | 本人取消尚未写入候选且仍可确认原状态的操作；已写候选不能假装取消成功 |

以下是请求结构示意，来源ID要用已同步原文的实际回执替换；使用本人Bearer凭证，不能把凭证写进文档或Git：

~~~json
{
  "idempotency_key": "create-chapter-01",
  "relative_path": "notes/chapter-01.md",
  "title": "第一章笔记",
  "markdown": "# 第一章笔记\n这里是已经准备好的正文。\n",
  "source_file_id": "<原文file_id>",
  "source_revision_id": "<原文revision_id>",
  "source_view_id": "<原文view_id>",
  "source_scope": {"line_start": 1, "line_end": 10}
}
~~~

PDF来源用 `{"page_start":1,"page_end":3}`，Markdown用上面的行段；均从1开始、包含两端，且必须落在实际固定修订/视图内。绑定正确不等于正文内容已经过语义审核。

编辑沿用同一note_id、relative_path及source_file_id，提交全量正文、**新**幂等键和读取时的base_revision_id。source_revision_id、source_view_id及范围可明确更新，旧笔记修订保留旧绑定。同键同请求重放原回执；同键改正文返回IDEMPOTENCY_CONFLICT。普通旧base返回NOTE_VERSION_CONFLICT，外部编辑/替换返回NOTE_EXTERNAL_CHANGE，目标已存在返回TARGET_EXISTS。不要为绕过冲突直接换key反复提交，应先读取并处理变更。

保存失败或首次回执丢失时，保留原idempotency_key，先用上表查询找回operation_id、state和error_code，再按ID查看、recover或在安全条件下cancel。查询只限本人，键长度1–128；同键重试仍有冲突时也能找回这次操作，无需查数据库。未知键返回NOTE_OPERATION_NOT_FOUND。

GET返回身份、当前或指定revision_id、version、title、markdown、来源三元组、source_scope及content_sha256。笔记按提交的UTF-8字节保存并解码，保留开头的U+FEFF，因此返回正文重新编码后的SHA应与content_sha256一致。无权读取与笔记/修订不存在统一返回相同的NOTE_NOT_FOUND、message及404；存储故障仍单独报错。非本人只可读其获授权原文修订/视图所派生的笔记，不能因知道note_id而读到其他版本。默认读取发现未完成保存或外部改动时明确报错，指定历史修订仍从快照读取。

**首版平台范围：** Windows后端使用同一独占文件句柄核对身份和正文、写入及fsync，并持有至数据库提交完成，避免检查后被编辑器替换。目标被占用时返回NOTE_FILE_BUSY。其他平台可以创建和读取，新编辑在保存候选或登记操作之前返回NOTE_EDIT_UNSUPPORTED，原当前版仍可读且不占用路径；已完成幂等请求照常回放。需要重新打开文件的恢复仍受平台限制；没有验证通用跨平台编辑，不自动降级成覆盖。

操作依次为PREPARED（已保存候选与意图）→ FILE_APPLIED（文件写好）→ COMPLETED（版本发布）；冲突保留CONFLICT。恢复核对的是同一个文件对象及其字节，不能只因哈希相同认领外部文件。缺失的已拥有目标、半写或外部修改保留现场，不自动删除或回滚。已写候选优先recover；cancel仅在新建目标仍不存在且未认领，或编辑目标仍为原对象原字节时成立。

已发布笔记和未解决操作按路径及已记录文件身份与原件隔离。笔记在资源管理器改名或移到其他子目录后，扫描先将其排除并给出NOTE_PATH_CHANGED，直接同步也拒绝；当前不自动更新笔记路径，可恢复登记路径后继续使用，历史仍按修订读取。notes目录里未登记的普通Markdown仍可同步。当前不新增MCP工具，原有NoodleKB_Search不变。后续生成工作流和Web会复用本服务；模型发起的风险改写在接入时再绑定具体候选确认。

## 完整课件生成（G3-B首轮）

本步只做“已有完整PDF解析视图 → 一篇笔记”，不从Top-K检索结果冒充读完整课件。先通过G1显式接入并解析；生成提交时固定原文修订、解析视图、物理页、模型及模板配置。每个实质原文块必须归属到一个Atom，必要前提可以作为多个Atom共享的证据；仅明确的页码/页眉等结构块可说明理由后排除。未核对图表、缺页和超预算明确报错。

| OWNER接口 | 输入与返回 |
| --- | --- |
| POST /v1/note-generation | source_file_id、notes内的relative_path、idempotency_key；返回202及job_id/state/source |
| GET /v1/note-generation/{job_id} | 查询状态、活动阶段、错误码和完成后的笔记回执；不返回内部Atom正文 |
| GET /v1/note-generation?idempotency_key=... | 首次请求响应丢失时，用原幂等键找回任务 |
| POST /v1/note-generation/{job_id}/resume | 复核固定输入后排队续跑，或找回已经完成的G3-A回执 |

配置现有ANSWER_API_KEY/BASE_URL/MODEL及明确的NOODLE_ANSWER_ALLOW_GENERATION_CLOUD后，单daemon内一个生成消费者负责推进；普通Python函数和Pydantic负责业务，PG负责记录任务和不可变成功Atom，没有引入LangGraph或第二套任务框架。首轮逐Atom顺序生成，FAILED不会自动无限重试。模型返回未知可重复调用；已验证成功Atom按同输入指纹复用，不承诺模型恰好调用一次。

0008_note_generation新增任务/Atom结果表，并给note_revisions增加服务端生成来源与采用清单。保存仍使用G3-A同一操作记录与文件写入流程；发布后丢回执只回查并核对任务归属，不重复发布。公开笔记保存接口不能自称INTERNAL_GENERATED，人工编辑新修订清空旧生成清单。迁移前需自行按开发库流程备份；本轮只迁移临时测试schema，未升级日常库或重启常驻服务。

生成适配器默认沿用现有AnswerClient配置和发送前输入/输出预算检查。真实短课件演示单独使用32000输入参考预算、6000输出预留、90秒超时，不改仓库默认RAG配置；该样例最大单次输出904个提供方token，不证明长课件也能使用同样预算。

实现入口：generation.py（阶段推进）、generation_jobs.py（持久结果）、generation_contracts.py（覆盖/引用校验）、generation_model.py（现有模型适配）、generation_render.py（Markdown和固定页引用）、generated_publication.py（发布归属），最终进入notes.py/note_operations.py。

本轮尚无取消、局部自动返修、预览审批、全书分章、笔记检索或新MCP工具。Web后置，内置LangGraph个人Agent仍属于后续阶段。

### G3-B可靠性修补与恢复边界

图表回读增加visual_inventory_known：它表示原解析产物包含合法清单，不能用返回的空数组推断旧视图已检查过图。旧视图页回读继续兼容；完整课件生成对未知清单明确报错。

生成服务启动时向同一FileService注入可信运行配置检查；生成续跑与G3-A准备/最终提交共用它。仅未完成的INTERNAL_GENERATED发布需要当前模型/配置和外发许可仍有效，公开人工笔记保存不因此依赖模型。已完成操作验归属后重放回执，不因换模型而抹掉历史。

候选一旦冻结，续跑直接读取原快照，不能重新生成后沿用旧发布键。新候选按原文顺序渲染；旧候选仅允许可证明的排除说明尾序差异，其余正文、采用清单与来源必须精确匹配。不能复验则保留现场并报冲突。

后台消费者将单任务失败与服务不可用分开；调用记录在换attempt/新调用/完成前保留历史。当前调用的usage与Atom采用同一份已绑定记录，未知保持unknown。没有新增数据库表或迁移，不增加自动重试层。

### Section优先规划与版本（Round 02-B）

新任务的内置适配器显式采用section-first-v2：先规划读者要解决的学习问题（Section），再决定每节的写作任务；一次任务可包含多个有稳定编号的正文块。任务逐个执行，成功结果仍保存为不可变Atom。没有固定小节或Atom数量，没有新增并行调度和数据库表。

每个原文Unit有唯一主归属或合法结构排除；shared_unit_ids只是其他任务提供的原文前提，不要求重复写进正文。程序检查引用身份、块编号和覆盖声明，语义是否真正支持结论仍由原文Review和后续质量对照判断。requires_sections表示阅读顺序，不表示要多调用模型或等待前节生成。

原始sections计划保存一次；generation_planning.compiled_atoms只在执行和发布时派生任务。原完整计划仍进入Atom输入指纹，修改计划需新任务，不承诺旧Atom跨计划复用。组装按Section生成导航和标题，按Section/任务/block放入程序定位标记；generation-v2采用清单记录Section与实际Atom的关系。清单中的evidence_ids是该任务允许使用的原文输入集合，实际引用以正文block的evidence_ids为准。

旧无version计划仍按v1执行，旧适配器和profile保持原语义；v1/v2适配器分别拒绝另一版本响应。新模板使运行配置指纹改变，未完成旧任务会明确拒绝续跑，不静默升级；已完成历史回执仍可读取。v2候选必须携带section-first-render-v1，不使用旧候选的尾序兼容。

实现入口新增generation_planning.py，并接入generation_model.py、generation.py、generation_render.py及generated_publication.py；OWNER接口、G3-A发布路径与MCP不变。本轮只通过替身模型、隔离PG和真实材料离线检查，真实新提示的正文质量、视觉理解和自动返修尚未验证，常驻服务未加载本轮代码。

### 图文笔记与阶段恢复（Round 02 C/D）

完整PDF仍是默认入口。MinerU的固定视图提供文字、图块和页码；本地从不可变原PDF渲染整页后，豆包逐图返回interpreted、reference_only或failed。已解释的内容带“视觉模型解释”标记，作为补充证据进入Section规划、写作和Review，不能冒充原文逐字文本。图像判定与后续自审都可能出错，真实质量和已知限制见evals；成功发布不等于所有图意都正确。

图文流程为：固定来源/授权 → 逐页视觉证据 → 学习Section与写作任务 → Atom硬校验及必要的条件复核 → 按Section组装 → 审阅实际Markdown → 至多一次语义定点返修 → 同一G3-A保存服务。范围、计划和配置变化不静默续用旧结果；完成回执仍可历史重放。

配置在进程环境加载。使用VISION_API_KEY/BASE_URL/MODEL及NOODLE_VISION_ALLOW_CLOUD=true启用已配置视觉服务；默认示例不授权。OWNER的POST /v1/note-generation在原三个字段外增加：

| 可选字段 | 默认值与用途 |
| --- | --- |
| allow_visual_cloud | false；本次允许发送固定PDF页图，仍需本机视觉开关为true |
| verification_pages | null；高级物理页核对列表，最多32页，用于补核OCR缺失；不是要求用户选章 |

verification_pages加入生成材料的程序核对项，不改写G1图表清单。必须得到实质解读，不能用reference_only冒充核对成功。来源、页集和许可进入任务输入及幂等校验，改变同键页集会冲突。

写作沿用ANSWER同一端点和模型，但用独立NOTE_GENERATION_INPUT_TOKEN_LIMIT、NOTE_GENERATION_MAX_OUTPUT_TOKENS、NOTE_GENERATION_TIMEOUT_SECONDS，默认262144/8000/120；RAG原预算不变。262144是当前参考计数准入值，不是提供方精确token或上下文规格，仍需按所配模型调整，超限报错而不截断整PDF。视觉有8MiB与2000像素长边等独立限制，图片预留也是参考估计。

新依赖pypdfium2与Pillow随后端锁文件安装，用于本地跨平台渲染。生产取图不依赖本机Poppler，不为每图重复下载MinerU ZIP。复用现有ProviderHTTPClient的连接池、一次瞬时重试与每次发送前许可复核，不叠加SDK默认重试。

**恢复数据。** job.input.material_hash保持基础指纹。视觉成功页存入progress.visual_pages，图片快照读回验证真实字节和SHA；固定材料与这些记录重建effective_material_hash。计划、Atom、候选采用同一有效材料。冻结后缺记录或哈希不符会停止，不重新识别后替换旧含义。无图旧任务保留原材料形状。

计划草稿、最多一轮漏项分配补丁、原Atom草稿、主覆盖修补、逐项缺证判定、Review和发布键均在既有JSONB进度里留账，没有新增表或迁移。成功Atom仍在note_atom_results，不回灌原件索引。缺证复核只选“已有支持/非必要或范围外/必要未解”，不编辑正文；必要未解拒绝。主覆盖修补与全稿语义修补的旧稿、回包、预算各自保留，无法解码的已知坏响应不重复购买，超时等未知结果仍如实留账。

本轮仅新增后端与隔离验收。MCP仍只有NoodleKB_Search，未开放生成写入工具；Web、整书分章、取消、用户预览和笔记索引仍未交付。当前常驻服务未重启，日常库未执行0008，本地代码完成不能等同于用户服务已升级。


### Section默认写作与检查点

Section适配器现在默认先把同一阅读小节的Task合并，内部小标题和block位置保留，主/共享证据去重。只有实际请求输入或必要输出结构超预算才沿原任务边界拆，并把预算原因、旧新block映射与最终plan一并持久化；原文长度不能直接预测笔记输出长度。实际输出截断/坏结构仍明确失败。

接口请求字段没有新增。内部GenerationModel可显式writing_granularity="task"复现实验基线；默认"section"进入独立配置指纹，不混用旧检查点。复用现有成功Atom表，默认一Section对应一个结果，预算拆分后按真实分组恢复。无新迁移、调度器或保存通路。

机制回归通过；真实长课件Task对照完成，Section组第6节漏主证据后被阻断，尚未整份验收通过。服务未自动重启或部署，详见[评测边界](../evals/README.md#g3-b-section默认写作同证据真实对照2026-12-07)。


### 笔记生成当前策略

普通新任务仍默认Section：按阅读小节起草，内部小标题和block保留。全部小节后只做一次建议性内容Review，必要时最多对一个有明确位置的任务修订一次，之后直接输出，不做二次Review。修订失败保初稿；内容覆盖和模型审阅结论不作为交付门槛。初稿仍须具有合法身份、结构和真实来源ID，非法来源正文不会采用。

没有可用初稿的小节，用其固定原文和页码作有界摘录并标待补，后续小节继续；保留所有规划标题。原稿有遗漏/gaps或审阅仍有未解决项，Markdown及manifest明确标注部分覆盖/待核验，不假装完整。COMPLETED只表示已保存。PDF损坏、无合法可读解析、权限或来源版本失效仍明确报错，不编造。

继续使用OWNER授权的已有入口：先由G1登记并完成PDF解析，再提交：

~~~json
{"source_file_id":"已解析PDF的file_id","relative_path":"notes/lecture.md","idempotency_key":"reading-note-unique-key"}
~~~

POST /v1/note-generation返回job_id；GET /v1/note-generation/{job_id}查询，完成后用result.note_id调用GET /v1/notes/{note_id}读取Markdown。图文任务仍需本次allow_visual_cloud=true和本机视觉配置许可。相同输入重用同一idempotency_key不会新增任务或笔记修订；模型、源修订或目标路径改变时不要复用旧键。外部MCP工具没有增加。

新策略版本为single-review-best-effort-v1；旧严格审阅版本保留用于历史兼容，不自动改旧任务或检查点。本轮仅代码和隔离验证完成，常驻服务未重启、日常库未迁移。


### Phase D 视觉并发与 MCP 批量领取

内置视觉用 NOODLE_VISION_CONCURRENCY=1–4 控制，默认 1。完成页单独入检查点，失败或中断只重跑未持久化的页；发出但未持久化的调用可能重复计费。

本地 MCP 有权客户端可以用 NoodleKB_HostVisionClaimBatch（max_pages=2–4）领取同一 H1 任务的下一批固定 PNG。第 0 个响应块是 JSON，其中 pages 的 content_index 指向对应图片。仍用 NoodleKB_HostVisionSubmit 逐页提交各自的 lease_id、input_sha256 和 submit_key；按任意顺序提交，重发采用原回执。用相同 claim_key 和 max_pages 重连只返回尚未提交的图页；租约过期可重新领取未完成页。旧单页接口保留；同一任务不同时占用两种领取方式。单批实际图片原始字节不超过 12 MiB，可能少于请求页数。服务端批量领图不会替宿主并行推理。


### MCP host note candidate protocol

`NoodleKB_HostCandidateStart` uses `host-note-candidate-v2` when the
version is omitted, and still accepts it explicitly. V1 candidate jobs
and their legacy Owner candidate/confirm endpoints are retired; start a new
candidate with a new request key instead of resuming a v1 test job.
The H1 vision evidence tools are unchanged. Candidate creation alone
does not grant publication rights: use the separately authorized
`NoodleKB_HostCandidatePrepare` and `NoodleKB_HostCandidatePublish` tools.

### 工作台资料准备

以下入口限本人。浏览器写入要求同源，启动解析、重试和向量化还需要本次登录已允许云服务。只读客户端不能操作。浏览器会话没有开放原有全库建索引和客户端管理接口。

| 入口 | 作用 |
| --- | --- |
| `POST /v1/workbench/sync` | 复用目录同步，返回处理、撤回、待确认和失败计数及前五个错误。新 PDF 登记为未许可任务，重复同步保留原任务和原许可 |
| `GET /v1/workbench/sources/{file_id}/preparation` | 只读检查修订、默认解析视图、本地切片及当前向量配置的覆盖数量。模型状态依据本机配置，未主动探测供应商 |
| `POST /v1/workbench/sources/{file_id}/preparation` | 传入上面取得的 `revision_id`、`view_id`（待解析时为 null）和 `action`。可选 `parse`、`retry`、`index`、`embed`，一次处理一个固定目标 |

解析走已有 PDF 后台任务，索引沿用单文件发布检查。工作台同一进程内串行受理准备写请求，繁忙时返回 409。重连先查状态，已建好的同版向量可复用。MinerU 支持经系统或环境配置的免认证 HTTP 代理建立 HTTPS 隧道，保留目标主机校验。申请阶段若建连失败，尚未发送请求，可手动重试原任务。发送后回执不明仍需核对，不自动重发。

### 工作台右栏取证

[本机启动器](src/noodlekb/workbench_launch.py)读取根目录 `.env` 和覆盖配置 `.env.local`。它通过 `http://127.0.0.1:5173` 请求随机串，用本人密钥对用途、浏览器来源和随机串做 HMAC-SHA256 签名。浏览器仅收到 60 秒内可用一次的证明，页面立即清除地址片段，再同源提交给 `POST /v1/workbench/launch`。[会话服务](src/noodlekb/workbench_session.py)签发限 `/v1` 的 HttpOnly、SameSite=Strict Cookie。仅供受信任的本机开发环境和单进程 API 使用。

本人登录后同源调用一次 `PUT /v1/workbench/session/models`，提交 `{"cloud":true}` 或 `{"cloud":false}`。未选或仅本地时，服务端拒绝浏览器外发。选择在本次登录的对话、首页检索、改写和 PDF 生成中共用。更改须退出重登。退出不取消已受理的任务。只读用户不能授权，Bearer 调用和 MCP 配置独立。下表是请求字段，浏览器根据登录选择和档位填入。

`POST /v1/workbench/chat/turns` 的常规原文问答直接调用与 MCP 相同的 [G2 证据服务](src/noodlekb/rag_search.py)。右栏先解析为当前获权的文件、修订和视图，随检索条件下推。每次外发前复核轮次与选区，返回后只把筛选通过的固定位置和摘录用于回答。MCP 继续按客户端配置和请求起点快照授权。首页发现与兼容 HTTP 搜索保留原接口语义。

| 取证方式 | 请求与外发范围 |
| --- | --- |
| 未授权云检索 | 省略 `preset` 且 `allow_query_cloud=false`。本地词法取证。生成回答仍需独立许可 |
| Fast | 本人设置 `allow_query_cloud=true`，可省略 `preset` 或传 `fast`。仅原问发给向量服务，严格阈值后在 Top5 内去重 |
| Enhanced | 本人显式传 `preset="enhanced"` 并允许 `allow_query_cloud`、`allow_rerank_cloud` 和 `allow_generation_cloud`。规划原问，编码子问，对候选正文重排，结合标题、相对路径等判断证据。服务端还要分别配置并允许向量、规划、重排、生成 |

显式选择云档位但缺少授权或向量索引时会报错，服务失败不会自动换档。涉及历史的改写只走本地词法。精确读页、找笔记和单节改写不借用问答的云检索许可。右栏的 `result.retrieval.status` 表示检索结果，`complete` 表示有切片的资料是否都有向量索引，最终回答状态单独判断。Fast 有命中仍可能只答出一半。Enhanced 仅部分支持或索引覆盖不全时，有据回答最多标为部分支持。

### 从工作台对话提交单篇 PDF

本人在 `POST /v1/workbench/chat/turns` 的 `selected_sources` 指定一份当前 PDF 并发送“生成笔记”。读取轮次得到 `generation_ready` 时，`result.generation` 包含固定来源、显示路径、`turn_id`、`key` 和可空的 `job_id`。这是对话终态。目录、全库和多选都不能代替明确选择。

用户确认后向 `POST /v1/note-generation` 提交原有文件、相对路径、文档类型、预览哈希和图像许可，另传 `chat_turn_id=turn_id`、`idempotency_key=key` 和 `allow_text_cloud=true`。服务保留 `chat-gen:` 前缀用于此入口。新任务校验原文修订和解析视图，预览过期或路径占用时拒绝。未受理可改正设置。受理后，同键同参数返回原任务，换参数返回 409。丢失回执可用原键查询，或重读轮次取得任务 ID。只有已完成且同时有 `note_id`、`revision_id` 才能打开正式笔记。

### 在同一对话接着修改笔记

使用同一 `thread_id` 和新的 `client_turn_id`，本人授权模型后发送“第二节改短”。`selected_sources` 可为空或仅含对应的同版来源。显式 `edit_target` 优先。没有显式目标时只看本对话最近 50 轮的生成完成回执和已确认保存回执，按笔记身份合并。多个候选、目录、全库或多选均需澄清。草稿和待确认提案不能作为新版本。确认后可说“继续精简这一节”。这里只识别直接的单节修改指令。

序号按正文二级标题计数，跳过“快速导航”和“原文处理说明”。带子节、图或复杂块的目标仍受单节编辑限制。生成清单或同节上次确认的证据可指向唯一物理页时，程序可先回读该页。显式指定页码时交给原有编辑工具选择。每次都要取得本轮证据，不能凭历史正文保存。新版或来源已变需重新选择。

轮次 `result.task` 记录接续来源或澄清原因，`result.trace` 记录动作、选择方、执行前预算、结果类别、模型调用和实际发送次数。四步上限包含程序定位、取证和提案。模型调用与 HTTP 发送可因重试或发送前拒绝而不同。预览仍需通过 `edit-decision` 确认，保存回执含 `operation_id`。重读同一轮只恢复记录，中断不会自动重放模型。
