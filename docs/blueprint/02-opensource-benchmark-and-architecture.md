# 02. 开源实践与 MVP 系统架构

初稿：2026-12-02；更新：2026-12-06。本文定义完整 MVP 目标；G1资料底座与G2知识服务工程验收已完成，包括正式BM25、双档检索和真实Codex固定回读；Web、内置 Agent 与笔记等按后续阶段实施。需求以 [01 需求规格](./01-requirements-specification.md) 为准，验收见 [03 实施与评测](./03-refactor-keep-drop-and-roadmap.md)，取舍见 [05 决策记录](./05-key-design-decisions.md)。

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

单常驻后端、单后台消费者、一套PostgreSQL和一个受管文件根目录。MCP是外部产品入口，维护CLI不另开一套索引或资料库。

~~~mermaid
flowchart TB
    WEB["Web平台"] <--> AGENT["内置LangGraph：自己的会话与任务循环"]
    HOST["外部桌面Agent：自己的会话与任务循环"] <--> MCP["MCP：仅NoodleKB_Search"]
    AGENT --> KNOW["共享知识证据服务：规划、召回、原文组织、证据判断"]
    MCP --> KNOW
    KNOW --> PG["PostgreSQL：身份、索引、授权及版本"]
    KNOW --> FILES["本地不可变快照与解析结构"]
    KNOW --> AGENT
    KNOW --> HOST
    AGENT --> READ["内部精准read：固定修订、视图、页行"]
    AGENT --> TASK["整理与笔记：受信Skill、任务、风险确认和写回"]
    TASK --> PG
    TASK --> FILES
    HOST -. "用户打开阅读界面" .-> WEB
~~~

fast不调用生成LLM，只对原query向量Top5严格按余弦阈值粗筛，补齐原文后交付；enhanced复用一次Query规划，对每个子问自己的候选并行判断，最多3路。模型只选证据编号，代码绑定题号、固定来源去重并返回统一JSON，不生成完整答案。内外Agent各自组织回复，精准read保留内部，Web与LangGraph仍待G3。

性能执行保留相同召回公式：入口在PG内建立仅本请求可用的向量临时快照，提交后不持活动事务等待模型，结束finally清理；后续排名只传查询向量。fast跳过词法准备；enhanced许可检查后由网络worker合批向量化≤6条表达，主线程同时逐问BM25，随后主线程查V20/RRF20，再做既有最多3路重排并按子问序合并。失败先等待worker结束再释放scope。需要数据库TEMP权限，每请求占一个连接，不改正式索引或授予范围。

启动只预热公开短句的本地分词/参考计数；四provider复用lazy HTTPX池，stop保留重启，close最终回收。增强顶层只计retrieval_seconds墙钟时间，work细项留detail、不重复相加；BM25仍为单槽缓存，不扩MCP输出。资源生命周期及执行细节见[后端说明](../../backend/README.md#检索计时与执行方式)。

既有HTTP ask/context/search保留兼容和历史评测，当前实时授权语义不变；MCP新链路在入口固定本次授权范围，撤权/源更新对新请求生效。未来整理、笔记等写操作仍按提交时当前权限与版本判断。

MCP采用共连同一daemon的Streamable HTTP；必要薄代理只转发，不复制索引或业务逻辑。宿主打开Web链接仍须Web自身授权。协议不自动同步聊天记忆，也不替代目录授权。[MCP传输说明](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)

## 3. 用户资料、内部原子与主流程

G2第五轮已完成两档检索接入及当时的HTTP/MCP工程验收，保留历史质量缺口。本轮另实现单工具NoodleKB_Search、原文补齐、Query规划与证据选择，并按已授权范围做真实对照。固定引用仍使用file_id、revision_id、view_id和locator，不携带凭证。MCP读取受入口捕获的范围约束；既有HTTP读取仍按当前授权核对，二者不混称。

G3先完成笔记保存与安全写回，再实现可独立运行的笔记生成工作流：固定原文范围 → 内部知识点原子 → 章节Markdown → 保存与索引。前期用OWNER受限HTTP接口或最小开发脚本提交任务、查看进度、续接、取消及确认风险操作，不先制作前端或另做CLI产品。工作流通过后，再制作统一React/TypeScript/Vite工作台，接入真实笔记、资料/任务、两档搜索、原文对照和编辑；此时实测PDF字节加载/Range、固定版本跳转、浏览器授权与缓存，再确定Web路由。之后接入LangGraph个人Agent及自主整理。G3结束时关闭外部宿主，仍能完成工作台主流程。G4再做轻量图谱、宿主打开Web阅读链接、三宿主完整接入及安装发布验收。

### 3.1 四类内容

| 对象 | 保存与索引方式 | 不能混淆的地方 |
| --- | --- | --- |
| 原件 SOURCE | 用户拥有的 Markdown/PDF，内容修订保存不可变快照 | 文件改名不改变身份；同内容两个副本仍可有不同身份 |
| 解析视图 | 原件某修订的文本、结构及定位，保存在内部目录/表；由它生成 SOURCE 检索块 | 是原件的机器可读视图，不另算一份独立知识 |
| 单源精读笔记 NOTE | 一份原件可有多篇概览/章节笔记；每篇 Markdown 绑定其实际源修订、阅读范围和锚点，可检索 | 来源归属可校验；正文是否忠实仍要评测，不能靠外键证明 |
| 独立经验记录 NOTE | 显式标 STANDALONE 的用户或 Agent 沉淀，可检索 | 不伪造原文绑定，不自动捕获所有会话 |

内部生成组件另有 atomic_units：一个原子围绕**单一知识点**组织内容，可含定义、条件、公式、例子与证据，不等于一句话事实。原子正文和可查询元数据保存在内部 PostgreSQL，不为每个原子创建用户 Markdown。正式原文 SOURCE 与已发布笔记 NOTE 仍是主检索层；原子不形成第三份向量资料，也不成为第四种图节点。

### 3.2 资料整理与入库

1. 默认保留可选的 00_inbox/ 作为投递缓冲，也可显式导入或直接扫描已纳入管理的现有目录。Inbox 不强制使用，不是检索前置关卡；其中新资料默认 PRIVATE，仅 OWNER 默认可见，Web就绪前由受限接口访问。登记文件身份，核对字节并保存源修订。
2. 按整理任务预定范围读取文件名、类型、标题及配置允许的摘要/正文；依据仍不足时说明原因或澄清，不因缺口追加读取。普通 Markdown 没有 Frontmatter 合法，不因此报错。
3. 整理运行加载受信 Skill、目录用途和命名规则，输出源身份、目标位置/名称、动作及依据摘要。
4. 领域服务校验当前源版本、源/目标范围、同卷、不覆盖和政策。保持原可见性或符合已公开资料规则的低风险新增可预授权执行；从 Inbox PRIVATE 转为 SHARED 时，提案必须明确目标位置和共享范围，由 OWNER 一次确认。不能因模型分类、重命名或目标目录叫 shared 就自动降密。
5. 解析和索引独立完成。新资料可以先归位再索引；等待分类时也可在原位索引，成功解析后供 OWNER 的问答检索并显示待整理。尚未确认共享时，外部MCP NoodleKB_Search不得取得该私密池证据；HTTP列表与读取也按授权拒绝。
6. 解析缓存键由内容哈希、解析器版本和配置构成；不根据文件名猜缓存兼容。移动通常只更新位置；进入 Embedding 的正文或标题上下文变化时，只重建受影响索引。

“全部资料”相对于调用者授权计算：OWNER 可检索已成功索引的 Inbox 原件、原件区和笔记区；默认外部 MCP 仅查询已确认 SHARED 且位于自身授权范围内的资料。OWNER 可另行显式授予特定 PRIVATE 范围，不能把“投递过文件”当作这种授权。内部配置、候选草稿、解析缓存、历史快照不会作为普通新资料重复召回。未支持/解析失败/需 OCR 的文件保留明确状态。

目录归位和公开共享放在同一份具体提案或批次预览中，OWNER 确认位置与共享对象/范围一次即可，不为同一项操作增加第二次重复确认。变更目标或共享范围后才需要新的确认。该确认列明资料及受影响的来源笔记；无源独立记录、私人批注和内部原子不因此公开。

### 3.3 单工具NoodleKB_Search的Query规划、原文组织与证据选择

~~~mermaid
flowchart TD
    A["NoodleKB_Search：query、可选prefix/preset"] --> S["入口冻结授权资料、修订和视图"]
    S --> P{"档位"}
    P -->|fast| F["原query Embedding → 精确余弦Top5"]
    F --> T["核固定来源；严格score > 阈值，默认0.60"]
    T --> FC["有界补齐命中结构段、合并重叠；0～5段"]
    P -->|enhanced| Q["一次规划LLM：最多3个子问及中英表达"]
    Q --> L["各子问双语BM25 L20"]
    Q --> V["中英合批编码、分别单位化合并 → 各子问V20"]
    L --> R["2:3 RRF、k10 → 各子问20"]
    V --> R
    R --> RR["最多3路并行重排，各取5"]
    RR --> U["轮转汇合去重 → 有界补齐、合并原文"]
    U --> J["按本路命中分派，最多3路LLM筛选ID"]
    J --> EC["代码绑定子问题号、按固定来源去重；最多15段"]
    FC --> O["统一preset/status/questions/results，片段关联question_ids"]
    EC --> O
~~~

产品仅fast/enhanced，默认fast。fast只需查询Embedding许可和兼容向量，不能称完全离线；不需回答模型或正文外发许可。enhanced仍需正文判断、规划和重排各自配置/许可，条件不足报错不降级。BM25保留增强内部及HTTP诊断/评测，不形成第三档。

**入口范围。** 一个短数据库快照事务捕获获授权chunk、文件/修订/视图、词项、兼容向量和相对路径，模型调用前关闭事务。之后只对捕获记录做BM25与精确余弦，内部精准读取只允许捕获三元组。撤权/资料更新对下次请求生效，不为重排与交付增加实时鉴权阶段；HTTP旧路径保持原live语义。

**原文组织。** 复用qa_context/neighbor_context及MinerU结构位置：小chunk定位后补齐命中所在Markdown结构段或PDF块；同一固定修订/视图内，Markdown不跨标题、PDF不跨页。按真实原文位置合并重叠，单命中扩展1800参考token；取消固定全局6000裁剪，保留原始独立命中，再增加有界补齐内容，超长单元有界处理。不是全文父章节读取，也不新增父子数据库。计数器是参考，提供方账单另记。

**计数口径。** 原6000计的是含内部引用定位的渲染文本，既不是实际API消息长度，也不是模型硬窗口；现已取消该固定总限，上下文策略更新为v3。每次发送按真实消息内容、128参考token余量和输出预留检查配置预算；超限在发送前报错，不自动截片、不返回no_match。计数器不是提供方精确tokenizer。Q1/Q2保持各自检索和筛选，同一片段可被两路独立命中并在筛选后合并题号，不新增跨路共享池。

**证据判断。** fast没有后置LLM，仅按严格余弦阈值粗筛；enhanced每路模型读取本路候选，内部返回status/selected_ids，允许多段互补。程序映射真实正文/出处并绑定子问题号。增强对外保留原有聚合matched/partial，将内部no_match映成no_results；fast仅matched/no_results。模型状态是对本次候选的判断，不证明全库可答，故障明确报错。

**返回范围。** 两档统一preset、status、questions、results；每段text、question_ids、source_path、source_ref。fast仅原问，代码填[1]表示候选关联；enhanced保留所有子问及筛选后题号，同片合并[1,2]。空结果仍保留preset/questions，未规划时questions=[原问]。fast状态matched/no_results，增强matched/partial/no_results；不返回supports、内部ID、missing、coverage、分数或长答案。

**采用依据。** 借鉴[LlamaIndex查询分层](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/query_engine/retriever_query_engine.py)及[结构化Refine](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/response_synthesizers/refine.py)允许材料不足的思路，但不引入其运行时或逐批布尔丢弃逻辑。输出借鉴[Dify空结果数组](https://docs.dify.ai/en/self-host/use-dify/knowledge/external-knowledge-api)的简洁形式，自行补充状态和支持事项。原文补齐、证据筛选和规划分别做对照；结果见[评测说明](../../evals/README.md)，不凭LLM自报状态证明有效。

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

生成工作流直接读取已固定修订和解析视图中的选定章节、页段或行段，利用MinerU目录与解析块组织材料；检索Top5不能替代整章原文。此处“阅读计划”仅指一次生成任务的章节/单元清单，不新增长期学习计划产品。步骤由任务服务明确调度，先复用现有单daemon及任务机制，不为生成流程提前构建个人Agent或新增独立队列。

1. **冻结输入与阅读计划。** 识别资料类型和目录，冻结源修订、Skill、模板及规划版本。每个阅读单元包含稳定 unit_key、source_scope、target_path、状态和已发布 note_id。目录不可靠时先生成概览或由用户调整颗粒度，不一次把整本书塞进上下文。
2. **规划与生成原子。** 单元中的 atom_key 是稳定知识点键，不是跨资料 Concept 身份；它与章节 unit_key 分开。原子可以完整表达某个知识点的定义、前提、公式、例子和原文依据。按实际知识点划分，不机械把每句话拆成记录，也不做跨源语义归并。
3. **内部持久化。** atomic_units 保留稳定 atom_key、不可变 atom_id、正文、标题、源修订/范围、证据、输入/内容哈希、生成 profile 和状态，支持局部重试及元数据查询。修复产生新结果，不改写已被历史笔记采用的版本；未发布结果只用于获授权的生成任务。
4. **确定性组装。** 根据阅读计划的顺序、标题和模板组合原子，内部生成的 NoteRevision 保存有序 assembly_manifest；清单包含采用的 atom_id 和内容哈希，顺序由数组位置表达，可内嵌为结构化字段。小节到原文证据的映射另行保存，不追踪每个小节与原子的持续匹配。模板不悄悄新增需证据的事实；默认不再调用模型重写整章。
5. **发布前校验与执行。** 普通新建笔记继承来源权限，校验通过自动发布；修改人工笔记或扩大共享等风险变更等待具体提案确认。每个采用原子必须绑定同一实际 SourceRevision，原子证据范围应落在该笔记声明的 source_scope 内；既定材料不足时保留缺证状态，等待用户明确调整范围后再生成，不自动读取其他章节。检查顺序、哈希、锚点、目标授权和基础笔记修订，再逐篇发布。某单元失败不抹掉其他已完成章节。
6. **检查点及幂等。** 同一 source_file_id 允许多篇 Note，不能设唯一键。检查点复用匹配源修订、unit_key/atom_key、范围、生成策略/Skill/模板及组装版本。幂等按稳定 note_id、计划单元和请求摘要保护，不按“该书已生成过”整批跳过。旧库原子和正文不直接导入新库。
7. **用户或客户端编辑。** 正文改变生成新 NoteRevision，以 body_origin 标 USER_EDITED/CLIENT_EDITED，记录 derived_from_note_revision_id。新修订不携带旧 assembly_manifest 作为当前正文匹配证明；旧清单仍属于原生成修订。read 和检索以实际 Markdown 为准，重生成只形成候选。仅标题/topics 等元数据变化，且服务确认正文和源绑定未变时，可沿用原生成清单。无法确认仍有效的小节证据映射应清除或降级到实际来源范围；不做逐小节原子哈希匹配。
8. **原件更新。** 绑定旧源修订的笔记及相关原子标过期，历史版本保留。用户可以选择只复核/重生成一篇，不能自动拿过期原子拼成“最新”正文。
9. **外部宿主直接保存。** 宿主提供 Markdown、笔记类型、目标和版本条件；SOURCE_BOUND 另带源文件、源修订和阅读范围，STANDALONE 不带伪造来源。服务校验绑定、权限、范围与版本后保存，不要求原子候选或 assembly_manifest，也不二次规划或强行原子化。初次外部正文记 EXTERNAL_AUTHORED，正文编辑按上一项记录。内部生成与外部保存共用领域校验和写入协调器，只有内部生成路径提供并验证原子清单；客户端不能自报可信生成来源。

已发布章节笔记复用G2检索服务；草稿与失败Atom不进入普通检索。生成机制先验输入变化、局部重试与安全发布，再用真实多章节资料验来源支撑、内容覆盖、引用准确、可读性和成本；不能以“文件保存成功”代替“笔记质量合格”。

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

身份来自凭证，不接受模型自报OWNER。外部当前仅注册一个工具：

| 工具 | 输入 | 成功输出 |
| --- | --- | --- |
| NoodleKB_Search | query必填，1～512字符；prefix限定相对目录/文件；preset可选fast/enhanced | 统一preset/status/questions/results；fast两状态，增强保留partial；片段含question_ids与固定出处 |

~~~json
{"preset":"enhanced","status":"partial","questions":["子问一","子问二"],"results":[{"text":"实际原文","question_ids":[1],"source_path":"sources/example.pdf","source_ref":"固定版本及位置引用"}]}
~~~

没有选中片段时统一为no_results，results=[]，仍保留preset/questions；fast有粗筛结果为matched。增强保留matched/partial/no_results，即模型判断全部/部分支持/无选中片段；partial不能在出口合并成matched。内部no_match协议保留，出口改名；错误走MCP错误通道。旧search不作为别名注册，内部函数和HTTP路径不改名。

source_path为获授权资料根相对路径，绝不返回任意绝对路径。source_ref形如noodlekb://sources/{file_id}/revisions/{revision_id}/views/{view_id}?page=8，Markdown用line_start/line_end，身份均为UUID；引用定位不是凭证。宿主自行配置资料根映射并用自己的读取能力打开当前文件，路径变化或复用不能改变固定引用；没有映射也可使用返回正文，不能承诺能打开历史原件。

read_source、list_files、retrieve_context、ask均不注册MCP。精准read保留领域服务/受限HTTP及未来LangGraph内部tool；列表留HTTP/Web，HTTP ask/SSE保留兼容。历史两工具宿主验收保留当时语义，本轮单工具发现与调用另验。

可信NOODLE_MCP_CLIENT_PROFILES按client_id配置allowed_presets、default_preset和可选allow_evidence_cloud（默认false）；本人用$owner。allowed_presets仅接受fast/enhanced，default_preset必须在其中。未配客户端默认fast但allow_evidence_cloud为false，缺少许可或配置直接报错；含local_bm25的旧profile须人工升级，不自动取得云许可。fast/enhanced还需allow_evidence_cloud与NOODLE_ANSWER_ALLOW_GENERATION_CLOUD，才能发送候选正文做证据判断；enhanced规划复用QUERY_TRANSLATION配置和许可，向量及重排继续独立许可。模型不传kind/mode/expansion/top_k/allow_*，不能自己升权。

提供方临时失败最多重试一次，原timeout预算限制第二次发送启动及过期结果交付，不承诺同步IO硬截止；每次发送重验外发许可与预算；云失败不退回词法或未重排候选。错误区分阶段、安全原因和次数，不将超时称为欠费，完整规则见[后端说明](../../backend/README.md#提供方失败与有界重试)。

MCP使用入口捕获的本次资料权限与版本范围，不重复live鉴权；撤权从新请求生效。HTTP原search/context/ask的参数、诊断输出和实时检查保留，preset仍不能与mode同传；HTTP旧fast/enhanced不会因此自动启用MCP的规划/证据LLM。后台写入不沿用读快照，仍在提交前复核当前授权和版本。

以下为后续 G3/G4 领域写入设计，本轮不实现或注册：

| 拟议能力 | 主要输入 | 输出及保证 |
| --- | --- | --- |
| get_guide | scope/topic 可选 | 获授权目录用途、命名规则和受信 Skill，不返回范围外信息 |
| place_file | input_ref 或已登记 file_id、目标、expected_revision、目标共享范围、idempotency_key | 不覆盖发布；PRIVATE→SHARED 须 OWNER 确认位置和范围 |
| generate_note（拟名） | 源修订、范围、写作要求/模板、目标、幂等键；更新另含 expected_note_revision | 委托共享生成流程，继承调用者和外发限制；交付业务回执和发布修订 |
| save_note | Markdown 正文、类型、目标、预期修订、幂等键及合法来源绑定 | 共享保存校验；不要求外部提供原子组装清单 |
| status | 本服务发给调用者的业务回执标识 | 仅返回获授权业务进度和产物，不返回内部运行或对话状态 |

目录分页及 source_file_id/source_revision_id/source_scope、topics、note_kind、sync_status 等白名单过滤由 HTTP/Web 按后续笔记实现交付，不用 Top-K 搜索冒充完整目录浏览。

`generate_note`、`save_note` 和 `place_file` 共用执行规则：普通授权操作自动执行；只有风险操作保存待审提案及业务回执。OWNER核对候选、基础版本、位置及共享范围后确认：Web就绪前通过受限接口或最小开发脚本，之后在Web完成，二者使用同一确认服务。原调用者仍用同一回执`status`取得最终结果。过期版本、目标占用和路径越界直接拒绝，批准也不能绕过。这些外部工具仅在对应写入服务完成后按实际需要确定和注册，本次不增加MCP工具。

显式委托的任务固定输入修订、阅读范围、写作要求/模板、调用者及目标；更新已有笔记还固定预期笔记修订。相同调用者、幂等键和摘要复用同一回执，换内容须使用新请求；实质变化使旧批准失效。跨客户端不能凭猜测回执读取候选或状态。恢复时复用兼容的已完成单元，发布前重检来源、授权和基础版本，不重复发布。外部只取得业务状态和获准产物，不取得内部对话、原子候选或检查点。

G3/G4 验证一条完整路径：A 委托生成 → 普通新建自动保存（或风险变更经 OWNER 确认）→ A 用原回执得到发布修订 → 授权 B 在索引完成后检索/回读。另验重复提交、重启、其他客户端查询、来源更新和撤权；直接提交正文仍走 save_note，不自动再次生成。

MVP 在 Web 提供内置任务入口，外部宿主通过上表领域工具按自己的规划执行。若以后提供 delegate_organize，须显式委托并继承调用者范围。

metadata_filters 仅接受命名字段及受限值，不能提交 SQL；指定历史修订仍按当前授权过滤。NOTE 的 source_revision_id 过滤对应 bound_source_revision_id，笔记自身修订通过 revision_id 指定。首版 MCP 只暴露笔记/原文领域能力，不暴露内部原子格式或单独的原子枚举工具。

Web/内部按第3.5节查看获授权的知识点与任务元数据；正文解释读取实际笔记及原文。save_note 不要求每个外部作者实现同一生成管道，也不把客户端源声明当作忠实度或共享批准。

Web 内部路由承接整理/笔记运行、追加约束、提案审批、工具调用结果展示、目录列表、知识点浏览和图谱查询。Web 内置任务按运行 ID 保存任务目标、已确认的资料或笔记、源修订和证据位置、笔记基础修订、目标小节、用户约束及待确认提案。「刚才那篇第二节」能唯一定位时继续原任务；有多个候选或证据不足以确定指代时，先追问并停在确认目标之前。局部改写先生成候选，页面按基础修订展示 Diff；风险改写等待确认，普通操作校验后执行。审批和取消由 OWNER 会话操作。Web 可按任务 ID 读取归属本人的进度。MCP 长操作只交付对应的业务回执。

后续写入与业务回执结构携带 request_id、status、data/error；MCP NoodleKB_Search使用上面的精简格式。错误至少区分 PATH_OUT_OF_SCOPE、TARGET_EXISTS、REVISION_CONFLICT、PERMISSION_DENIED、IDEMPOTENCY_CONFLICT、CROSS_VOLUME_UNSUPPORTED、PARSE_FAILED、NEEDS_OCR、INDEX_NOT_READY。真正名称在实现时冻结，前端不能解析堆栈猜错误。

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

00_inbox/ 是可选的 PRIVATE 投递缓冲，默认仅 OWNER 可见和检索；外部 get_guide 可说明投递方式，但不罗列其中内容、私密目录细节或数量。外部 MCP 的search与HTTP/Web列表、元数据过滤执行这一规则，内部/Web 原子查询也按其调用者授权执行；不能仅靠界面隐藏或过滤目录名实现隔离。OWNER 对具体 PRIVATE 目录/资料的显式授权仍然有效，必须在服务端按范围识别。

后台继承原 actor/client_id、输入清单和政策版本。外部合法投递只获得自己的任务回执查询权；scoped_input_grant 仅允许内部任务处理该次输入的特定 file_id/revision_id，不直接变成 MCP 的私密读取能力，也不授予其他 Inbox 资料。需要让外部直接读回私密输入时，由 OWNER 另行显式授权；执行、恢复及提交前重检当前授权。

PRIVATE→SHARED 是可见性变更，必须在归位提案中列明 OWNER 将确认的位置及共享范围，一次审批同时覆盖该具体移动/新增和共享动作。审批前保持 PRIVATE，审批后也只对确认对象及获授权客户端生效。低风险自动新增仅适用于保持原可见性、或已公开资料的明确规则；分类置信度、文件名及目标目录默认值都不能代替共享确认。private 派生内容继续 private，原件归位不自动公开无源独立记录、私人批注或内部原子；来源笔记仍按绑定原文的当前权限判断。

服务内模型和解析 API 调用受独立外发政策控制，可读权限不自动允许发给任意 provider。**外部宿主获准读取内容后，如何向自己的模型发送由该宿主控制，NoodleKB 无法强制追踪或阻止。** 同一 OS 账号直接读盘也不属于应用层权限隔离保证。本地优先表示资料和管理底座本地保存，不表示所有模型调用离线。

模型和解析调用分别受对应本机政策和调用者许可控制。MCP入口确定本请求的服务配置、资料范围与外发许可，查询规划只发送问题，向量只编码查询，重排及证据选择只发送本请求获准候选；模型不能通过参数扩大权限。请求开始前拒绝时零外发，预算拒绝仍阻止发送。撤权/源更新对新MCP请求生效，不承诺收回在途或已发送内容；HTTP旧实时检查与后台发布保护保留，用替身验证边界，不为鉴权重复付费。

### Inbox 边界的最小验收样例

| 样例 | 预期 |
| --- | --- |
| OWNER 同步 Inbox 中可解析文件，未归档 | OWNER 可检索和回读，显示待整理，不要求先移动 |
| 默认shared客户端搜索Inbox，或通过HTTP枚举/读取私密对象 | MCP入口范围不含私密池；HTTP列表和精准读取按当前授权拒绝；MCP不注册list/read工具 |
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
