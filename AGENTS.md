# NoodleKB 协作与仓库约定

本仓库是独立重构工程。旧 Noodle Agent 仅作只读参考，不重置旧仓库或迁移私人知识正文。

## 实施与教学

- 从 README.md、docs/blueprint/README.md 和当前本地 PLAN 开始，只细化当前任务；公开检出不要求存在忽略的 execution 目录。
- 每轮解释目标、选型、一个简单备选、架构位置、代码入口、问题处理和必要验证。用一个具体问题贯穿，专业词首次出现给通俗解释。
- 交付后先共同复盘；真实追问与解答补入本地报告，不由 AI 代填“已掌握”。未经用户继续指令不自动推进下一阶段。
- 按范围做最小充分验证。同版本同环境结果可复用；文档检查不升级成全量业务、云模型或压力测试。
- 在本地 main 小步提交，保护其他会话未提交改动；按暂存清单审阅并普通 push，不强推、不改全局 Git 配置。Release 与标签另按明确发布指令。
- 用户资料、凭证、数据库、解析缓存、逐题轨迹不入仓。PLAN、Review、实施复盘与求职稿留在已忽略的本地目录；公开文档只保留使用契约、设计及选定实测摘要。

## 当前边界

- G3按笔记保存基础 → 笔记生成工作流 → Web工作台 → LangGraph个人Agent → 自主整理推进。先通过OWNER受限接口或最小开发脚本验工作流，再接前端；不把固定生成流程当作Agent自主能力，不提前扩充MCP工具。

- G1 资料身份/修订/解析/同步和 G2 BM25、向量、RRF、重排及兼容 HTTP 问答已交付。G3-B首轮已交付完整短课件的Atom/Markdown生成纵切片；G3-C 工作台与 G3-D 有界问答/单节修改已做开发环境验收；笔记正文索引、对话发起生成、自主整理、全书与图谱仍待后续。不把开发验收写成发布。
- MCP 默认仅 NoodleKB_Search(query,prefix?,preset?)；宿主视觉、候选与发布工具分别可选择启用且必须授权。不注册 read_source、list_files、retrieve_context 或 ask。内部/HTTP 精准历史回读继续保留。外部宿主用自己的文件工具打开当前原件，不等于历史版本回读。
- MCP两档统一preset/status/questions/results字段；fast仅matched（分数粗筛有结果）/no_results；enhanced保留matched（模型判断本次问题均有支持）/partial（部分支持）/no_results。不把格式统一扩大为状态二值化，语义状态仍是模型判断而非证明。fast原问关联[1]，增强保留子问与程序绑定/去重的question_ids。空结果保留preset/questions，不输出supports、内部selected_ids、missing、分数或答案。
- fast：原query向量Top5，先核固定来源、严格score>可信fast_min_score（未设置时MCP默认0.60），有界补齐后直接返回0～5段，不补足、不调用生成LLM。enhanced保持一次规划≤3子问及双语、每问BM25 L20＋合并向量V20、2:3/k10 RRF20、重排5、最多3路语义筛选；内部partial等状态保留，最终题号关联/去重最多15段。不缺证补搜。
- 性能执行：授权向量留PG临时快照，不整库JSON往返；模型前提交，finally清理并归还连接。fast不准备词法；enhanced完成许可检查后，网络worker合批编码≤6文本，主线程同时逐问BM25，向量返回后主线程查V20/RRF，再按既有最多3路重排并行并按子问序归位。不做候选就绪即送重排，未知并发安全的注入transport串行；失败停止后等待worker结束，再释放scope。顶层仅计retrieval_seconds墙钟时间，细项work及embedding_lexical_wall_seconds留detail，不重复相加。冻结回放检查证据不变，真实调用另记性能与模型波动。
- 运行资源：FileService.start仅以公开短句预热本地jieba和reference counter，记录warmup_timing，不扫OWNER语料、不发云保温。保留BM25单槽缓存和请求私有词频拷贝，不增加LRU/query cache。四provider复用lazy HTTPX池，标准planner借TranslationClient池；stop只释放可重启DB guard，close终态回收全部provider（含注入planning_client）。API及拥有云provider的评测入口用close。
- 原文补齐在同一固定修订/视图内：Markdown同标题区间的命中结构段，PDF同物理页的命中解析块；单命中扩展1800参考token，不再设固定全局6000裁剪；每次实际消息加输出预留在发送前检查配置预算，超限报错而非缺证。原始独立命中优先。过长结构单元有界处理，不宣称完整章节。
- MCP 请求入口一次冻结获授权 chunk、修订、视图及路径；各检索与内部读取复用该快照。撤权与资料更新从新请求生效，已开始请求沿初始范围完成。不得用 OWNER 全库检索后过滤。既有 HTTP live 检查语义不变，后台写入仍在提交前检查当前权限与版本。
- 产品仅fast/enhanced、默认fast；fast需查询Embedding许可及配置，不依赖allow_evidence_cloud或回答模型。enhanced需可信profile的allow_evidence_cloud=true及全局生成许可，未配置客户端该许可仍为false；规划、重排、查询向量各自授权。拒绝local_bm25旧profile，人工迁移不代授云权限；不输出retrieved。
- 切片模板保持 v2、云许可关闭；BM25保留在增强内部和旧HTTP诊断/评测模式，不形成第三产品档位。禁止云失败自动降级到词法或未重排池。提供方临时网络、超时、限流及502/503/504最多重试一次，原timeout预算限制第二次发送启动且过期结果不交付；HTTPX阶段超时不保证硬墙钟中断或固定总等待。每次发送重验外发许可与预算；重试后成功整次usage记unknown，首次未知费用不记0。鉴权、参数及坏响应不重试，错误按阶段、安全原因和次数报告，仅明确计费码或402提示计费阻断。MCP fast按用户选择采用严格余弦阈值0.60初值，enhanced阈值仍off；兼容HTTP的>=与空阈值语义不变。该门槛仅有旧v4/1024语料的权衡证据，不宣称通用最佳或可靠无答案识别。
- 用户已授权已配服务及选定资料的必要真实验证，并取消后续实验预算硬限；费用账本不清零，未知用量不记0。只在明确欠费/余额不足时提醒，网络或限流错误单列。新题由本 Agent 根据真实来源构建，标 AI 参考事实，不要求用户人工金标，也不声称人审。
- 质量验收分开记录固定命中补齐、固定上下文语义筛选、冻结筛选后原始query对照规划；离线机制通过不等于真实语义质量通过。新query或新候选不得套用旧向量/重排分数，只有完整输入指纹相同才复用。
- 源笔记跟随原文权限；普通授权新建/规则内不覆盖整理自动执行，改人工笔记或扩大共享等待确认。MVP不做跨源归并、三元组抽取、GraphRAG或缺证后自主追加阅读。

实际实现、测试数量与未完成的真实验收以 README、evals/README.md 和本地报告为准；不复写历史成绩为本轮成绩。

后续方案定型、替换或经对照决定保留时，将支撑最终选择的测试与适用边界更新到 [技术选型与验证记录](docs/TECHNICAL-SELECTION.md)。仅整理已有证据；私人材料、逐题轨迹和未定案实验继续留本地。
