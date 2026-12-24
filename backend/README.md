# NoodleKB 后端

首次试用请从[快速开始](../docs/QUICKSTART.md)进入。这里说明单进程 FastAPI 服务的配置、授权与恢复方式。运行范围和实测结果见[技术选型记录](../docs/TECHNICAL-SELECTION.md)与[评测说明](../evals/README.md)。

| 使用场景 | 阅读入口 |
| --- | --- |
| 准备原文、建立索引、管理文件 | [项目与图谱](#项目与图谱) · [工作台资料准备](#工作台资料准备) · [原件整理](#原件整理) · [固定引用的位置规则](#固定引用的位置规则) |
| 配置外部检索 | [配置 MCP 客户端](#配置mcp客户端) · [检索策略](#两档在mcp内部怎样执行) · [检索计时](#检索计时与执行方式) |
| 生成与保存笔记 | [笔记生成当前策略](#笔记生成当前策略) · [保存与恢复](#来源笔记保存g3-a) |
| 连接 Web | [登录和取证](#工作台右栏取证) · [提交生成](#从工作台对话提交单篇-pdf) · [接续修改](#在同一对话接着修改笔记) |

## 1. 环境与配置

后端使用 Python 3.12+。uv 按 [uv.lock](uv.lock) 安装依赖。[Compose](../compose.g1.yml) 运行 PostgreSQL 16 与 pgvector。迁移 `0006_chunk_embeddings` 启用 vector 扩展，保存 1024 维向量。

如果已按[快速开始](../docs/QUICKSTART.md)运行 [init_demo.py](../scripts/init_demo.py)，脚本已创建独立的 Compose 项目名、根目录 `.env` 和公开样例。可直接启动开发数据库。若选择手工配置，请将仓库根目录的 [.env.example](../.env.example) 复制为 `.env`，在本机填写以下项目。已有环境请保留原配置。

| 配置 | 作用 |
| --- | --- |
| NOODLE_DB_PASSWORD | 新项目开发数据库的密码；Compose 使用 |
| NOODLE_DATABASE_URL | 后端连接地址，用户名为 noodlekb、数据库为 noodlekb_dev；密码与上一项相同，默认本机端口15432 |
| NOODLE_OWNER_KEY | 本人调用接口的凭证，至少32个随机字符；不要给外部 Agent 当通用凭证 |
| NOODLE_KNOWLEDGE_ROOT | 允许读取的资料目录 |
| NOODLE_DATA_DIR | 内部快照目录，用来保留旧内容；不要与资料目录相同 |
| MINERU_API_TOKEN | 选填，写入仓库根忽略的 .env.local，仅用于请求 MinerU；无凭证时可登记任务，任务留在 QUEUED |

模板不含可用密码。数据库密码与连接地址中的密码需要一致；若密码含有特殊 URL 字符，需先做 URL 编码。可以使用随机生成的字母、数字、连字符和下划线，减少手工配置出错。

后端服务从 `backend` 目录启动，下文的 Compose 与安装命令从仓库根目录开始。手工配置时需先在仓库根目录创建 `knowledge` 文件夹，放入公开样例 [guide.md](../evals/fixtures/g0/source/guide.md)。业务资料建议单独放在仓库外。一个数据库绑定一对资料与快照目录，切换到其他目录请使用单独的数据库。

Windows 路径包含空格时请加双引号，并使用正斜杠，例如 "D:/My Knowledge"；这样环境文件解析器不会把反斜杠误认为转义符。

## 2. 先启动独立的开发数据库

在仓库根目录执行以下命令，等数据库状态变为 `healthy` 再执行迁移。

~~~powershell
docker compose -f compose.g1.yml up -d --wait db
~~~

此 Compose 文件仅启动数据库，默认监听 `127.0.0.1:15432`。同一台机器上相同项目名会复用已有卷，开发前请核对目标库。修改 `.env` 中的密码不能更改已初始化数据库的密码，请勿删除数据卷来排查连接问题。

## 3. 安装、迁移，再启动

新库可直接运行以下命令。升级已有库前，先停止 API，备份数据库、原件与快照，核对连接和恢复方式。

~~~powershell
Set-Location backend
uv sync --locked --group dev --python 3.12
uv run --no-sync --env-file ../.env alembic upgrade head
uv run --no-sync --env-file ../.env alembic current
uv run --no-sync --env-file ../.env uvicorn noodlekb.api:create_app --factory --host 127.0.0.1 --port 8000
~~~

打开 [健康检查](http://127.0.0.1:8000/health) 确认服务已响应。若使用浏览器，请在另一个终端按[工作台说明](../web/README.md)启动 Web，然后通过仓库根目录的 [Open-NoodleKB.cmd](../Open-NoodleKB.cmd) 登录。该入口只负责登录，要求 API 和 Web 已启动。

当前 [Alembic 迁移目录](alembic/versions) 的唯一头版本是 `0021_agent_checkpoints`。0013、0014 支持独立笔记和共享导航，0015、0016 引入项目及项目对话，0017 保存外部项目整理计划，0018 保存项目笔记概念，0019 增加 MCP 专用凭证、授权策略、审批和调用记录，0020 保存项目根目录、身份和移动权限，0021 增加 Agent 轮次恢复字段和 PostgreSQL 检查点。升级请按[备份与升级](../docs/WORKFLOWS.md#备份与升级)操作。迁移不会解析原件、向量化或发送旧笔记。

### 项目与图谱

[项目](src/noodlekb/project_scope.py)可绑定不重叠的本机普通目录。本人在 `GET /v1/workbench/projects` 查看位置，向同一路径 POST 仅含 `directory`（本机完整文件夹地址）的 JSON 对象 即可打开或创建目录。路径相同时复用原项目并校验绑定身份。新项目用文件夹名作为显示名，同名时自动加序号。工作区仅作为历史分组字段保留。旧的显式 `bind` 和 `create` 调用仍各自保留原有语义。旧接口的 `prefix` 仍限于资料库的 `sources` 下。Windows 版通过 `POST /v1/workbench/projects/pick-folder` 调用同机原生窗口，未安装 Tk 时可粘贴地址。通过 `PUT /v1/workbench/projects/{project_id}/permissions` 传布尔值 `allow_moves` 修改整理权限。

外部目录按稳定的 `sources/项目名-短标识` 逻辑路径接入，实际绝对路径只提供给本人工作台。MCP 目录授权使用工作台列出的逻辑路径。普通资料库同步不扫描外部目录，新增资料后在项目里重新准备。外部原件的移出与恢复在该目录的 `.noodle/withdrawn` 内同卷进行。生成的笔记、配图和快照沿用原资料库与数据目录。项目相关路径以下均相对 `/v1/workbench/projects/{project_id}`。

| 路径 | 使用与恢复 |
| --- | --- |
| [POST /runs](src/noodlekb/projects.py) | 传 `request_id` 和 `action`。`preview` 只盘点文件名。`prepare` 同步后按授权解析、分类和建索引。`allow_cloud` 默认关闭，`organize` 默认开启，保留原位置请显式设为 `false` |
| GET /runs 或 GET /runs/{run_id} | 看任务与逐项报告。`partial` 或 `interrupted` 的准备任务可用新请求号提交 `action="resume"` 和原 `run_id`。回执丢失时用原请求号和原参数重发，不另建任务 |
| [POST /files](src/noodlekb/project_files.py) | `import` 仅为导入的单份文件启动准备。`remove` 须先预览，再用摘要确认。已共享或已授权的原件不能直接移出。GET 列出已移出项，`restore` 可恢复到未被占用的原位置 |
| [GET /graph](src/noodlekb/navigation.py) | 本人查看项目关系，无需共享。共享主题按当前修订、视图与可见原文内容去重，至少两份独立原文才显示 |

[项目对话](src/noodlekb/project_chat.py)继续使用 `POST /v1/workbench/chat/turns`，传 `project_id` 限定范围。`GET /v1/workbench/chat/threads?project_id=…` 读取本人的项目线程。项目任务的阶段、移动与索引结果按 `run_id` 读取，不能从对话文字推断完成状态。

[项目概念](alembic/versions/0018_note_concepts.py)按正式笔记修订保存。原件移出、换版或撤回后，旧记录不再贡献别名和计数。

本人可在工作台「图谱 → 列表」逐篇补提取，调用 `POST /notes/{note_id}/topics`。下列[维护操作](src/noodlekb/concept_api.py)需本人 Bearer 凭证，MCP 不开放图谱工具。

| 请求 | 效果 |
| --- | --- |
| `GET /concepts` | 读取当前项目概念和按笔记修订列出的归属，含只有一份来源的概念 |
| `POST /concepts/review` | 明确传入 `{"allow_cloud":true}` 后，按权限发送名称、定义和候选别名。单次项目最多 40 项，向量筛出至多 12 对供模型复核。仅返回建议和用量，不改归属 |
| `POST /notes/{note_id}/concept-identity` | 提交 `note_revision_id`、`concept_id`、`target_id`，将本条关联移到当前项目中另一概念。目标为 `null` 时拆分。当前修订已变化会拒绝 |

## 4. 接口怎样使用

| 接口 | 作用 |
| --- | --- |
| GET /health | 仅报告服务存活，不返回资料或路径 |
| POST /v1/sync-markdown | 提交 relative_path，例如 guide.md，记录这次读取的内容版本 |
| GET /v1/files | 查看已经记录的资料 |
| GET /v1/files/{file_id}/read | 回读选定资料；可带 revision_id、view_id、line_start 和 line_end |

直接调用 HTTP API 时，除健康检查外要通过 `Authorization: Bearer <凭证>` 认证。读取和搜索可用授权的客户端凭证，同步、解析授权及建立索引等管理操作需要本人凭证。浏览器只在明确允许的路由使用[工作台会话](#工作台右栏取证)。不要把本人密钥放入前端代码、日志或公开文档。

同步没有改变的内容应复用当前版本；修改正文后保留旧内容，按旧 revision_id 仍能读回。单份接口处理明确路径，也可用本人专用目录同步扫描受管范围，不扫描整台电脑。记录下来的版本表示本次已经读取的内容，不保证尚未同步的外部修改已经被发现。

revision_id 固定内容版本，view_id 固定当时的解析结构。只传 view_id 时同时读取它绑定的源版本；同时传两者必须匹配，也必须属于请求的文件。未知或不匹配视图返回404；空版本或空视图参数返回422，不能把空串当成省略。

没有指定视图时，先选择该修订的当前解析规则；若只有一份旧规则结果，也兼容回读。存在多份旧结果且没有当前规则时返回409，要求明确选择。新解析规则不会覆盖旧视图，历史引用应保存并传入 view_id，以免标题结构随规则升级改变。

更新代码后，可按旧修订和视图回读。下次显式同步才会按新规则生成需要的新视图。若已有双视图，不要直接退回早期只允许单视图的读取代码，应保留兼容读取逻辑再评估回退。

### 原件整理

以下路径以 `/v1/workbench/organization` 开头，要求本人身份。浏览器沿用工作台同源会话。外部 MCP 客户端使用单独的[项目委托工具](#可选的项目内文件整理)，不能借用本人身份执行全库整理。

| 方法与相对路径 | 用途 |
| --- | --- |
| `POST /preview` | 传入 UUID 格式的 `request_id`，可选 `prefix`、`file_ids`、`intelligent` 或 `share_client_id`。默认只预览已登记的 `00_inbox`。计划号即请求号，重复请求复用结果 |
| `GET /plans/{plan_id}` | 查询原计划、逐项状态和回执，刷新不执行写入 |
| `POST /plans/{plan_id}/assign` | 传新 `request_id`、`file_id`、清单内的 `destination` 和可选的 `filename`。本人改选或指定新名称，生成单项计划待确认。原批次该项失效，涉及共享需重新确认 |
| `POST /plans/{plan_id}/execute` | 仅提交原计划可执行的 `file_ids`。共享提案还须本人核对客户端、来源修订与关联笔记版本并显式提交 `confirm_share=true` |
| `POST /plans/{plan_id}/reject` | 取消未执行的项，已完成的移动与授权保持不变 |
| `POST /agent` | 传 `request_id`、`text`，可带当前 `prefix` 和 `plan_id`。只有明确指令触发普通归位，问答和笔记任务沿用原入口 |

[目录清单](src/noodlekb/organization_plan.py)只接受 `00_inbox` 和 `sources` 树下已登记的普通 Markdown、PDF 原件。不从资料中执行脚本或读取规则，不整理受管笔记。`intelligent=false` 的本地预览与“按规则整理收件箱”只用前缀，目标仍为四个已存在的一级目录。默认前缀为“课程- / 课件- / Lecture”“论文- / Paper”“书籍- / Book”“项目- / Project”。

`intelligent=true` 或已授权会话的“整理收件箱”走[自主规划](src/noodlekb/organization_graph.py)，覆盖所有符合条件的候选。按需把整理目标、分类目录名、文件名、标题和必要摘录提供给已配置的模型。每份读开头最多 900 字，可再取一段，PDF 限物理前两页。未解析的 PDF 仅凭文件名不能自动移动。分类依据必须来自本次固定版本。多个候选属于相同大类时，可用标题和已核实依据统一主题。复核不能提升未决项或改写第一层类别。模型可提出一个新子目录名，服务核对后绑定已存在的父目录，限制在 `sources` 下最多三级分类。预览不建目录。执行时若目录已建而移动失败，会保留空目录。

每次智能规划上限为 24 次模型调用、24 次真实发送和 120 秒活动时间，含补读、占用调整和主题复核。超出时间的分类结果不采纳，网络调用本身不保证严格墙钟中断。目录发现最多保留 64 个候选（包括根）。逐份规划在开始下一份前为主题复核预留一次调用。补读、重试等仍可能用尽预算。若模型异常、用尽预算或复核失败导致中断，未复核的分类降为 `review_pending` 建议，不能直接批量移动。响应格式、无效目录、引文缺失、长度异常和原文未命中分别提示。

`remaining_count` 表示 `pending_classification` 项的数量。本人在授权会话向 `POST /agent` 发送“继续整理剩余资料”、原 `plan_id`、新的 `request_id`，可选择传相同的 `prefix`。新一轮只预览原计划未处理的资料，重新核对身份、路径、修订与解析视图，不包含新增文件、已判定项或共享提案。核对后再执行。通过 `previous_plan_id` 与 `next_plan_id` 回查相邻批次，同一请求回读原结果。已受理的操作从对应计划查回执。刷新或切换批次不发起新推理。

[移动服务](src/noodlekb/organization_operations.py)使用计划号与文件 ID 标识一次操作。每项独立提交，逐项重验身份、内容、规则、授权与占用。Windows 同卷移动不覆盖、不静默更名。已受理的 `PREPARED` 从原计划核对，`COMPLETED` 表示已登记，`CONFLICT` 需排除冲突后重新预览，`NEEDS_REVIEW` 保留现场及路径供人工核对。不要删除记录或盲目重新移动。中断的模型规划不会因查询自动重发。

## 5. 云服务、PDF 解析与开发检查

仅本地阅读、目录同步和关键词检索无需配置模型。新启用的外部服务需要相应的凭证、网络地址和许可。请从[配置模板](../.env.example)核对变量名，不要把真实凭证写入模板。

| 我要使用 | 要准备的服务 |
| --- | --- |
| 解析 PDF | MinerU 令牌和发送原件的许可 |
| 原文 Fast 取证 | [向量服务](#配置向量服务)、已发布的向量索引和查询向量许可 |
| 原文 Enhanced 取证 | Fast 所需条件、查询规划（`QUERY_TRANSLATION_*`）、[重排](#显式选择重排)、回答模型及相应许可。MCP 另需增强档位和证据外发权限 |
| 生成回答、修改建议、模型分类 | `ANSWER_*` 配置与 `NOODLE_ANSWER_ALLOW_GENERATION_CLOUD=true`。右栏的原文取证另按档位检查 |
| 从 PDF 生成笔记 | 固定的 PDF 解析结果、回答模型与生成许可。外部视觉处理另需 `VISION_*` 配置和图像许可，详见[生成策略](#笔记生成当前策略) |

浏览器另需在登录时选择模型许可。若已配置外部服务，在 `backend` 目录启动 API 时同时加载根目录的 `.env` 和 `.env.local`。

~~~powershell
uv run --no-sync --env-file ../.env --env-file ../.env.local uvicorn noodlekb.api:create_app --factory --host 127.0.0.1 --port 8000
~~~

凭证只在启动时读取。更新后重启服务并重新登录。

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

完成依赖安装后，可在 `backend` 运行与[应用检查工作流](../.github/workflows/application.yml)相同范围的离线测试，无需数据库或云服务凭证。

~~~powershell
uv run --no-sync pytest -q tests/test_hybrid.py tests/test_embeddings.py tests/test_lexical_tokens.py tests/test_workbench_chat_evidence.py tests/test_part_retrieval.py::test_duplicate_pdf_text_is_removed_before_rerank_within_each_route_only -k "not pg"
~~~

运行数据库集成测试需单独配置 `NOODLE_TEST_DATABASE_URL`，指向允许创建临时结构的本机测试库，数据库名须含独立的 `test` 字段，例如 `noodlekb_test`。不要使用日常库或 Compose 默认的开发库。配置后可用 `uv run --no-sync --env-file ../.env pytest` 运行测试。未配置时数据库用例会跳过。

资料默认 PRIVATE。本人管理资料，客户端读权限定到已授权的修订和解析视图。外部归类与新建笔记还需单独委托。本地 HTTP 端口监听 127.0.0.1。

## 6. 手动同步整个资料目录

本机服务启动后，用本人凭证向 `POST /v1/folder-sync` 发起无请求体的调用。扫描范围来自 `NOODLE_KNOWLEDGE_ROOT`。它会登记 Markdown 和 PDF，跳过内部目录、配置的数据目录和链接。该入口和单文件同步共用保存版本的逻辑。

结果中的 `files` 给出相对路径、文件和修订编号及 `outcome`。新文件为 `created`，同一文件的新修订为 `updated`，版本复用为 `unchanged`。PDF 另有任务编号，新版本需要独立授权。

`unsupported_file_count` 只统计发现的不支持格式的普通文件。部分目录或文件处理失败时，`status` 为 `partial`，逐项原因在 `errors`。明确的移动和撤回分别见 `moves` 和 `withdrawn`，需要等完整扫描再确认的路径见 `pending_paths`。

撤回后，资料退出默认列表。本人可指定历史修订或视图回读本地快照。已登记的文件变得不可读时，列表显示 `OBSERVATION_FAILED`。重新同步成功后清除错误。

从旧版升级时，先停服务，用原有资料根和快照目录配置运行迁移，再启动后台。一个 PostgreSQL 资料库绑定一对目录。若要使用另一套目录，使用另一套数据库配置。移动、撤回和任务授权验收见 [评测与验证范围](../evals/README.md)。

## 7. 客户端授权和 MCP

MCP 通过 Streamable HTTP 连接同一后端，默认地址为 `http://127.0.0.1:8000/mcp/`。请求使用专属 MCP Bearer 凭证。浏览器 Cookie、本人密钥和普通 HTTP 客户端凭证均不适用。原文需先同步、解析并显式建索引。正式笔记可单独按标题和正文在本地查找。

| 本人管理接口 | 请求 |
| --- | --- |
| POST /v1/clients | client_id，返回 HTTP token。显式传 `issue_mcp=true` 时另签发独立 `mcp_token`，来源笔记另须 `allow_mcp_notes=true` |
| PUT /v1/clients/{client_id}/grants | file_id、revision_id、view_id及allowed，授予/撤销精确组合 |
| PUT /v1/clients/{client_id}/enabled | enabled，整体启用/停用客户端 |

凭证仅存本地私密配置。首次授权前在原目录成功同步确认身份；授权旧修订不自动开放新修订或其他视图，移动后授权指向原ID，旧路径新文件不继承。HTTP `GET /v1/files` 保留prefix/limit/offset分页；`GET /v1/files/{file_id}/read` 保留固定修订、视图及页/行读取，并继续实时授权。

静态配置的基础工具为 [NoodleKB_Search](src/noodlekb/mcp_server.py)。`query` 必填，长度为 1～512 字符。`prefix` 可按资料根相对路径限制来源目录或文件，例如 `courses/ml` 或 `courses/ml/SVM.pdf`。它不会扩大权限，也不会触发扫描或建索引。

| target | preset | 返回内容 |
| --- | --- | --- |
| `sources`（默认） | `fast` 或 `enhanced`，省略时按客户端默认档位 | `preset`、`status`、`questions`、`results`。片段附带原文、问题编号、相对路径与固定引用 |
| `notes` | 必须省略 | `target`、`status`、`results`。本地查询授权笔记的当前版本，返回笔记编号、修订、标题、文本、位置及对应来源 |

原文命中时会收到类似以下内容的结果。

~~~json
{"preset":"fast","status":"matched","questions":["原问题"],"results":[{"text":"真实原文","question_ids":[1],"source_path":"sources/example.pdf","source_ref":"固定修订、解析视图及页码引用"}]}
~~~

无结果仍返回preset/questions、status=no_results及空results；未执行规划时questions=[原问]。fast只有matched/no_results，matched仅表示粗筛有返回结果；enhanced保留matched/partial/no_results，分别对应模型判断全部/部分支持及空结果。字段格式统一，状态集合按档位区分；不返回supports、内部selected_ids、missing、分数或答案。故障走错误通道，不伪装缺证。

MCP 未注册 `read_source`。宿主可将 `source_path` 映射到自己的资料根，用自己的工具打开当前磁盘文件。精确历史回读由内部服务与受限 HTTP 提供。`source_ref` 使用 `noodlekb://sources/{file_id}/revisions/{revision_id}/views/{view_id}?page=8` 格式，Markdown 用 `line_start`、`line_end`。引用本身不授予读权限。

### 配置MCP客户端

升级前先备份并执行数据库迁移，确认到达 `0021_agent_checkpoints`。原 HTTP 令牌保持原 HTTP 用途。迁移不会自动签发 MCP 凭证。建议在工作台用新编号重新授权，停用不再需要的旧客户端。

1. 本人在对话首页左下打开「外部授权」，选择「新建客户端」。每个宿主使用不同的编号。只选需要的能力、项目及资料版本。将一次性令牌保存到宿主的私有环境变量。轮换会立即使旧令牌失效，撤销会停止访问并使待办失效。重新启用时保留授权清单，签发新令牌。
2. 在宿主添加 Streamable HTTP 地址和环境变量名。以下为本机 Codex 配置示例，勿把密钥写入项目或聊天。

```toml
[mcp_servers.noodlekb]
url = "http://127.0.0.1:8000/mcp/"
bearer_token_env_var = "NOODLE_MCP_TOKEN"
```

3. 刷新宿主工具列表。服务逐请求检查身份及具体操作。变更工作台授权无需重启。检索前固定本次允许的资料，已开始的请求仍可在原快照内完成。宿主另有的文件系统权限不受 MCP 管理。只向可信宿主开放原文和图片。
4. 允许目录包含其所有子目录，排除目录优先。允许列表为空时采用全部已勾选资料。目录条件与文件、修订、解析视图取交集。来源笔记沿用原件的目录范围，还须开启来源笔记查询。文件管理另须委托项目。默认 `apply` 返回待确认申请，本人批准后立即执行。显式预授权自动执行时才免确认。移动目标也应在授权目录内。
5. `NoodleKB_RequestAccess` 可申请单项能力，不能扩大目录或新增资料。只有本人能批准。授权变化会使旧计划和未处理的申请失效。审计页显示最近 100 条调用与管理操作，记录操作名、结果和耗时，不存参数、令牌或文档正文。审批提案另行保存待核对内容。
6. `NoodleKB_EditNote` 支持 `read → propose → status`。从笔记搜索取得 `note_id`，读取当前修订。提案需提供 `note_id`、`base_revision_id`、`request_key` 和唯一匹配的单行正文 `before`、`after`。本人批准后复用原笔记的版本保存。通过 `approval_id` 查回执，以新修订为准。不能修改独立笔记、链接或图片。

**静态接入**。以下名单适用于通过本人 API 配置的静态客户端。工作台新建的客户端由工作台单独管理。静态 MCP 与 HTTP 凭证各自限定入口，同一客户端共享资料范围。已单独授权的静态文件管理沿用原先的直接执行方式。本地可信配置 `NOODLE_MCP_CLIENT_PROFILES` 以 `client_id` 为键。MCP 原文检索只接受 `fast` 和 `enhanced`。未配置时默认 Fast。下面的示例保留默认关闭的正文外发许可。

~~~dotenv
NOODLE_MCP_CLIENT_PROFILES={"codex-reader":{"allowed_presets":["fast"],"default_preset":"fast","allow_evidence_cloud":false}}
~~~

明确允许云证据服务时，可配置：

~~~dotenv
NOODLE_MCP_CLIENT_PROFILES={"codex-reader":{"allowed_presets":["fast","enhanced"],"default_preset":"fast","allow_evidence_cloud":true}}
~~~

`allowed_presets` 仅接受 `fast` 和 `enhanced`，`default_preset` 必须在其中。`allow_evidence_cloud` 默认关闭，仅增强模式需要。未配置的客户端默认使用 Fast，仍需要资料授权与查询向量许可。含 `local_bm25` 的旧配置需人工迁移，显式选择未获准的档位会返回错误。配置变更后重启服务，必要时在宿主刷新工具列表。

可选的宿主笔记工具按客户端 ID 分别启用。三个环境变量 `NOODLE_MCP_HOST_VISION_CLIENTS`、`NOODLE_MCP_HOST_CANDIDATE_CLIENTS` 和 `NOODLE_MCP_HOST_PUBLISH_CLIENTS` 均使用逗号分隔的名单，默认留空。候选客户端必须已获视觉许可，发布客户端还需候选许可。名单不会替代对具体来源的授权。详情见[宿主候选与发布](#mcp-host-note-candidate-protocol)。

### 可选的项目内文件整理

`NOODLE_MCP_FILE_PROJECTS` 默认为 `{}`，此时不注册 `NoodleKB_ManageFiles`。若要授权，在本地配置客户端与实际项目 ID 的映射，例如 `NOODLE_MCP_FILE_PROJECTS={"codex-demo":["<项目ID>"]}`，替换占位符后重启服务。每份来源还须独立授予该客户端固定文件、修订和解析视图的读权。项目授权允许外部宿主读取这些资料的标题和短摘录，并在项目内执行归类。只应授权可信的宿主及其模型。

| `action` | 参数和返回 |
| --- | --- |
| `inspect` | 不传项目时列出委托项目。再传 `project_id` 列出项目内获权资料，按 `next_offset` 传入 `offset` 翻页。宿主将摘录当作资料，自行判断分类。 |
| `plan` | 传 `project_id`、本次唯一的 `request_key` 和 1 至 20 个 `moves`。每项含原样返回的 `file_id`、`revision_id`、`view_id` 及宿主选择的单级目录名 `category`。返回计划与摘要，原件保持原位。 |
| `apply` | 用户已要求执行时，传 `project_id`、原 `plan_id` 和 `digest`。服务逐项复核并移动，仅在项目内按需建目录，保留原名，禁止覆盖、删除和扩大共享。 |
| `status` | 传 `project_id` 和 `plan_id` 读取逐项回执。只将 `COMPLETED` 计入已移动数量。中断后核实原计划，可用原参数重试；批量移动逐项落盘，可能只完成一部分。 |

本人在工作台「外部任务」按项目核对移动回执、候选稿状态和正式笔记。

### 两档在MCP内部怎样执行

Fast 需要查询向量许可和兼容向量索引。Enhanced 还需 `allow_evidence_cloud=true`、回答服务与全局生成许可、`QUERY_TRANSLATION_*` 规划许可及重排许可。模型不能通过请求授予任何外发权。

增强档结果示意（问题编号从1开始，模型不分配题号）：

~~~json
{"preset":"enhanced","status":"matched","questions":["第一个子问","第二个子问"],"results":[{"text":"真实原文","question_ids":[1,2],"source_path":"sources/example.pdf","source_ref":"固定版本及位置引用"}]}
~~~

- Fast 对原问题编码一次，向量取 Top5。核对固定来源并按严格大于阈值过滤，在五条内去重，再有界补齐原文，返回 0～5 段。不从第六名补位，不调用生成模型。`questions` 只包含原问题，`question_ids` 为 `[1]`。
- Enhanced 一次规划最多 3 个子问及双语表达。每问取 BM25 前 20 和双语合并向量前 20，用词法与向量权重 2 比 3、k=10 的 RRF 融合取前 20。各子问去重后再重排取 5，补齐原文并最多三路并行选证。程序关联问题编号并合并重复结果，最多交付 15 段。
- 两档都只去掉同一文件、修订、视图、PDF 物理页内文本完全相同的重复项，跨页命中仍保留。

MCP fast的默认0.60按 `score = 1 - cosine_distance` 比较，严格大于，恰等于也剔除。`NOODLE_FAST_MIN_SCORE`可由可信配置覆盖；留空时MCP采用0.60，兼容HTTP仍保留空=off和>=的历史规则，不修改旧评测阈值。原始Top5固定来源错误会明确报错，不因低分被隐去。该初值仅有v4/1024、900/135旧真实语料的权衡证据，换Embedding或资料需重新校准。增强每路LLM判断留audit，wire透传现有聚合matched/partial，并将内部no_match映成no_results；题号由代码从supports映为question_ids，fast仍只有两状态。

原文组织补齐命中所在Markdown结构段或PDF块，固定同一修订/解析视图，Markdown不跨标题、PDF不跨页；单命中扩展1800参考token，不设固定全局总量裁剪；各次实际筛选消息在发送前检查配置预算。原始独立命中优先，合并真实位置重叠，不默认整章读取。相同源快照在请求内缓存，模型调用前数据库快照事务已关闭。

入口一次捕获获准chunk、版本、路径和兼容向量，整个请求复用；撤权/资料更新从新请求生效，在途请求沿初始范围完成。HTTP旧search/context/ask保留实时复查和旧输出，不会因MCP迁移自动调用规划/证据模型；后台写入仍在发布前核对当前权限与版本。

### 提供方失败与有界重试

Embedding、回答（含规划、证据判断和旧ask）、重排、旧查询翻译四个客户端的提供方请求，遇临时网络、超时、限流或HTTP 502/503/504时最多重试一次。短等待有上限，原请求timeout预算限制第二次发送是否启动，返回时已超预算的结果不交付。HTTPX同步IO使用连接、读写等阶段超时，不能保证按总墙钟时间强制中断或固定总等待。每次发送前重新检查外发许可和预算；资料授权仍遵循上述MCP入口快照或HTTP实时检查规则。

鉴权失败、参数错误和坏响应不重试；只有明确的提供方计费码或HTTP 402才提示计费阻断，超时不能称为欠费。公开错误格式为`阶段失败（提供方=安全provider_id；模型=安全model；分类=固定中文原因；HTTP=状态或无；尝试=实际发送次数）`，不透出原始响应。任何入口都不因云失败退回词法或未重排候选，也不把服务故障写成no_results。

未重试的成功请求保留原usage；重试后成功时整次usage记unknown，不能因只取得第二次用量而把首次未知费用记0。此处是当前行为契约，不代表本轮新增真实模型、质量或耗时验证；历史实测和日期记录保留当时结果。

历史两工具实验和外部宿主调用只说明当时版本的行为，见[评测说明](../evals/README.md)。

## 词法索引和原文搜索

已实现固定位置切片与 PostgreSQL 词法索引。资料同步/解析成功后，由本人显式调用建索引；搜索不会自动建立索引，词法模式不调用模型。中文使用锁定的 jieba 0.42.1 搜索模式、HMM=False，文档和问题采用同一套规范化规则。原文关键词默认使用 BM25 排序。PG 提供词项与匹配范围，服务按完整授权资料池计算真实词频、片长和词项稀有程度，使用 k1=1.2、b=0.75 和 Lucene IDF；分数并列沿路径、片段序号和ID确定顺序。原文检索与笔记查找的排序方式不同。

| 入口 | 使用方式 |
| --- | --- |
| POST /v1/index | 本人凭证，JSON为 `{}` 或 `{"prefix":"courses"}`；返回建立、复用、跳过及错误情况 |
| GET /v1/search | 独立客户端或本人凭证；query必填，prefix/kind可选，top_k为1～20，query最多512字符；kind仅MARKDOWN/PDF |
| MCP NoodleKB_Search | 原文档位和本地笔记查找见第 7 节。内部精准读取不注册到 MCP |

HTTP 收到命中后，将 read_args 传给 HTTP 读取接口即可核对来源；MCP交付固定source_ref，外部宿主用自己的文件工具打开当前原件；内部/HTTP保留历史回读。指定修订和视图不能省略成当前版本。位置规则见下方“固定引用的位置规则”。默认搜索排除旧索引、撤回及观测失败资料；当前版本待索引时先建索引，旧版仍可显式历史回读。

`GET /v1/search` 检索已摄入的原文。已保存的笔记另通过工作台或 `NoodleKB_Search` 的 `target="notes"` 查找，按来源授权过滤。

[公开诊断集](../evals/fixtures/g2-lexical/README.md)、[逐题结果](../evals/results/g2-lexical-v1.json)和 [评测脚本](../scripts/evaluate_lexical.py)用于复现基线。脚本仅接受本地测试库，并隔离临时schema；测试URL与本人凭证不入仓。完整RAG及重排实验安排见 [评测与验证范围](../evals/README.md)。

## 固定引用的位置规则

- Markdown 按 UTF-8 解码后的正文读取；行号从 1 开始，起止行均包含。末尾换行结束当前行，不额外制造一行。解析、切片和回读共用 [markdown_lines](src/noodlekb/markdown.py)。
- 长行片段的 `char_start` / `char_end` 从 0 开始，左闭右开，表示解码后字符串的字符索引，不是 UTF-8 字节偏移。普通片段在回读行范围中截取；精确重建逻辑见 [retrieval.py](src/noodlekb/retrieval.py)。
- PDF 的 `page` 是从 1 开始的物理页码。`block_id` 及块内字符偏移属于指定解析视图；结构候选可用 `parts` 组合多个块，按记录的连接符还原。
- 使用命中返回的 `file_id`、`revision_id`、`view_id` 与 `read_args`，不要用当前文件路径或新解析结果替代历史引用。返回前再次核对权限与原文，证据不可用应报错，不能装作无命中。

## 搜索错误和日志

默认启动应用会给Uvicorn访问日志安装查询串过滤器，保留方法、路径和状态，不记录搜索词或目录参数。自定义反向代理及其他日志需要各自配置；`Cache-Control: no-store`只管响应缓存。

search无命中仍成功返回空结果；可见证据缺失/损坏返回 `EVIDENCE_UNAVAILABLE`（503），片段与原文不一致返回 `INDEX_EVIDENCE_MISMATCH`（409）。撤权及失效资料仍先剔除。索引构建后移出请求目录返回 `INDEX_SCOPE_CHANGED`，原有效索引不被本次操作覆盖。

测试与公开评测共用 `checked_test_database`：只接受明确的本地测试库、`postgresql+psycopg`及无查询参数的URL，数据库名中test须为独立名称段，如 `noodlekb_test`。显式固定地址、端口及UUID测试schema；冲突的PGHOSTADDR/PGPORT和启用的PGSERVICE/PGOPTIONS在创建引擎前拒绝。迁移与HTTP测试额外连接复用同一校验配置，不再靠全局PGOPTIONS切换。运行前自行准备独立测试库，不能用日常开发库代替。

切片配置已升为v2，更新后本人显式调用现有建索引接口，才会把旧配置重建为当前可搜版本；不重解析或改写历史原文。详见 [评测与验证范围](../evals/README.md)。

## 兼容 HTTP 的快速与增强档

下面是早期 G2 阶段对外部宿主的验证记录。当时的读取工具已移除，现行 MCP 契约见第 7 节。独立测试库迁移到0006后，导入24份资料的1779条既有缓存向量，核对3份课程PDF第2页固定回读；未重新发送文档做向量化。3对真实快/增强查询成功，真实Codex宿主（codex-cli 0.173.0-alpha.4.1）通过app-server完成14次工具调用：list一次、两档search各一次、10条固定引用read、一次无权读取拒绝，宿主模型对话轮次为0。该轮没有真实回答生成或MinerU调用。冻结输入回放、费用与尚未人工复核的质量边界见 [评测说明](../evals/README.md)。

| 调用档位 | 固定执行路径 |
| --- | --- |
| 快速 | 原query编码一次，纯向量取Top5，不翻译、不做BM25/RRF/重排 |
| 增强 | 原query及另一语言译文；双语BM25 L20＋两语分别编码后单位化合并的一次V20；RRF k10、词法:向量2:3取20；原query调用qwen3-rerank取Top5 |

兼容 HTTP 的 `GET /v1/search` 使用以下查询参数。上表和下方示例适用于该旧版 HTTP 路径。MCP 和工作台右栏的当前取证策略见[两档检索](#两档在mcp内部怎样执行)。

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

## 向量服务及 HTTP 诊断模式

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

## 兼容 HTTP 的有据问答

`POST /v1/ask-knowledge` 和内部评测共用一次搜索、固定修订回读、至多一次生成；ask_knowledge 不再注册 MCP。请求示例（公开合成问题）：

~~~json
{"query":"示例中的两个条件是什么？","top_k":5,"mode":"lexical","allow_query_cloud":false,"allow_generation_cloud":true}
~~~

先配置 `ANSWER_API_KEY`、`ANSWER_BASE_URL`（HTTPS 的 OpenAI 兼容根地址，服务追加 `/chat/completions`）、`ANSWER_MODEL`。`ANSWER_PROVIDER_ID=deepseek` 会显式关闭 thinking；其他服务不额外发送该字段。`NOODLE_ANSWER_ALLOW_GENERATION_CLOUD` 默认 false，须本机政策与本次 `allow_generation_cloud` 同时许可，才会把问题及实际上下文发送给回答服务。查询向量化另由 `NOODLE_EMBEDDING_ALLOW_QUERY_CLOUD` 和本次 `allow_query_cloud` 管理；只允许生成不会自动允许向量外发。问答请求另可显式传 `allow_rerank_cloud=true`，在旧 hybrid 模式或 enhanced 预设及 `NOODLE_RERANK_ALLOW_CLOUD=true` 下启用上述重排；其实际状态保留在 `retrieval.rerank`。

`ANSWER_INPUT_TOKEN_LIMIT=16000` 是提示与预留输出共用的参考窗口。普通回答默认 `ANSWER_MAX_OUTPUT_TOKENS=1200`，超时默认 `ANSWER_TIMEOUT_SECONDS=45`。工作台使用 DeepSeek Flash 时，Enhanced 数值比较可能在一次请求中同时生成推理和正文。示例配置单独给这类请求 `ANSWER_REASONING_MAX_OUTPUT_TOKENS=4096`，留空或未设置时沿用普通输出上限。调高会减少相同窗口内可用的历史和补读空间。应同时核对服务窗口和实际费用。

MCP 按每条消息核算系统提示、问题、证据 JSON、128 参考 token 余量和输出预留。超出预算会在发送前报 `EVIDENCE_INPUT_TOO_LONG`。增强档逐个检查子问后再并行发送。兼容 HTTP 问答按剩余预算组织上下文。结构模式使用固定的本地参考 tokenizer，v2 默认按 UTF-8 字节保守估算。领域调用可注入 `service.answer_token_counter`。实际提供方用量保留在 `usage`，缺失记 `unknown`。

上下文只合并真实页块/行字符位置重叠，超预算按排名从末尾舍弃完整单元，返回 `context.included_chunk_ids`、`dropped_chunk_ids` 和预算前后参考计数。模型返回带引用编号的 `claims` 和 `evidence_gaps`；服务生成 `answer` 与完整 `citations`，引用固定文件/修订/视图/页行和必要字符范围。运行时验证身份与授权，语义是否真正支持结论仍须评测或人工核对。

`POST /v1/ask-knowledge/stream` 接受相同请求，返回 SSE `progress`，仅在正文完成格式、引用及当前权限/版本检查后发一个 `result`。任一证据撤权、撤回、观测失败、索引或已观察版本变化都会拒绝整份交付；`error` 不携带模型正文。没有证据或完整单元超过预算时不请求生成。此功能不追加搜索、不重新生成或自动修复坏响应，不实现外层Agent Loop；临时传输失败只按第7节有界重试，请求拒绝外发时调用数为零，所有回答接口均需有效客户端凭证。

## 不生成答案的共享证据入口

HTTP `POST /v1/retrieve-context` 一次检索后组装证据，不需要回答模型或生成许可；MCP复用原文组装，fast无生成LLM、enhanced按子问并行选择。HTTP入口保持原契约，不因为MCP变更自动调用规划/筛选。例：

~~~json
{"query":"示例中的适用条件","mode":"lexical","expansion":"adjacent"}
~~~

它返回原始 `retrieval` 与预算后的 `context.units/audit`。`expansion` 仅允许 `none`（默认）或 `adjacent`：Markdown同一保存标题区间、PDF同一物理页及标题位置，前后各至多一个完整段/块。单命中扩展1800参考tokens，不设固定整次上限；可信内部调用方仍可传非负整数预算。原命中优先，邻段不能挤掉原本预算内的独立证据，过长邻段整体跳过。原Top5、分数及定位不改；新增内容用真实span引用，`origin_chunk_ids`标出触发命中，不伪造邻段chunk身份。没有邻段或新增内容已被命中覆盖时，扩展可没有实际增量。

向量/重排仍分别要求已有本机及本次请求许可；这个入口不会隐式调用生成。组装前、后及发生读取错误时复查当前权限、修订和索引状态，包括实际已发送的完整重排池。上下文返回不替外部宿主保证其之后的改写。

`ask_knowledge` 的 HTTP/SSE 同样接受 `expansion`，最多生成一次，默认不扩展。该入口保留给兼容客户端和内部评测，未注册到 MCP。工作台问答走[右栏取证](#工作台右栏取证)，MCP 宿主自行生成回答。

评测 `evaluate_answers.py --expansion none|adjacent` 继续使用既有冻结文件协议，记录上下文schema、策略hash、单命中1800边界、可空的总预算及计数器。当前上下文策略为 `fixed-source-context-v3`，固定全局上限为空；旧6000/v2上下文策略只能配合历史代码复现，当前冻结校验会拒绝混用，不能把旧none成绩当新adjacent结果。三层实际证据仅在内部trace取得；正式工具不返回预算前扩展全文。效果与尚未实测项见 [评测说明](../evals/README.md)。

## 历史分数筛选实验的边界

兼容 HTTP 和 MCP 共用可信配置，空值语义不同。MCP 客户端不能从工具参数更改阈值。

| 配置 | 兼容 HTTP | MCP 原文检索 |
| --- | --- | --- |
| `NOODLE_FAST_MIN_SCORE` | 空值关闭，设置后保留余弦分数不低于阈值的候选 | 空值采用 0.60，必须严格高于阈值 |
| `NOODLE_ENHANCED_MIN_SCORE` | 空值关闭，设置后筛选重排分数 | 逐问语义筛选，不使用该阈值 |

早期的分数筛选对照在 Fast 150 题、Enhanced 143 题中均观察到必要事实损失。当前 Fast 的初始值来自特定语料上的取舍，换模型或资料后需重新验证。[评测说明](../evals/README.md)记录了复核条件。

旧题仅作开发与分组回放。仅在问题、完整有序候选池、输入正文、模板及模型指纹一致时复用分数。评估最终回答还需逐项核对事实与引用。

## 证据服务验证方法

评估 `NoodleKB_Search` 时可先固定 Top 5 比较原文补齐前后，再固定上下文比较筛选前后，最后固定筛选方法比较原问题与规划后的子问。各项分别记录输入指纹、事实覆盖、误收、误拒、引用、延迟和费用。单次检索评测不包含工作台的选档、补查与作答。

对照实验中的新题和参考事实由 Agent 据真实来源构建，未经人工金标审核。私人正文和逐题输出不入仓。实测条件见[评测说明](../evals/README.md)。

## 检索计时与执行方式

原文检索 NoodleKB_Search 在服务内部记录入口资料准备、规划、检索、原文组织、证据选择及清理耗时，对外只返回 preset、status、questions 和 results。完整调用包括授权和范围准备，不能提前构造scope后省掉这部分等待。增强检索顶层只记retrieval_seconds墙钟时间，可与其他互不重叠的阶段相加；Embedding/BM25重叠区间的embedding_lexical_wall_seconds及各项work留在detail。work是子任务各自耗时，不能再与wall相加当作用户等待。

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

保存服务接收 Markdown 正文，无需调用模型。一份原文可以关联多篇笔记。PostgreSQL 保存版本和来源关系，正式笔记写入资料根的 `notes` 目录，历史正文复用原件的快照存储机制。工作台和 MCP 可以在原文授权范围内查找最新笔记的标题与正文。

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

已发布笔记和未解决操作按路径及已记录文件身份与原件隔离。笔记在资源管理器改名或移到其他子目录后，扫描先将其排除并给出NOTE_PATH_CHANGED，直接同步也拒绝；当前不自动更新笔记路径，可恢复登记路径后继续使用，历史仍按修订读取。notes目录里未登记的普通Markdown仍可同步。工作台编辑和笔记生成复用该保存服务。资料助手改写已有笔记先展示修改提案，确认时再核对目标版本。

## PDF 笔记生成

单篇生成使用已完成解析的完整 PDF 视图，提交时固定原文修订、解析视图、页码、模型和模板配置。下表为本人接口。交付和质量边界见[笔记生成当前策略](#笔记生成当前策略)，分章生成另见[书籍工作流](../docs/WORKFLOWS.md#按章生成一本书)。

| OWNER接口 | 输入与返回 |
| --- | --- |
| POST /v1/note-generation/preview | 提交来源标识与文档类型，预览输出计划 |
| POST /v1/note-generation | 传入 source_file_id、notes 下的 relative_path 和 idempotency_key。返回 202 和 job_id、state、source。浏览器另需文档类型和预览哈希 |
| GET /v1/note-generation/{job_id} | 查询任务状态、活动阶段、错误码和正式保存后的笔记回执 |
| GET /v1/note-generation/{job_id}/draft | 获取可供阅读的草稿，草稿与正式笔记分开 |
| GET /v1/note-generation?idempotency_key=... | 首次请求响应丢失时，用原幂等键找回任务 |
| POST /v1/note-generation/{job_id}/resume | 复核固定输入后排队续跑，或找回已经完成的G3-A回执 |

配置 `ANSWER_API_KEY`、`ANSWER_BASE_URL`、`ANSWER_MODEL`，并明确允许 `NOODLE_ANSWER_ALLOW_GENERATION_CLOUD` 后，后端进程内的消费者推进生成任务。Python 函数与 Pydantic 负责各阶段执行和校验，PostgreSQL 持久化任务和写作结果（Atom）。已校验的结果按输入指纹复用。若上次模型调用的返回状态未知，恢复时可能再次发送。

### 图文材料与预算

[图文取证](src/noodlekb/generation_visuals.py)基于 MinerU 固定视图和同版原件。流程可复用原文图注、同一任务内的已核图页与本地判断，按需送页图给已配置的视觉服务。图像解读单独标识。局部解读失败且允许保留原图时，流程可继续。涉及必核页、损坏证据或来源不一致时仍需处理。

视觉服务使用 `VISION_API_KEY`、`VISION_BASE_URL`、`VISION_MODEL` 和 `NOODLE_VISION_ALLOW_CLOUD=true`。任务需要外发图片时还需 `allow_visual_cloud=true`。可选的 `verification_pages` 最多指定 32 个物理页，用于补核解析遗漏。核对页须有实质解读，不能只留下原图。页集和许可均参与任务输入校验。

写作沿用 ANSWER 的端点和模型。独立的 `NOTE_GENERATION_INPUT_TOKEN_LIMIT`、`NOTE_GENERATION_MAX_OUTPUT_TOKENS` 和 `NOTE_GENERATION_TIMEOUT_SECONDS` 默认分别为 262144、8000 和 120 秒。参考计数用于发送前准入，需按实际模型窗口配置。RAG 预算不变。

按仓库 `.env.example` 配置时，正文 `NOTE_GENERATION_DRAFT_MAX_OUTPUT_TOKENS` 上限为 16000，推理审核及复杂返修 `NOTE_GENERATION_REVIEW_MAX_OUTPUT_TOKENS` 上限为 18000，视觉 `VISION_MAX_OUTPUT_TOKENS` 为 6000。上限包含模型推理消耗。未配置分项时正文沿用普通额度，推理审核在默认窗口下使用 16000，视觉默认 4000。上下文不足时先减掉额外预留，连基础预留也无法容纳时拒绝发送。视觉另有 8 MiB 与 2000 像素长边限制。

用 `NOODLE_VISION_CONCURRENCY` 控制内置视觉并发，范围 1–4，默认 2。成功页单独保存检查点。已发送但未持久化的调用可能重发，费用未知时保留未知状态。

### 笔记生成当前策略

新任务默认使用 `NOODLE_GENERATION_DELIVERY_POLICY=graceful-closeout-v1`。整体流程见 [generation.py](src/noodlekb/generation.py)。

1. 固定来源、预览和模型配置。[规划](src/noodlekb/generation_atomic_parallel.py)先读同版 PDF 书签及标题，再由[写作模型适配器](src/noodlekb/generation_model.py)组织章、节和对应证据。主题候选随规划提取。若本地目录已足够，流程可复用审阅阶段提出候选。主题归属按正式笔记版本保存。
2. [并行写作](src/noodlekb/generation_atomic_parallel.py)保留已通过校验的正文块，按原计划位置组装。对可恢复的局部格式或引用失败，可利用同版原文摘录并标明待补。检查任务详情中的正文状态。
3. [审阅与返修](src/noodlekb/generation_quality.py)按正文定位问题，一轮可分组核对多处疑点。返修建议需通过位置和证据校验，建议未采纳时保留可用初稿。审核结果和缺口单独记录。
4. 校验正文、配图、来源、权限及落盘条件，复用[笔记保存](#来源笔记保存g3-a)。没有可用正文、缺乏合法可读来源、授权失效或发布冲突仍可能阻断。`COMPLETED` 与正式笔记 ID、修订 ID 一起确认保存。正文覆盖、关键公式和配图含义仍需核对。

断线后优先按原任务号查询。续跑复核固定输入、模型配置和已保存的检查点。候选冻结后不能更换内容沿用原发布键。写入后丢失回执时按原操作核对归属，避免重复发布。历史任务按其原有策略核验，配置变更可能要求另建任务。

下面是本人 Bearer 接口的最小请求示例，来源 PDF 需要先完成解析。经浏览器提交时还要遵循[工作台预览和受理规则](#从工作台对话提交单篇-pdf)。

~~~json
{"source_file_id":"已解析PDF的file_id","relative_path":"notes/lecture.md","idempotency_key":"reading-note-unique-key"}
~~~

提交 `POST /v1/note-generation` 后，用 `job_id` 查询 `GET /v1/note-generation/{job_id}`。正式保存后，按 `result.note_id` 调用 `GET /v1/notes/{note_id}` 读取 Markdown。使用外部视觉服务还需本次 `allow_visual_cloud=true` 和本机视觉配置许可。同一请求重用原 `idempotency_key`，不会新增任务或笔记修订。主动再次生成请使用新键和未占用的路径。

### MCP host note candidate protocol

外部宿主使用自己的模型写作。[工具注册与协议](src/noodlekb/mcp_server.py)按[客户端配置](#配置mcp客户端)启用，执行时再检查客户端和具体来源。

1. 用 `NoodleKB_Search` 取得 PDF 的固定 `source_ref`，通过 `NoodleKB_HostVisionStart` 准备证据。按需领取固定图页并用 `NoodleKB_HostVisionSubmit` 逐页提交。
2. `NoodleKB_HostCandidateStart` 使用 `host-note-candidate-v2`，支持课件与论文。宿主循环调用 `NoodleKB_HostCandidateClaim` 和 `NoodleKB_HostCandidateSubmit`，直到 `candidate_ready`。无发布授权时停在候选稿。
3. `NoodleKB_HostCandidatePrepare` 指定 `notes/mcp/<client_id>/` 下未占用的目标。若 `review_required` 为真，本人先到工作台「外部任务」核对配图。宿主再按同一任务和路径获取最新摘要。仅 `save_state="ready"` 时可调用 `NoodleKB_HostCandidatePublish` 并核对正式保存回执。

`NoodleKB_HostVisionClaim` 领取单页，`NoodleKB_HostVisionClaimBatch` 一批可请求 2–4 页，原始图片合计最多 12 MiB，可能少于请求页数。返回的第一个内容块是 JSON，`pages[].content_index` 指向图片。单页与批量领取不能同时占用同一任务。使用原 `claim_key` 和 `max_pages` 重连只返回尚未提交的页，租约过期可重新领取。逐页提交时沿用 `lease_id`、`input_sha256` 和 `submit_key`，重发取得原回执。

## 工作台接口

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

`POST /v1/workbench/chat/turns` 的常规原文问答直接调用与 MCP 相同的 [G2 证据服务](src/noodlekb/rag_search.py)。右栏先解析为当前获权的文件、修订和视图，随检索条件下推。每次外发前复核轮次与选区，返回后只把筛选通过的固定位置和摘录用于回答。MCP 继续按客户端配置和请求起点快照授权。工作台搜索框默认本地关键词，授权后可手选 Fast 或 Enhanced。自动选档只在对话中使用。

| 取证方式 | 请求与外发范围 |
| --- | --- |
| 未授权云检索 | 省略 `preset` 且 `allow_query_cloud=false`。本地词法取证。生成回答仍需独立许可 |
| Fast | 本人设置 `allow_query_cloud=true`，可省略 `preset` 或传 `fast`。仅原问发给向量服务，严格阈值后在 Top5 内去重 |
| 工作台自动选择 | 浏览器启用模型后默认传 `preset="auto"`，由模型在可用的 Fast 和 Enhanced 间选择。必须有查询许可。无重排许可或无决策模型时仅允许 Fast。只有正常的 Fast 空结果才允许模型选择结束、澄清或切到 Enhanced 一次。固定档、服务异常和越权不触发切换。G2 和 MCP 仍只有两档 |
| Enhanced | 本人显式传 `preset="enhanced"` 并允许 `allow_query_cloud`、`allow_rerank_cloud` 和 `allow_generation_cloud`。规划原问，编码子问，对候选正文重排，结合标题、相对路径等判断证据。服务端还要分别配置并允许向量、规划、重排、生成 |

显式选择云档位但缺少授权或向量索引时会报错，服务失败不会自动换档。自动模式的历史追问可在 Enhanced 中回读同一选区的固定引用。精确读页、找笔记和单节改写不借用问答的云检索许可。右栏的 `result.retrieval.status` 表示检索结果，`complete` 表示有切片的资料是否都有向量索引，最终回答状态单独判断。Fast 有命中仍可能只答出一半。Enhanced 仅部分支持或索引覆盖不全时，有据回答最多标为部分支持。

### 工作台统一对话与计划回执

对话首页和阅读右栏统一使用 `POST /v1/workbench/chat/turns`。[服务端](src/noodlekb/workbench_agent_plan.py)从原始指令核对范围、禁止项和写入条件。启用云决策时，[模型循环](src/noodlekb/workbench_agent_loop.py)每轮最多派发五次业务动作，模型按工具结果决定继续、调整、结束或澄清。重复动作受限，确认、拒绝和执行失败会停止派发。未启用模型决策时，[规则流程](src/noodlekb/workbench_agent.py)最多三步。模型不能提供执行许可、文件路径或计划号。文件夹按钮与恢复操作仍可单独调用[原件整理接口](#原件整理)。

[对话上下文](src/noodlekb/workbench_agent_context.py)只取同一用户、线程和精确资料版本范围内最近 32 条有效问答。模型最多看到 3 条近期问答和 3 条旧摘录。输入紧张时先删旧摘录。自动模式可在 Enhanced 追问中选择一条历史引用，程序核对当前权限、版本并回读原页或 Markdown 原文行。历史回答只用于理解指代，检索服务收到的是本轮原问。可在 `result.trace.context` 查看历史使用计数，在 `decisions` 和 `control` 查看派发和结束原因。接续修改使用正式任务和保存回执，独立于界面显示的 50 轮窗口。

- 浏览器传 `current_folder` 表示文件树位置，`following_source` 标识阅读器隐式绑定。显式选择的资料按文件、修订、解析视图三元组核对。文字指定的份数和当前选择不一致时不会移动。
- `expected_plan_id` 是可见计划的并发检查值。Web 无计划时明确传 null，后续使用本线程最后一份可见计划号。服务端从用户自己的线程找回计划，两个标签页指向不同计划时拒绝沿用。旧调用方可以省略该字段。
- 整理轮次可返回 `organization`，复合任务也可在 `partial`、`generation_ready` 或失败结果中带 `result.organization`。计划卡片按计划号回读最新操作状态。仅 `COMPLETED` 表明该项已归位。后续概述失败不会回滚已移动的文件。外层轮次按 `client_turn_id` 去重，内部按计划及文件身份查回执。
- 在同一线程里可用“预览整理收件箱”→“只执行第1、2份”→“第三项为什么没移动？”。序号按原计划顺序计算。“找出刚才归档的 RAG 资料”会把后续范围收窄到有移动回执且可读的匹配项。批量概述上限五份，每份最多 1200 字符，取 PDF 首页或 Markdown 开头，标为 `partial` 和 `retrieval.mode=overview`。查看特定事实时可另提原文问题。
- `result.trace` 的 `outer_steps/outer_limit` 计主流程，`tools` 展开内部动作。对话层模型调用、发送及已知用量与本轮整理统计分开。G2 内部请求和后续生成任务不计入对话模型次数。断线后按原请求号查回执，再读轮次及线程，不能根据进度提示推断成功。

### 从工作台对话提交单篇 PDF

本人可在 `selected_sources` 指定一份当前 PDF 并发送“生成笔记”，也可在同一对话通过“给刚才归档的第一份 PDF 生成笔记”锁定来源。读取轮次得到 `generation_ready` 时，`result.generation` 包含固定来源、显示路径、`turn_id`、`key` 和可空的 `job_id`。这是对话终态。生成仍需在底栏核对唯一来源和设置。

用户确认后向 `POST /v1/note-generation` 提交原有文件、相对路径、文档类型、预览哈希和图像许可，另传 `chat_turn_id=turn_id`、`idempotency_key=key` 和 `allow_text_cloud=true`。服务保留 `chat-gen:` 前缀用于此入口。新任务校验原文修订和解析视图，预览过期或路径占用时拒绝。未受理可改正设置。受理后，同键同参数返回原任务，换参数返回 409。丢失回执可用原键查询，或重读轮次取得任务 ID。只有已完成且同时有 `note_id`、`revision_id` 才能打开正式笔记。

多篇 PDF 由工作台在核对预览后一次提交到 `POST /v1/note-generation/batch`。服务端按清单顺序复用单篇受理与去重逻辑。每份的键为 `batch:<批次标识>:<文件 ID>`。202 表示已返回逐项结果，调用方须核对每个任务或拒绝原因。服务在中间退出时已入队项仍可查回，未受理项需重新确认。

### 在同一对话接着修改笔记

[模型主图](src/noodlekb/workbench_agent_execution.py)每轮在 `decide` 和 `run` 之间循环。收到“生成后把第二节改短”时，第一轮返回生成设置，并在对话记录中保留待办指令。底栏确认后才提交生成任务。正式发布后，[后台回调](src/noodlekb/workbench_chat_api.py)和浏览器自动接续共用 `resume-<原轮次>`，重复请求返回同一轮。若用户要求先等确认，只有本人主动继续才能请求预览。

[接续绑定](src/noodlekb/workbench_agent_tasks.py)在会话锁内比对用户、原件修订、解析视图、任务回执和已保存的笔记版本。校验通过后，新一轮使用原修改要求和正式回执生成预览，执行记录标记 `rebind_saved`。已保存的笔记只有经本人确认才会产生新修订。取消接续不取消已受理的生成任务。退出或重启会清除旧登录的接续许可，重新授权后可从原对话继续。

短请求中断后先查原回执。若预览请求已中断且原任务仍在等待，可从原对话继续。确认写入沿用原操作编号去重。生成工作流仍使用自身的阶段进度和恢复机制。

- [工作台接口](src/noodlekb/workbench_chat_api.py)只接受本人对原轮次的恢复。中断且有恢复记录时会返回 `resumable=true`。重新授权后向 `POST /v1/workbench/chat/turns/{turn_id}/resume` 发空请求。轮次不变，执行尝试号更新。服务端按 `workbench:{turn_id}` 查图，复核当前授权、范围和版本。并发尝试受会话锁、执行租约与图线程锁约束。
- 准备资料后接续生成时，`POST /v1/workbench/chat/turns/{turn_id}/continue-project` 只核对原盘点范围和版本。确认的批次不能借重试增加资料。受理后复用既有生成队列和逐项幂等键。[批次回执](src/noodlekb/workbench_agent_batch.py)区分已受理与全部正式保存。
- 修改提案、归属确认和批量任务由原业务接口验证，服务端根据实际回执恢复图。客户端不能上传状态、任意恢复值或检查点 ID。图在已完成节点间续跑。未记入检查点的模型调用可能重发。统计累计已记录的对话调用，耗时不含停机等待。数据库备份包含私有任务状态，请按资料库同等权限管理。

使用同一 `thread_id` 和新的 `client_turn_id`，本人授权模型后发送“第二节改短”。`selected_sources` 可为空或仅含对应的同版来源。显式 `edit_target` 优先。没有显式目标时只看本对话最近 50 轮的生成完成回执和已确认保存回执，按笔记身份合并。多个候选、目录、全库或多选均需澄清。草稿和待确认提案不能作为新版本。确认后可说“继续精简这一节”。也可在请求生成时安排保存后准备单节修改预览，最终写入仍须确认。

序号按正文二级标题计数，跳过“快速导航”和“原文处理说明”。带子节、图或复杂块的目标仍受单节编辑限制。生成清单唯一定位到该节且覆盖一至两页时可先逐页回读。上一次确认的同节证据只在指向唯一物理页时用于预读。显式指定页码时交给原有编辑工具选择。每次都要取得本轮证据，不能凭历史正文保存。新版或来源已变需重新选择。

轮次 `result.task` 记录接续来源或澄清原因，`result.trace` 记录动作、选择方、执行前预算、结果类别、模型调用和实际发送次数。四步上限包含程序定位、取证和提案。模型调用与 HTTP 发送可因重试或发送前拒绝而不同。预览仍需通过 `edit-decision` 确认，保存回执含 `operation_id`。重读同一轮只恢复记录，中断不会自动重放模型。
