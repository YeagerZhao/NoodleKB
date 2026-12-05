# 02. 开源实践与 MVP 系统架构

初稿：2026-12-02；更新：2026-12-05。本文定义完整 MVP 目标；G1资料底座与G2知识服务工程验收已完成，包括正式BM25、双档检索和真实Codex固定回读；Web、内置 Agent 与笔记等按后续阶段实施。需求以 [01 需求规格](./01-requirements-specification.md) 为准，验收见 [03 实施与评测](./03-refactor-keep-drop-and-roadmap.md)，取舍见 [05 决策记录](./05-key-design-decisions.md)。

## 1. 从开源实践学习什么

核对以官方仓库、架构和部分关键实现为依据，未在本轮安装运行这些产品；README 的自报效果、安全和兼容性不视为本项目已验证结论。

| 对标项目与依据 | 可确认的做法 | NoodleKB 采用的思想与边界 |
| --- | --- | --- |
| [HomeKB 架构](https://github.com/do-md/homekb/blob/main/docs/ARCHITECTURE.md)、[检索实现](https://github.com/do-md/homekb/blob/main/engine/core/src/search.rs) | Rust 核心为 CLI、MCP、RPC 和界面服务；检索融合摘要与正文块的向量结果 | 一个核心服务供多入口共用；检索与回答分开。它的双向量融合不能误称为关键词加向量；不引入其完整引擎、远程 relay 和第二套数据库 |
| [Basic Memory 领域模型](https://github.com/basicmachines-co/basic-memory/blob/main/docs/DOMAIN_MODEL.md)、[文档摄入](https://docs.basicmemory.com/concepts/documents-and-pdfs) | Markdown 是可读知识载体；文件身份与路径区分；文档摄入保留原件、提取文本及过程记录 | 原件、解析视图和阅读笔记分开；保留人工修改。提取文本不等于精读笔记，不直接照搬其整个关系模型 |
| [QMD](https://github.com/tobi/qmd) | 目录 collection、用途说明、词法与向量检索、RRF、按需重排，通过 CLI/MCP 供宿主使用 | 学习可解释的检索管道和宿主分工。MVP 自己维护一套 PG 索引，不嵌入另一套完整索引生命周期；不默认复制查询扩展和重排 |
| [archiver-rag](https://github.com/FernandoJRR/archiver-rag) | 官方说明以目录描述匹配笔记归属，笔记仍为 Markdown，向量与链接参与检索 | 学习“目录有用途说明”“经验显式保存”。整理机制主要核对到官方说明，未完成本轮源码实测；不把自动聚类、自动织链和其兼容性当作已获保障 |
| [Open Notebook 架构](https://github.com/lfnovo/open-notebook/blob/main/docs/7-DEVELOPMENT/architecture.md)、[领域实现](https://github.com/lfnovo/open-notebook/blob/main/open_notebook/domain/notebook.py) | React/Next.js、FastAPI、SurrealDB 和后台 Worker；区分 Source、SourceInsight、Note | 学习原件与笔记的阅读工作台及异步状态。其资料库不能直接等同于管理原始目录，普通 Note 模型也不等于本项目的单源修订绑定 |
| [OpenViking](https://github.com/volcengine/OpenViking) | 将资料、记忆和技能组织为虚拟文件系统，提供摘要、概览、全文分层读取 | 借鉴按需读取和目录上下文；首版不建设上下文数据库、会话记忆编译或多源 Wiki |
| [dig](https://github.com/vllnt/dig) | README 描述政策驱动整理、预览、版本记录及多种接入 | 作为“规则先行、有限模型判断”的设计线索；关键可靠性实现未在本轮源码核验，不作为成熟安全执行引擎直接采用 |

补充参考目录，用于相应模块开发时定点查阅，不继续扩大首版技术栈：

| 参考 | 用途与限定 |
| --- | --- |
| [Khoj](https://github.com/khoj-ai/khoj) | 多端摄入和个人检索助手；不能仅凭 MCP 依赖认定它已提供本项目所需的知识库 MCP Server |
| [Kotaemon](https://github.com/Cinnamon/kotaemon)、[SurfSense](https://github.com/MODSetter/SurfSense) | 文档问答产品与界面参照；不要混用两个项目的架构描述 |
| [MinerU](https://github.com/opendatalab/MinerU)、[Docling](https://github.com/docling-project/docling)、[MarkItDown](https://github.com/microsoft/markitdown) | 文档解析与转换；MVP 沿用已有 MinerU 适配，DOCX 后续另选一个适配器，支持格式不等于定位已验证 |
| [organize](https://github.com/tfeldmann/organize)、[Composio File Organizer Skill](https://github.com/ComposioHQ/awesome-claude-skills/blob/master/file-organizer/SKILL.md) | 规则、预览、执行分离；Skill 是操作说明，不能替代版本、路径和文件完整性校验 |
| [Local-File-Organizer](https://github.com/QiuYannnn/Local-File-Organizer)、[InfoOrgBench](https://github.com/microsoft/InfoOrgBench) | 目录整理和评测思路；链接视图、复制归档与实际移动的语义须区分，外部基准不代替个人样例 |
| [LEANN](https://github.com/yichuan-w/LEANN) | 本地检索与存储优化参照；首版不引入另一套 ANN 引擎 |
| [LangGraph](https://docs.langchain.com/oss/python/langgraph/overview)、[MCP](https://modelcontextprotocol.io/docs/learn/architecture) | 复用状态流转、持久化与协议 SDK；自己掌握领域逻辑，不重写基础协议来证明理解 |

这些项目说明此类需求已有实践。本项目的待验证价值是：同一套资料能够被可靠整理、对照阅读、按修订回查并被多个宿主复用。不能据此预先宣称比桌面 Agent 原生检索更准确。复制源码前分别核对许可、模型和服务条款；本表的架构借鉴不是打包分发授权。

## 2. MVP 架构与调用者分工

整体采用单常驻后端、单后台消费者、一套 PostgreSQL 和一个受管文件根目录。CLI 只承担必要维护，MCP 是对外产品主入口；二者不得各自启动一套资料库和索引 Worker。

~~~mermaid
flowchart TB
    WEB["Web 平台"] <--> AGENT["内置 LangGraph：会话、任务与工具选择"]
    HOST["外部桌面 Agent：自己的任务循环"] <--> MCP["MCP：当前 search/read_source；目标首版仅 search"]
    AGENT <--> CORE["统一知识服务：身份、范围、版本与访问规则"]
    MCP <--> CORE
    CORE --> PLAN["可选有界 Query 规划：B阶段验证，当前关闭"]
    PLAN --> RET["按事项检索：复用已有两档"]
    CORE --> RET
    RET --> EVIDENCE["原文核验、可选有界扩展、位置去重与预算后证据"]
    EVIDENCE --> RAW["外部 search：正文＋相对路径＋固定引用"]
    EVIDENCE --> SYNTH["内部共享结构化合成：A阶段验证"]
    SYNTH --> CHECK["校验实际引用、权限和版本；派生状态"]
    CHECK --> RESULT["答案事项、支持片段、固定引用与缺项"]
    RAW --> AGENT
    RAW --> HOST
    RESULT --> AGENT
    CORE --> READ["内部 read / 受限HTTP：固定修订、视图与页行"]
    HOST -. 用户打开阅读链接 .-> WEB
    CORE --> TASK["整理、笔记生成/编辑：任务、确认与写入协调"]
    CORE --> PG["PostgreSQL：身份、索引、授权、任务、图关系"]
    READ --> FILES["本地原件、笔记和不可变快照"]
    TASK --> FILES
    TASK --> PG
    PG --> GRAPH["按权限的来源/笔记/主题导航"] --> WEB
~~~

图中共享合成和Query规划是内部评测/未来LangGraph设计；外部单search目标尚未实现。当前代码仍注册search/read_source，C1才移除外部read_source；内部精准读取不删除。

- **问答分工**：共享有据合成先供内部评测和未来LangGraph使用，一次生成事项答案、支持片段与缺项，结果可直接展示。外部MCP首版只提供检索证据，由宿主作答；是否开放外部回答输出需A/B质量验收后另定，不预先注册或默认生成。阶段性ask核心继续复用，避免另建合成逻辑。
- **Web 内置 Agent** 用一个 LangGraph 运行时。每一轮根据用户目标与任务状态选择工具、追问、拟定或修订提案；普通操作自动执行，仅风险操作等待确认。打开 Web 即可使用。模型负责在任务范围内选择动作和提出变更，领域服务负责权限、版本、确认与执行。
- **外部宿主** 在自己的循环里读取指南、规划并直接调用领域工具。两条入口使用相同的原件、笔记、证据修订和访问、写入确认规则。Web 运行状态按任务保存，聊天记录由各自宿主管理；索引所需 Embedding 另行计量。
- **实际进度**已有资料接入、受限回读、BM25/向量/RRF及阶段性共享问答；第五轮已把双语处理与fast/enhanced预设接入正式服务。模板仍为v2/本地词法、云关闭。第五轮冻结输入回放、3对真实快/增强查询，以及Codex两档search、10条固定read和无权读取拒绝均已核对，G2工程结题；这些调用没有真实回答生成或宿主模型对话轮次。历史ask→read另保留，DSH工具发现、Antigravity实连状态分别记录。新翻译提示的全题验证与人工语义复核仍有缺项，见 [评测说明](../../evals/README.md)。LangGraph与Web仍待实施。

例如用户问“第二节的公式在什么条件下成立”，内置Agent可调用内部精准read与经验证的共享合成；外部首版search只返回获授权正文、相对路径和固定引用。宿主可在自身已配置目录映射下用本地读工具打开当前文件，但这不等于读取NoodleKB历史快照或固定解析视图。内部交付检查不能保证外部后续文字正确，需按宿主另验。
- **MCP 传输**按兼容性先选一种：Streamable HTTP 共连同一后端，或 stdio 薄代理转发到同一后端。DSH 的必要适配也不复制索引或业务逻辑，不维护所有传输组合。协议本身不会自动共享知识或提供目录授权。[传输说明](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)

## 3. 用户资料、内部原子与主流程

G2 第五轮正式接入两档检索，以 HTTP/MCP 知识服务和真实外部宿主完成检索、授权及固定版本回读作为收口。既有问答入口与历史质量缺口保留，本轮无需新增生成实测。G2 沿用 `file_id`、`revision_id`、`view_id` 和 `locator` 作为固定引用身份，回读时仍核查当前访问权限，引用中不携带凭证。

G3 从统一的 React/TypeScript/Vite 工作台开始，首轮走通资料列表 → 两档搜索 → 固定版本阅读 → 引用定位。在真实浏览器中验证 PDF 加载、授权和历史视图，再据实确定 Web 路由、PDF Range、坐标降级与缓存行为。G2 无浏览器验收，也无需预留空前端目录或先冻结 URL。随后在同一工作台接入 LangGraph 对话、笔记保存编辑、原子生成与组装、任务进度、风险确认和整理。G3 结束时关闭外部宿主，仍能完成工作台主流程。G4 再做轻量图谱、宿主打开 Web 阅读链接、三宿主完整接入及安装发布验收。

### 3.1 四类内容

| 对象 | 保存与索引方式 | 不能混淆的地方 |
| --- | --- | --- |
| 原件 SOURCE | 用户拥有的 Markdown/PDF，内容修订保存不可变快照 | 文件改名不改变身份；同内容两个副本仍可有不同身份 |
| 解析视图 | 原件某修订的文本、结构及定位，保存在内部目录/表；由它生成 SOURCE 检索块 | 是原件的机器可读视图，不另算一份独立知识 |
| 单源精读笔记 NOTE | 一份原件可有多篇概览/章节笔记；每篇 Markdown 绑定其实际源修订、阅读范围和锚点，可检索 | 来源归属可校验；正文是否忠实仍要评测，不能靠外键证明 |
| 独立经验记录 NOTE | 显式标 STANDALONE 的用户或 Agent 沉淀，可检索 | 不伪造原文绑定，不自动捕获所有会话 |

内部生成组件另有 atomic_units：一个原子围绕**单一知识点**组织内容，可含定义、条件、公式、例子与证据，不等于一句话事实。原子正文和可查询元数据保存在内部 PostgreSQL，不为每个原子创建用户 Markdown。正式原文 SOURCE 与已发布笔记 NOTE 仍是主检索层；原子不形成第三份向量资料，也不成为第四种图节点。

### 3.2 资料整理与入库

1. 默认保留可选的 00_inbox/ 作为投递缓冲，也可显式导入或直接扫描已纳入管理的现有目录。Inbox 不强制使用，不是检索前置关卡；其中新资料默认 PRIVATE，默认只有 OWNER Web 会话可见。登记文件身份，核对字节并保存源修订。
2. 按整理任务预定范围读取文件名、类型、标题及配置允许的摘要/正文；依据仍不足时说明原因或澄清，不因缺口追加读取。普通 Markdown 没有 Frontmatter 合法，不因此报错。
3. 整理运行加载受信 Skill、目录用途和命名规则，输出源身份、目标位置/名称、动作及依据摘要。
4. 领域服务校验当前源版本、源/目标范围、同卷、不覆盖和政策。保持原可见性或符合已公开资料规则的低风险新增可预授权执行；从 Inbox PRIVATE 转为 SHARED 时，提案必须明确目标位置和共享范围，由 OWNER 一次确认。不能因模型分类、重命名或目标目录叫 shared 就自动降密。
5. 解析和索引独立完成。新资料可以先归位再索引；等待分类时也可在原位索引，成功解析后供 OWNER 的问答检索并显示待整理。尚未确认共享时，外部 MCP 默认不能 list/search/read 该私密池。
6. 解析缓存键由内容哈希、解析器版本和配置构成；不根据文件名猜缓存兼容。移动通常只更新位置；进入 Embedding 的正文或标题上下文变化时，只重建受影响索引。

“全部资料”相对于调用者授权计算：OWNER 可检索已成功索引的 Inbox 原件、原件区和笔记区；默认外部 MCP 仅查询已确认 SHARED 且位于自身授权范围内的资料。OWNER 可另行显式授予特定 PRIVATE 范围，不能把“投递过文件”当作这种授权。内部配置、候选草稿、解析缓存、历史快照不会作为普通新资料重复召回。未支持/解析失败/需 OCR 的文件保留明确状态。

目录归位和公开共享放在同一份具体提案或批次预览中，OWNER 确认位置与共享对象/范围一次即可，不为同一项操作增加第二次重复确认。变更目标或共享范围后才需要新的确认。该确认列明资料及受影响的来源笔记；无源独立记录、私人批注和内部原子不因此公开。

### 3.3 共享证据、有据合成与有界 Query 规划

~~~text
获授权的原始问题与范围
 → 可选一次拆分/改写/双语表达：仅B阶段候选，快速档不启用
 → 按事项调用现有检索：子问题只检索，不分别生成答案
 → 固定原文核验、可选有界扩大回读、按位置去重
 → 6000参考tokens预算后证据：保留事项归属与真实来源位置
 ├─ 外部首版search：直接交付证据，不调用回答模型
 └─ 内部评测/未来LangGraph：一次结构化合成 → 校验 → 答案事项＋支持片段＋缺项
~~~

现有 `retrieve_context`、`context_service` 与 `qa_context` 继续提供不绑定生成的证据组装；已知页段直接read_source。单命中扩展上限1800参考tokens，Markdown同标题位置、PDF同页同标题位置前后各最多一个完整单位；过大邻段跳过，原Top5/分数/定位保留。新增位置单独引用，原始召回、扩展后覆盖、预算后覆盖和最终回答分开计分。MCP当前仍固定expansion none；外部read_source注册移除属于后续C1实现，不影响内部原文核验。

共享合成复用 `qa.py` 的适配及 `qa_state` 的交付核验。模型同时给出每项有据结论和未解决事项，同一事项可兼有text与missing，引用只指向实际提供的证据；程序派生complete/partial/insufficient。整体不全仍保留已支持部分，不因一个布尔值为false清空有用事实。引用编号合法、摘录与原文一致、状态结构一致可以程序核对；结论是否真正被支持、原问题是否漏拆仍依赖语义评测。总回答由同次结果组织，不再调用第二个模型写同义摘要。

借鉴[LlamaIndex查询引擎](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/query_engine/retriever_query_engine.py)的检索/后处理/合成分层，以及[Refine](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/response_synthesizers/refine.py)的结构化接纳思想，自己实现最小模块，不引入LlamaIndex运行时。query_satisfied是模型判断，不是充分性证明；默认结构化过滤未开启。[SubQuestionQueryEngine](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/query_engine/sub_question_query_engine.py)会调用子查询引擎生成子答案，本项目只借鉴拆分，不照搬多层生成。

**A：先验证合成。** 新增共享核心和薄内部评测适配，不改MCP注册或既有HTTP对外schema。固定同一原问题、证据、模型、输入/输出预算，比较现有claims/gaps与逐事项结构。先用替身检查空证据、错误引用、伪造摘录、权限/版本变化和缺项结构；真实回答质量另行授权验收，不能以格式通过代替语义通过。保留纯证据和旧HTTP/SSE/评测入口作对照，不改变切片、向量、RRF或重排。

**B：再单独验证Query规划。** A的合成提示/结构/模型冻结后，对比原query检索和一次规划后的子query检索，报告必要事实召回、找齐数、每事项覆盖、预算后覆盖及额外调用。首轮上限拟为3个必要子问，单问题可保持一个；规划应保留数值、对象、时间/版本及用户范围，不能凭空补答案或扩授权。增强规划可与既有query-only翻译合为一次调用，获益前关闭；子问证据按事项组织，不能让一个问题挤占所有预算，也不直接把跨子问分数当同一置信度。改写后query或候选池变化，不能套旧向量/重排缓存。缺证不自动补搜。具体候选配额由B冻结实验决定，不能先宣称总Top5足够。

当前代码仍只有单次原问题检索及阶段性ask，A/B尚未实现；本轮只更新文档，不调用真实模型。A离线机制通过只说明机制可执行，语义待验；B真实效果对照必须在A质量验证并冻结后进行。A/B的共享核心先用于内部验证，外部回答扩展待质量后另定；外部单search收敛由C1单独验收。旧HTTP/SSE可逐步收敛为薄适配，内部read、证据组装、引用与历史样本不删除。

**两档正式服务流程（G2工程验收已通过）**

~~~text
调用者选择档位，服务确定获准范围
├─ 快速：原问题 → 编码 → 向量 Top5
└─ 增强：原问题 → 译成另一语言 → 中英查询
   ├─ 双语词法 → BM25 L20
   └─ 分别编码 → 合成一个查询向量 → 一次向量 V20
   L20 + V20 → 加权 RRF 前 20 → 按原问题重排 → Top5
Top5 → 固定修订定位 → 按需回读或组装上下文
~~~

快速档直接编码原始问题，省略翻译、BM25、RRF 与重排。增强档先覆盖中文原问题与英文译文，英文原问题沿同一流程译为中文。词法使用 BM25（`k1=1.2`、`b=0.75`），沿用文档和查询的词法规范化、jieba search 模式（`HMM=false`）与原问题词优先的 64 词预算。原问题和译文分别编码，得到 `u=normalize(vraw)`、`t=normalize(vtranslation)`，再以 `q=normalize(u+t)` 做一次向量排序。

两路各取最多 20 条授权候选，按 `chunk_id` 合并，同一路排名从 1 起算。RRF 加和 `2/(10+r_L)` 与 `3/(10+r_V)`，缺席的一路贡献为 0，同分按 `chunk_id` 确定顺序。这里的 10 是平滑常数。融合取前 20，由 `qwen3-rerank` 用原问题和 `title-section-body-v1` 序列化候选重排，输入不含 RRF 分数，保留前 5。两档固定检索参数，省略动态选权、自主补搜和补读。同节邻段扩展默认 `none`。

两档采用同一参考切片与文档/查询 Embedding 配置，目标为 900 参考 tokens、135 tokens 重叠及 v4/1024 维。向量先用精确距离。记录索引配置版本，变更时离线重建；HNSW 和热切换留待后续。本地 lexical 已由 BM25 排序，仍使用 PostgreSQL tsvector 的词项及合法候选准入；ts_rank_cd 仅保留历史离线对照。BM25 的统计范围是当前 actor、规范化 prefix、kind 和索引配置下的完整合法语料，包含未命中片段。真实词流频率不取 tsvector 截断后的位置数；可复用准备结果每次核对实际资料指纹和授权池，撤权、移动、修订和索引变化使其失效。算法改变不要求改写原文或历史引用，也不承诺旧排名不变。所选档位缺配置、授权或必要能力时明确报错。

PDF切片默认消费MinerU Content List V1整理后的块、标题和物理页码；Markdown导出仅作可选阅读/结构辅助，不作为第二份独立来源。若归一化丢字段，先修字段映射，不为切片实验重传PDF或默认下载全ZIP；组合多块仍保留完整出处。官方输出和下游实践的适用边界见 [评测说明](../../evals/README.md)。

第二轮保留1800字符、无重叠的结构基线。第三轮已实现900参考tokens、15%重叠的结构候选，并按真实课程开发题选择后冻结；MinerU JSON保留出处，同一片段对照词法、向量和RRF，留出题只核对。该历史小样例支持纯向量偏好，不支持当时对照的默认 RRF。当前模板仍用 v2 及本地词法，新切片需显式配置本地参考 tokenizer。详细结果与适用范围见 [当前评测与验证范围](../../evals/README.md)。

首版优先验证应用层统一规范化与预分词，再交给 PG simple 配置，避免先维护中文分词扩展镜像。分词器、词典/模式及查询词的 AND/OR 规则纳入索引配置；相同处理规则不保证长文与短查询切分粒度相同。G2 用中文术语、英文标识符和长问句查看实际 token 与查询，再决定最小策略，不预填召回提升。

返回内容必须区分 SOURCE/NOTE、当前/历史、笔记 FRESH/STALE。片段只是候选，引用存在不代表语义支持成立。源在最终核验前已知发生变化时，草稿标需刷新，不自主二次检索。内置 Agent 据此说明缺口或等待用户明确新范围，不自动重新检索、追加阅读或刷新答案。无论直接采用还是综合已有工具结果，都须经过统一交付检查；含资料内容的澄清问题、提案说明也复用此检查。服务装配本次模型输入时记录全部资料引用及已有工具观察的证据依赖，包括重新带入的历史观察；这份清单不依赖模型自报或仅看最后列出的引用。核对这些证据的当前权限、修订/视图和位置，引用只能指向实际工具观察。若生成中撤权，拒绝该草稿并说明需重新发起授权范围内的请求，不自动再生成；不能只删引用却保留来自撤权材料的正文。确定性检查保证身份、位置与授权，语义支撑由题集和原文对照评测，不承诺自动证明每句正确。外部宿主负责自己的最终表述；服务核验其实际返回的工具内容和引用。

### 3.4 阅读单元规划、知识点原子生成与章节组装

原件与笔记采用 **SourceFile 1:N Note**：一本书可以有概览、各章或用户选定范围的多篇 Markdown。每篇 SOURCE_BOUND Note 只归属一份 SourceFile，每次 NoteRevision 冻结实际读取的 SourceRevision、章节/页节范围及锚点。个人无源记录继续为 STANDALONE。

来源绑定与正文生成方式是两件事。外部 Agent 或用户提交的 Markdown 也可绑定合法的单源修订，不必先通过内部原子流水线。SOURCE_BOUND 表达来源归属，不证明正文已通过内部生成或语义忠实度评测。

~~~text
原件目录与阅读目标
  → 阅读单元计划：概览、章节等目标 Markdown
  → 为各单元规划单一知识点原子
  → 按该源修订与既定范围加载材料、生成原子、校验与有限局部修复
  → 按顺序和标题规则确定性组装章节
  → 验证有序原子清单、原文锚点和基础笔记修订
  → 逐篇发布 Markdown / NoteRevision
~~~

1. **冻结输入与阅读计划。** 识别资料类型和目录，冻结源修订、Skill、模板及规划版本。每个阅读单元包含稳定 unit_key、source_scope、target_path、状态和已发布 note_id。目录不可靠时先生成概览或由用户调整颗粒度，不一次把整本书塞进上下文。
2. **规划与生成原子。** 单元中的 atom_key 是稳定知识点键，不是跨资料 Concept 身份；它与章节 unit_key 分开。原子可以完整表达某个知识点的定义、前提、公式、例子和原文依据。按实际知识点划分，不机械把每句话拆成记录，也不做跨源语义归并。
3. **内部持久化。** atomic_units 保留稳定 atom_key、不可变 atom_id、正文、标题、源修订/范围、证据、输入/内容哈希、生成 profile 和状态，支持局部重试及元数据查询。修复产生新结果，不改写已被历史笔记采用的版本；未发布结果只用于获授权的生成任务。
4. **确定性组装。** 根据阅读计划的顺序、标题和模板组合原子，内部生成的 NoteRevision 保存有序 assembly_manifest；清单包含采用的 atom_id 和内容哈希，顺序由数组位置表达，可内嵌为结构化字段。小节到原文证据的映射另行保存，不追踪每个小节与原子的持续匹配。模板不悄悄新增需证据的事实；默认不再调用模型重写整章。
5. **发布前校验与执行。** 普通新建笔记继承来源权限，校验通过自动发布；修改人工笔记或扩大共享等风险变更等待具体提案确认。每个采用原子必须绑定同一实际 SourceRevision，原子证据范围应落在该笔记声明的 source_scope 内；既定材料不足时保留缺证状态，等待用户明确调整范围后再生成，不自动读取其他章节。检查顺序、哈希、锚点、目标授权和基础笔记修订，再逐篇发布。某单元失败不抹掉其他已完成章节。
6. **检查点及幂等。** 同一 source_file_id 允许多篇 Note，不能设唯一键。检查点复用匹配源修订、unit_key/atom_key、范围、生成策略/Skill/模板及组装版本。幂等按稳定 note_id、计划单元和请求摘要保护，不按“该书已生成过”整批跳过。旧库原子和正文不直接导入新库。
7. **用户或客户端编辑。** 正文改变生成新 NoteRevision，以 body_origin 标 USER_EDITED/CLIENT_EDITED，记录 derived_from_note_revision_id。新修订不携带旧 assembly_manifest 作为当前正文匹配证明；旧清单仍属于原生成修订。read 和检索以实际 Markdown 为准，重生成只形成候选。仅标题/topics 等元数据变化，且服务确认正文和源绑定未变时，可沿用原生成清单。无法确认仍有效的小节证据映射应清除或降级到实际来源范围；不做逐小节原子哈希匹配。
8. **原件更新。** 绑定旧源修订的笔记及相关原子标过期，历史版本保留。用户可以选择只复核/重生成一篇，不能自动拿过期原子拼成“最新”正文。
9. **外部宿主直接保存。** 宿主提供 Markdown、笔记类型、目标和版本条件；SOURCE_BOUND 另带源文件、源修订和阅读范围，STANDALONE 不带伪造来源。服务校验绑定、权限、范围与版本后保存，不要求原子候选或 assembly_manifest，也不二次规划或强行原子化。初次外部正文记 EXTERNAL_AUTHORED，正文编辑按上一项记录。内部生成与外部保存共用领域校验和写入协调器，只有内部生成路径提供并验证原子清单；客户端不能自报可信生成来源。

~~~mermaid
flowchart LR
    INTERNAL["内置 Agent / 外部明确 generate_note 委托"] --> ATOMS["同一生成流程：原子结果与有序组装"]
    ATOMS --> SAVE["统一领域校验与写入协调器"]
    EXTERNAL["外部 Agent / 用户 Markdown"] --> SAVE
    SAVE --> REVISION["NoteRevision 与实际来源记录"]
~~~

目录索引页若落为文件，登记为该原件的概览 Note；否则只作界面导航，不新增图节点。实现参考移植旧 Noodle Agent 的原子规划、资料类型/目录规划、分章生成、局部修复和检查点机制，剥离 Concept 归并、旧数据及重复整章改写。具体代码与取舍见 [03 实施方案](./03-refactor-keep-drop-and-roadmap.md)。

### 3.5 元数据检索：定位已有笔记及其知识点

元数据解决“有哪些、属于谁、哪一版、是否过期”的问题；正文检索解决“内容解释了什么”。MVP 用 PostgreSQL 的普通条件过滤和标题词法查询，不另建元数据向量索引。

- **笔记元数据**：当前标题、topics、source_file_id、实际 source_revision_id、阅读范围、visibility、发布/索引状态、FRESH/STALE；由正式 Markdown 和已校验绑定生成可查询列，历史值能随笔记修订回读。
- **原子元数据**：稳定 atom_key、知识点标题、源修订/范围、证据锚点、输入/内容哈希和状态保留可查询列，正文可放 JSONB。采用关系通过具体笔记修订的有序清单读取，无需为首版单独维护反向关系表。
- **查询例子**：“某章生成了哪些知识点、哪一个失败”在获授权生成任务中按源修订、reading_unit_key、标题及状态查询；“这篇生成笔记采用了哪些单元”读取对应修订清单；“找过期笔记”按 sync_status 筛。结果不承诺列出尚未生成的原文知识点。
- **权限和发布边界**：Web/内部阅读入口只展示已发布且获授权笔记修订的采用信息；来源和证据另经源资料授权。未采用、未发布或失败结果仅在获授权任务诊断中查看，不进入普通问答、共享列表或图谱。首版不提供独立的原子 MCP 工具。
- **结果含义**：知识点目录明确标注对应的生成修订。正文已编辑时，旧原子只作为历史生成目录；当前目录从实际 Markdown 标题读取，不推断逐小节匹配。解释知识点仍回读正文和原文证据，不能以历史原子代替当前内容。

### 3.6 可读 Markdown 与内部元数据的对应

以下是生成章节的 YAML 形状示例，标识符均为示意，不是实际执行结果：

~~~yaml
---
note_file_id: "<稳定笔记ID>"
note_kind: SOURCE_BOUND
source_file_id: "<原件ID>"
source_revision_id: "<实际读取的源修订ID>"
reading_unit_key: "chapter-01"
source_scope:
  section_keys: ["chapter-01"]
  page_range: [12, 28]
topics: [Attention, 显存优化]
---
~~~

同一本书的第二章使用另一个 note_file_id/reading_unit_key，但 source_file_id 可相同。STANDALONE 不伪填 source 字段。页码示例指固定修订中的物理页，服务统一使用1起始，解析器的0起始值只在适配层换算；文本资料用相应章节/行定位，不伪造PDF页码。

YAML 负责可移植的归属和导航信息，普通外部笔记也可提供合法源绑定；服务仍校验源身份、修订和范围。当前头、实际哈希、可见性/批准及内部生成清单由服务保存，不能通过修改 frontmatter 自报授权或生成身份。assembly_manifest 仅内部生成时必需，不写入用户 YAML；标题/topics 编辑保留来源，采用清单能否沿用按上一节正文及绑定检查决定。

元数据示例：后续 HTTP/Web 列表按 source_file_id、source_scope、topics 等定位笔记，再读取当前或指定修订；目标外部MCP按search返回的source_path及source_ref定位，内部按固定来源调用read；Web/内部可查看该生成修订采用的知识点元数据。外部保存不需要了解这些内部结果，来源归属也不等于正文语义正确。

## 4. 逻辑模型与数据库约束

下面是实现所需的逻辑表，不要求第一天一次性建全。阶段只创建已使用的表；正式 DDL 在对应步骤说明字段、约束和索引。

~~~mermaid
erDiagram
    files ||--o{ file_revisions : has
    file_revisions ||--o{ parsed_views : parsed_as
    parsed_views ||--o{ evidence_anchors : locates
    parsed_views ||--o{ knowledge_chunks : indexes
    files ||--o| notes_meta : note_metadata
    files ||--o{ notes_meta : source_of_many_notes
    file_revisions ||--o{ note_section_anchors : note_revision
    evidence_anchors ||--o{ note_section_anchors : cites
    file_revisions ||--o{ atomic_units : original_revision
    files ||--o{ file_operations : changes
    proposals ||--o{ file_operations : authorizes
    background_jobs ||--o{ file_operations : executes
    graph_nodes ||--o{ graph_edges : from_node
    graph_nodes ||--o{ graph_edges : to_node
~~~

| 表/配置 | 最小字段与含义 | 关键约束或索引 |
| --- | --- | --- |
| files | file_id、relative_path、layer、visibility、observed_revision_id、indexed_revision_id、status、withdrawn_at、last_sync_at | 根目录内规范化路径唯一；稳定身份不由路径或内容哈希直接替代 |
| file_revisions | 通用：revision_id、file_id、content_sha256、snapshot_ref、created_at、敏感性标签；笔记专属：bound_source_revision_id、source_scope、body_origin、derived_from_note_revision_id、assembly_manifest | 修订不可变；同一文件同字节重复同步不新增内容修订；笔记专属字段按类型校验，内部生成清单按序持久化；快照引用仅由服务回读 |
| parsed_views | view_id、revision_id、parse_profile_hash、internal_output_ref、parse_status | revision_id + parse_profile_hash 唯一，输出必须对应已保存字节 |
| evidence_anchors | anchor_id、view_id、revision_id、locator | PDF 页及可用坐标；Markdown 节、行/字符区间；同一锚点只属于指定修订 |
| knowledge_chunks | chunk_id、view_id、revision_id、layer、text、locator、lexical、embedding、index_profile_hash | 普通关联索引 + 词法 GIN；向量维度与 profile 一致，先不要求 ANN |
| notes_meta | note_file_id、note_kind、source_file_id、reading_unit_key、title、topics、sync_status | SOURCE_BOUND 必须有一个 source_file_id；同一原件允许多篇笔记，该字段不唯一；STANDALONE 不造源绑定 |
| note_section_anchors | note_revision_id、note_section_key、source_anchor_id | 表达笔记小节到原文证据，不是原子匹配；只指向本笔记实际绑定源修订的合法锚点；未知映射不伪造 |
| atomic_units | atom_id（不可变版本）、atom_key（逻辑知识点键）、reading_unit_key、title、source_revision_id、source_scope、evidence_anchors、body_json、input_sha256、content_sha256、generation_profile_hash、status | 按源/单元/状态及标题查询；修复生成新版本，发布清单引用旧结果时不可改写；未发布不作为普通资料 |
| background_jobs | job_id、type、state、client_id/actor、input_manifest、policy_version、error | 幂等任务键及状态索引；输入绑定版本，重启不能认领别人的输入 |
| proposals | proposal_id、action_id、request_digest、base_revision、candidate_ref、target_path、target_visibility、share_scope、policy/Skill版本、approval_state | 批准同时绑定具体位置和共享范围；同一有效提案一次确认，变更请求产生新版本 |
| file_operations | operation_id、action_id、idempotency_key、request_digest、op_type、源/目标路径及预期存在性、before/after哈希、base_revision、visibility_before/after、approved_share_scope、state | 客户端与幂等键唯一；同键不同请求拒绝；源/目标都参与恢复，共享仅按合法提交的审批范围生效 |
| graph_nodes / graph_edges | 稳定节点键、类型、文件引用/规范化topic；起止键、边类型、产生该边的笔记修订、source_revision_id（若适用） | 边类型只允许下节三类；按元数据重建；不储存自动推断事实 |
| 客户端与目录政策配置 | 凭证校验材料、client_id、允许路径/资料、动作、外发目标、policy_version | MVP 可用受保护配置，无需 RBAC 平台；密钥不进入指南、模型输入或 trace |

来源绑定与生成清单的最小约束：

- SOURCE_BOUND 笔记修订必须有 bound_source_revision_id 和 source_scope；该源修订属于 notes_meta 绑定的唯一原文。STANDALONE 不填源绑定；普通原件修订不填笔记专属字段。源身份、笔记自身 revision_id 与绑定源修订不能混用。
- body_origin 表达正文来源：INTERNAL_GENERATED、EXTERNAL_AUTHORED、USER_EDITED 或 CLIENT_EDITED，由可信服务路径确定。外部请求不提供可信生成身份；编辑修订的 derived_from_note_revision_id 只引用同篇笔记的先前修订。
- assembly_manifest 是内部生成修订的结构化有序清单，至少包含 atom_id、content_sha256 及组装配置版本。发布事务内校验原子状态、源修订、范围和哈希；外部正文保存不需要它，正文编辑后的历史回溯通过旧修订完成。被历史清单引用的原子不自动清理。
- note_section_anchors 保留精确证据定位。没有细粒度证据的外部笔记只声明实际源范围；正文编辑后不确定的映射不沿用。清单和小节证据是两个职责。

源修订使用明确外键，原子清单内的引用由领域服务校验；元数据定位字段仍保留可查询列，不把全部状态埋入不透明 JSON。当前选择合并一对一来源记录、内嵌有序清单；不设置“8～10张表”目标，也不为表数合并任务、审批与文件副作用。

schema 可检查归属、修订、范围、哈希和顺序，不能证明正文语义忠实或原子只有一个知识点，仍按 03 的原文对照评测验收。

当前修订语义：observed 是最近一次已发现的磁盘版本，indexed 是已完成索引的版本。两者不同就显示待同步/待索引，不把旧索引冒充新内容。未开启 watcher 时，last_sync_at 明确“截至何时已知”；无法保证尚未发现的外部改动不存在。

受控移动保持 file_id。G2 第一轮已记录并核对文件系统身份，目录同步先核对移动与旧路径替换，再续接原身份；同字节新文件不能继承旧授权。旧记录未建立物理身份基线、硬链接或其他无法区分的情形保守处理，不能只凭路径或内容哈希认领。同内容副本不自动合并或删除，真实约束见 G2 第一轮报告。

## 5. MCP 领域工具与 Web 协议

工具接收领域参数，身份来自凭证，不接受客户端自报 OWNER。原始路径即使作为选择器，也必须解析为已登记且获授权的受管对象；input_ref 是服务登记的本次输入引用，不是任意磁盘路径。

**当前代码契约：** 已收敛以下两工具，原始检索算法与内部候选不变。阶段一两工具适配已通过30项契约测试、56项相关 PostgreSQL 测试；真实 Codex app-server（0.173.0-alpha.4.1）恰好发现 search/read_source，完成搜索、固定引用回读和未授权拒绝共3次调用，模型对话轮次0、云调用0。阶段二33项离线测试与2项新增 PostgreSQL 测试通过，缓存实验已完成；本轮候选均未满足零新增事实损失门槛，两档默认保持 off。

| 当前 MCP 工具 | 输入 | 成功业务输出 |
| --- | --- | --- |
| search | query 必填；prefix、preset 可选，preset 仅 fast/enhanced | `{evidence:[{text,source_name,source_ref}]}`；复用共享证据组装，不生成答案 |
| read_source | source_ref 必填，location 可选 | `{text,source_name,source_ref}`；按固定修订及解析视图的实际位置回读 |

仅非空时增加 warnings。模型不接收 request_id、answerability、used_preset、score、重复 location 或原始 Top5；索引覆盖和新鲜度限制通过必要 warnings 报告。内部/HTTP 评测保留原始候选、分数、定位、审计和阶段状态。成功空证据不代表全库无答案；服务错误、撤权及索引未就绪按错误返回，不能包装成缺证。

source_ref 格式为 `noodlekb://sources/{file_id}/revisions/{revision_id}/views/{view_id}?page=8`，Markdown 用 `?line_start=10&line_end=30`，身份均为 UUID。它只是定位，不是授权凭证，每次仍核验当前调用者权限。location 仅允许 `{page:8}` 或 `{line_start:10,line_end:30}`，格式必须匹配资料；行号从1开始且两端包含。省略时沿用 ref 默认位置，没有默认则报错，不读取整本 PDF。覆盖位置后返回的 ref 指向实际回读位置。

MCP 原始 Top5 固定、expansion 固定 none；kind、mode、expansion、top_k 和 allow_* 不再由模型填写。list_files 留在 HTTP/Web，旧 read 的 MCP 名称改为 read_source，retrieve_context 合入新 search，ask 不再注册 MCP；HTTP/SSE/内部评测继续保留。此处记录此前两工具的实际迁移；后续共享合成复用ask核心，旧HTTP/SSE按第3节收敛为薄适配，不按旧“最终各自生成”理由删除合成核心。

客户端连接许可由本地可信 `NOODLE_MCP_CLIENT_PROFILES` JSON 配置，键为 client_id，本人为 `$owner`；每项包含 allowed_presets（local_bm25/fast/enhanced）与 default_preset，默认须在允许列表内。未配置客户端含本人默认 local_bm25，模型省略 preset 即采用连接默认；local_bm25 不作为模型可传值。可信 profile 允许、原全局云外发政策和读取授权共同满足才外发，不通过写死 allow_* 绕过检查。显式 fast/enhanced 未配置或不获准时直接报错，不静默换档。配置示例见 [后端说明](../../backend/README.md#7-只读客户端和-mcp)。

HTTP/内部 search 保留 prefix/kind、mode 和诊断字段；显式 preset 不与 mode 同传，top_k 仅1～5；旧无 preset 的 search 保留1～20，context/ask仍限1～5。增强即使仅输出1条，内部仍按完整L20/V20与融合前20重排。翻译只发送问题，独立 QUERY_TRANSLATION_* 和全局政策继续生效，不借用生成许可；必经失败由共享 search 报错，下游不使用部分结果继续生成。有合法资料但无兼容向量仍报 VECTOR_INDEX_NOT_READY，部分覆盖不宣称全库无答案；旧 HTTP 无 preset 降级规则保留。

**C1外部首版目标（仅设计，当前未实现）：** 只注册 `search(query,prefix?,preset?)`，移除read_source的MCP注册，保留其领域服务、既有受限HTTP及未来LangGraph内部read工具。不新增query_knowledge或output参数，不预设外部answer输出；共享合成A/B先用于内部评测，质量验收后再决定外部扩展。

| 目标外部 MCP 工具 | 输入 | 目标输出 |
| --- | --- | --- |
| search | query；prefix、preset可选 | `{evidence:[{text,source_path,source_ref}]}`，必要warnings非空才出现；不生成答案 |

source_path只提供已获授权资料在知识根目录内的规范相对路径，替代标题型source_name；source_ref保留固定file/revision/view和页/行定位。宿主配置自己的根目录映射和本地读取能力，不能由服务拼接任意绝对路径或提供外部下载/回读接口。映射不存在时可使用证据正文，但无法承诺打开文件；宿主读取当前磁盘文件不证明历史引用已复核。路径复用、移动及当前文件已变更时，固定source_ref的来源身份不随路径变，外部不能把另一个当前文件当成原引用。

C1必须分别核对工具发现恰好单search、旧read_source调用不再注册、相对路径真实可定位且不越界、权限不因路径暴露扩大，以及内部固定版本read仍正常。当前schema仍text/source_name/source_ref，不能把目标source_path当已交付。历史两工具宿主验收只说明当时行为；新单工具验收另记。

共享合成内部输出仍可用status、按事项answers和去重evidence；首轮模型选合法编号，程序取实际用于合成的完整证据unit和固定位置，不要求模型造摘录或猜页码，细摘录如引入须另验。内部生成/规划独立受许可约束；纯search不借此新增正文生成外发。服务授权只能限制其返回内容，宿主若本身有磁盘读取权由宿主环境控制，不承诺MCP撤权能收回其已有本地文件权限。

以下为后续 G3/G4 领域写入设计，本轮不实现或注册：

| 拟议能力 | 主要输入 | 输出及保证 |
| --- | --- | --- |
| get_guide | scope/topic 可选 | 获授权目录用途、命名规则和受信 Skill，不返回范围外信息 |
| place_file | input_ref 或已登记 file_id、目标、expected_revision、目标共享范围、idempotency_key | 不覆盖发布；PRIVATE→SHARED 须 OWNER 确认位置和范围 |
| generate_note（拟名） | 源修订、范围、写作要求/模板、目标、幂等键；更新另含 expected_note_revision | 委托共享生成流程，继承调用者和外发限制；交付业务回执和发布修订 |
| save_note | Markdown 正文、类型、目标、预期修订、幂等键及合法来源绑定 | 共享保存校验；不要求外部提供原子组装清单 |
| status | 本服务发给调用者的业务回执标识 | 仅返回获授权业务进度和产物，不返回内部运行或对话状态 |

目录分页及 source_file_id/source_revision_id/source_scope、topics、note_kind、sync_status 等白名单过滤由 HTTP/Web 按后续笔记实现交付，不用 Top-K 搜索冒充完整目录浏览。

`generate_note`、`save_note` 和 `place_file` 共用执行规则：普通授权操作自动执行，调用者不必为每次新建回 Web；只有风险操作保存待审提案及业务回执。OWNER 在 Web 核对候选、基础版本、位置及共享范围后确认，原调用者仍用同一回执 `status` 取得最终结果。过期版本、目标占用和路径越界直接拒绝，批准也不能绕过。

显式委托的任务固定输入修订、阅读范围、写作要求/模板、调用者及目标；更新已有笔记还固定预期笔记修订。相同调用者、幂等键和摘要复用同一回执，换内容须使用新请求；实质变化使旧批准失效。跨客户端不能凭猜测回执读取候选或状态。恢复时复用兼容的已完成单元，发布前重检来源、授权和基础版本，不重复发布。外部只取得业务状态和获准产物，不取得内部对话、原子候选或检查点。

G3/G4 验证一条完整路径：A 委托生成 → 普通新建自动保存（或风险变更经 Web 确认）→ A 用原回执得到发布修订 → 授权 B 在索引完成后检索/回读。另验重复提交、重启、其他客户端查询、来源更新和撤权；直接提交正文仍走 save_note，不自动再次生成。

MVP 在 Web 提供内置任务入口，外部宿主通过上表领域工具按自己的规划执行。若以后提供 delegate_organize，须显式委托并继承调用者范围。

metadata_filters 仅接受命名字段及受限值，不能提交 SQL；指定历史修订仍按当前授权过滤。NOTE 的 source_revision_id 过滤对应 bound_source_revision_id，笔记自身修订通过 revision_id 指定。首版 MCP 只暴露笔记/原文领域能力，不暴露内部原子格式或单独的原子枚举工具。

Web/内部按第3.5节查看获授权的知识点与任务元数据；正文解释读取实际笔记及原文。save_note 不要求每个外部作者实现同一生成管道，也不把客户端源声明当作忠实度或共享批准。

Web 内部路由承接整理/笔记运行、追加约束、提案审批、工具调用结果展示、目录列表、知识点浏览和图谱查询。Web 内置任务按运行 ID 保存任务目标、已确认的资料或笔记、源修订和证据位置、笔记基础修订、目标小节、用户约束及待确认提案。「刚才那篇第二节」能唯一定位时继续原任务；有多个候选或证据不足以确定指代时，先追问并停在确认目标之前。局部改写先生成候选，页面按基础修订展示 Diff；风险改写等待确认，普通操作校验后执行。审批和取消由 OWNER 会话操作。Web 可按任务 ID 读取归属本人的进度。MCP 长操作只交付对应的业务回执。

结构化结果统一携带 request_id、status、data/error；错误至少区分 PATH_OUT_OF_SCOPE、TARGET_EXISTS、REVISION_CONFLICT、PERMISSION_DENIED、IDEMPOTENCY_CONFLICT、CROSS_VOLUME_UNSUPPORTED、PARSE_FAILED、NEEDS_OCR、INDEX_NOT_READY。真正名称在实现时冻结，前端不能解析堆栈猜错误。

引用结果保存稳定锚点引用，或等价的 view_id + 定位；服务能够唯一还原产生该定位的解析视图及源修订，不要求客户端重复填写全部字段。原件字节回读只需源修订；解析文本、小节及坐标要固定实际视图。重解析不改写旧锚点，仍被引用的旧快照和解析产物保留。

Web SSE 首版先发送不含资料正文的工具进度、approval_required 和状态，资料支撑的回答在最终授权及引用核验后交付，不提前发送未经核验的 draft_delta。断线后用 run_id 读取权威终态，断线不等于取消；不承诺完整事件回放。OWNER 的“打开本地原件”只允许已登记受管文件，不能拼接任意 shell 命令。

## 6. 安全写回与单消费者任务

### 6.1 普通操作自动执行，风险操作等待确认

| 操作 | 默认处理 |
| --- | --- |
| 授权检索/回读；新建继承原文权限的来源笔记；已授权规则内同卷、不覆盖的整理 | 校验后自动执行，保留业务回执和操作记录 |
| 改写人工编辑的笔记；扩大受众、PRIVATE→SHARED 等风险操作 | 说明具体影响，等待 OWNER 确认该提案 |
| 版本冲突、目标占用、越界或不支持的跨卷动作 | 拒绝，不以批准代替约束检查 |

采用明确条件判断，不建设通用风险评分引擎。客户端自身的确认策略独立存在；NoodleKB 的自动执行不能取消宿主自己的限制。

文件操作范围：

- 新建原件/笔记：写完整临时内容并核对哈希，以平台已验证的不覆盖原语发布。
- 替换笔记：核对基础修订和当前字节，保留旧快照，使用同卷完整临时文件原子替换。
- 移动：源、目标都在受管根目录，同卷、目标不存在，字节不变。跨卷和整批目录事务不在 MVP。

G3 在首个支持平台验证这些文件原语及占用错误，不用“先 exists 再覆盖”实现不覆盖。Windows 的同卷 os.rename 可拒绝已有目标，替换或重命名仍可能受句柄共享方式影响；明确返回占用/冲突，不提前建设通用跨平台文件引擎。[Python 行为](https://docs.python.org/3.12/library/os.html#os.rename)

文件系统与 PG 不共享事务。操作账本先持久化 PREPARED，随后写盘，记录 FILE_APPLIED，再复核当前权限、输入版本和审批条件，提交路径/修订状态为 COMMITTED。PRIVATE→SHARED 仅在合法提交时按已确认范围生效；即使磁盘文件已位于公开目录，也不能在未提交时按目录名自动公开。内容索引可以随后异步完成，以 indexed_revision 单独表示；不把“文件已提交”误称为“可检索”。

### 6.2 每个未解决操作都必须能对账

| 恢复发现 | 约束有效 | 处理 |
| --- | --- | --- |
| 目标为 after、移动时源已消失，且有可验证的本次操作归属 | 是 | 补齐 DB 提交，不重复写盘 |
| 只有目标哈希匹配，无法确认属于本次操作 | 任意 | REVIEW_REQUIRED，不自动认领、补提交或应用共享批准 |
| 目标为 after；移动时源已消失 | 否 | REVIEW_REQUIRED，保留现场，不冒充成功或盲目覆盖回滚 |
| 仍为 before；新建目标为 ABSENT；移动时源匹配且目标不存在 | 是 | 当前单写入者安全重试或清理确定未发布的临时产物 |
| 尚未落盘 | 已取消/输入过期/权限失效 | CANCELLED/FAILED，不发布 |
| 哈希不符、移动两端存在或目标被占用 | 任意 | CONFLICT，保留候选，不盲删源或覆盖目标 |

PREPARED 也可能已经落盘，恢复不能只扫描 FILE_APPLIED。普通目录同步遇到尚未合法提交且未解决的操作，包括 REVIEW_REQUIRED/CONFLICT，先对账；不能作为“外部新增”绕过审批激活索引。取消在未提交前阻止后续动作；已提交后返回已完成状态，取消不是隐含回滚。

同字节和 FILE_APPLIED 状态本身都不能证明目标仍是本次写入；G3 随实际文件原语验证可用的操作关联依据，无法证明时采用上述待审分支。OWNER 至少能查看现场与原因，取消旧操作并保留文件，或核对后显式认领、重新校验版本与授权；不能只把状态改成功并套用旧共享范围。

### 6.3 单机也要明确保证范围

MVP 以单实例互斥保证一个 daemon 负责该库写入，单消费者处理后台任务。重启确认旧实例已退出后恢复未完成任务；不实现租约过期抢占或多 Worker 接管，不把 fencing 宣称为已有能力。

运行首次执行前持久化稳定 action_id 和请求摘要。模型工具、审批恢复及任务重试复用同一幂等键；同请求返回原 operation/proposal，同键不同请求拒绝。LangGraph interrupt 恢复可能重跑节点，因此审批节点只引用既有提案，领域服务读取权威审批账本后执行。[官方恢复语义](https://docs.langchain.com/oss/python/langgraph/interrupts)

批准绑定具体提案和请求摘要，包含变更目标、候选内容或动作、基础修订和共享范围。待执行的提案在用户追加约束后发生实质变化时，保存为新提案，旧提案停止执行，新提案等待 OWNER 确认。应用在执行前复核当前提案、批准、权限和基础修订。Web 与外部调用共用这条规则。

服务内串行和哈希复核不等于对任意外部编辑器的文件系统 CAS。严格保护人工修改时另存候选并合并，不声称任意并发不丢写；历史快照也不等于任意时点整库一键回滚。

## 7. 授权、私密内容与外发

OWNER 是可信本地主控；每个外部凭证绑定 client_id 和 AccessContext。默认 shared 配置只读公开分区，本人可明确授权特定 PRIVATE 目录/资料及动作。参数只能缩小范围，稳定 ID、历史修订、列表、任务查询和图谱端点也不能绕过当前授权。

读取使用一份权威的已生效对象/修订授权，而不是只回看历史提案：实际范围为客户端允许范围与当前对象受众、允许修订的交集。G1 按实际读写路径选择受保护配置或小表保存生效授权，明确由合法提交更新，不引入完整 RBAC。只批准当前修订不自动开放全部历史；历史 read 同样检查明确的修订范围。

SOURCE_BOUND 笔记跟随实际绑定来源的当前授权，MVP 不提供脱离原文的独立分享。原文受众与允许修订的限制同时约束派生笔记、片段、历史入口和图查询，不能用笔记绕过原文撤权。扩大原文共享的确认须说明受影响的来源笔记；STANDALONE 独立记录按自身权限管理，私人批注不连带公开。已被客户端取得的内容无法靠撤权收回。原件撤回只改变当前证据状态，不等于取消一切历史授权；获授权的指定历史回读仍按当前授权判断。

00_inbox/ 是可选的 PRIVATE 投递缓冲，默认仅 OWNER Web 可见和检索；外部 get_guide 可说明投递方式，但不罗列其中内容、私密目录细节或数量。外部 MCP 的 search、read_source 与 HTTP/Web 列表、元数据过滤执行这一规则，内部/Web 原子查询也按其调用者授权执行；不能仅靠界面隐藏或过滤目录名实现隔离。OWNER 对具体 PRIVATE 目录/资料的显式授权仍然有效，必须在服务端按范围识别。

后台继承原 actor/client_id、输入清单和政策版本。外部合法投递只获得自己的任务回执查询权；scoped_input_grant 仅允许内部任务处理该次输入的特定 file_id/revision_id，不直接变成 MCP 的私密读取能力，也不授予其他 Inbox 资料。需要让外部直接读回私密输入时，由 OWNER 另行显式授权；执行、恢复及提交前重检当前授权。

PRIVATE→SHARED 是可见性变更，必须在归位提案中列明 OWNER 将确认的位置及共享范围，一次审批同时覆盖该具体移动/新增和共享动作。审批前保持 PRIVATE，审批后也只对确认对象及获授权客户端生效。低风险自动新增仅适用于保持原可见性、或已公开资料的明确规则；分类置信度、文件名及目标目录默认值都不能代替共享确认。private 派生内容继续 private，原件归位不自动公开无源独立记录、私人批注或内部原子；来源笔记仍按绑定原文的当前权限判断。

服务内模型和解析 API 调用受独立外发政策控制，可读权限不自动允许发给任意 provider。**外部宿主获准读取内容后，如何向自己的模型发送由该宿主控制，NoodleKB 无法强制追踪或阻止。** 同一 OS 账号直接读盘也不属于应用层权限隔离保证。本地优先表示资料和管理底座本地保存，不表示所有模型调用离线。

每条云解析、查询翻译、文档/查询 Embedding、重排和生成请求都在出站前分别核对调用者、实际发送内容与目标 provider。翻译核对原问题，查询编码核对原问题和译文，重排核对原问题及获准候选正文与元数据。发送候选和交付结果前复查检索授权。随各适配器接入验收，调用前已拒绝时不得发起该请求。执行中撤权阻止后续请求并在结果交付前复核，但不能承诺撤回已经发出的网络请求或内容。用替身服务核对允许/拒绝路径即可，不为验权限重复付费调用模型。

### Inbox 边界的最小验收样例

| 样例 | 预期 |
| --- | --- |
| OWNER 同步 Inbox 中可解析文件，未归档 | OWNER 可检索和回读，显示待整理，不要求先移动 |
| 默认 shared MCP 客户端指定 Inbox 路径、文件 ID 或元数据过滤 | 无私密内容泄漏；列表/搜索不返回私密池，read 仍受当前授权拒绝 |
| 外部投递文件后查询自己的 receipt/job | 可得必要进度和待确认状态；不能凭回执遍历 Inbox、读取私密正文或原子 |
| 模型将 PRIVATE 输入分类到 SHARED 目录 | 提案待 OWNER 明确确认位置和共享范围，审批前不公开；拒绝后不迁移或降密 |
| OWNER 一次确认同一提案的位置与共享范围 | 执行后仅对授权客户端可见，不再对相同变更重复确认；不连带公开其他私人内容 |
| OWNER 显式授权某客户端读取指定 PRIVATE 文件 | 仅该范围可以读，不扩大为整池访问；该资料仍不自动进入公开图 |
| 待审资料、PRIVATE 笔记或未确认共享的 Source | 不进入公开图，不通过边、标题和主题计数泄漏 |

以上是待实施的接口契约用例，不是本轮已完成的业务测试。

## 8. MVP 轻量知识图谱

图谱从 **经确认 SHARED 公开知识分区的已发布 notes Markdown（章节、概览及独立记录）** 解析，公开表示允许共享，非发布到互联网。OWNER 的 private 笔记也不自动加入该图；private 仍可按授权检索和阅读。

| 节点/边 | 唯一来源及语义 |
| --- | --- |
| Source | 已登记公开原件的稳定 file_id |
| Note | 当前有效、公开且可见的笔记 file_id |
| TopicHub | 笔记显式 topics 规范化得到的标签；只是主题入口 |
| Note → Source：源自 | 通过已校验单源绑定生成，保留实际 source_revision_id；不代表每句话已被证明 |
| Note → TopicHub：属于主题 | YAML topics；标签可以人工修改 |
| Note → Note：双链引用 | 正文中明确存在并成功解析的双链，不自动预测相似关系 |

知识点原子留在内部生成与元数据模型中，不生成独立图节点；只有发布笔记的显式 topics 生成 TopicHub，不把每个 atom 标题自动升为主题。

关系存入 PG 普通 graph_nodes/graph_edges。它们是可删除重建的投影，不是另一套事实来源；不引入 Neo4j、三元组推断、语义自动织链或 GraphRAG。

重建或增量更新读取正式公开笔记的有效修订，校验来源和显式链接，替换其旧投影。笔记提交、同步、可见性变化及撤回会使相关投影更新；源内容更新后显示 STALE，源自边仍记录该笔记实际依据的旧修订。展示前再关联当前文件状态和权限过滤，不能仅信缓存可见性。

双链只连接成功解析的已登记 Note 目标；其他普通文件链接仍可保留为正文链接，不转成第四类图边。双链缺失、重名、指向 private 或范围外目标时，标记未解析，不任意选同名笔记、不生成带私密标题的伪节点。Source 端点也须已确认 SHARED 且获授权；边两端任一不可见则不返回该边。主题计数只基于当前可见节点，不能泄漏 private 数量或标签。

前端只做当前目录/选中文档相关图的展示、基本缩放与点击跳转。Source 节点可打开当前原文，源自边的回读入口按绑定修订打开证据，界面标清两者；STANDALONE 可有主题和双链，不能伪造源自边。验收看关系可解释、点击正确、更新正确及不越权，不以边越多为越好。

## 9. 可观测性、交付与后续边界

结构化 trace 至少关联 request_id、job/run_id、client_id、action_id、输入修订、Skill/模型/profile 版本、调用耗时、错误及实际 usage。原子规划、局部修复、章节组装分别记录单元/知识点键和采用哈希，便于定位哪一步出错；默认不记录密钥和完整私密正文；未知 usage 记 unknown，不记 0。不要求首版部署独立可观测平台。

解析、建索引、检索、生成和文件提交分别计时计费。图谱、笔记或解析产物不能给自身效果自证；用 [03 阶段评测](./03-refactor-keep-drop-and-roadmap.md) 的冻结样例判断，保留负结果。

TXT、DOCX、问答工具内部的自主循环检索、实时监听、两档之外的复杂重排、近似索引、多 Worker 和完整 CLI 第二产品接口不进入 MVP 简历。它们只能在 MVP 实际可用后，由新需求或失败样例触发下一步规划。
