# NoodleKB 协作与仓库约定

本仓库是独立重构工程。旧工程保留作只读参考，不在其中重置、提交本轮文件或迁移私人知识数据。

- 先读 README.md 和 docs/blueprint/README.md，公开路线与验收在 docs/blueprint/03-refactor-keep-drop-and-roadmap.md。维护者本地若有 docs/blueprint/execution/ 当前 PLAN，沿用已确定进展；公开检出无需此目录，只细化当前任务。
- 每轮解释目标、选型、一个简单备选、架构位置、执行路径、关键代码、问题处理和必要验证，留下易读报告。临时计划、Review、学习复盘和求职材料只在已忽略的本地目录保存；公共契约与选定验收结果提炼到公开文档。
- 面向用户和维护者学习的说明先写具体场景、要解决的问题、做法和预期结果，适合初学者阅读；必要术语首次出现用通俗语言解释，再对应技术名词、实际文件或函数。
- 区分使用说明与实现参考：字段、接口和技术细节保留准确名称，但不堆叠术语代替解释；一次围绕一个问题逐层展开，不默认用户已懂相关概念。
- 每轮交付后先共同复盘，真实问题与解答补进报告；用户表示结束或明确继续后再规划下一步。不代填已掌握，不机械考试。
- 只实现当前需求，按影响面验证；文档只跑文档检查，不能升级为全量模型、压力或灾备测试。
- 按用户已确认的方式在本地 main 小步提交。提交前核对仓库根、暂存清单和已有未提交文件，按任务实际需要决定是否隔离工作，不修改全局 Git 配置。
- 每个改变同时维护 README 状态/命令/限制、相关公开文档与适用的 CHANGELOG；本地报告不作为公开链接目标。没有实际交付不写已支持，未知用量不记为0。
- G1 资料底座、G2 前三轮检索及第四轮共享问答代码和候选验收已交付；第五轮正式 BM25 与 fast/enhanced 通过工程验收，冻结输入回放、3对真实查询和 Codex 两档固定回读保留为历史结果。G2 知识服务工程结题，不以 Web 或新增答案生成为门槛。
- 本轮按先 MCP、后缓存离线筛选推进。阶段一通过30项契约、56项相关 PostgreSQL 测试；Codex app-server 0.173.0-alpha.4.1 恰好发现 search/read_source，3次搜索/固定回读/拒权调用，模型对话和云调用均0。阶段二33项离线测试与2项新增 PostgreSQL 测试通过，缓存实验已完成；本轮候选均未满足零新增事实损失门槛，两档默认保持 off。
- MCP 仅注册 search(query,prefix?,preset?) 和 read_source(source_ref,location?)；证据只含 text/source_name/source_ref，warnings 仅非空时出现。list_files 留 HTTP/Web，retrieve_context 合入 MCP search；ask 不注册 MCP，HTTP/SSE/内部评测保留，后续复用其核心建设共享有据合成；旧入口仅在新服务/调用方迁移验收后适配或清理，不删除可复用的生成能力。当前注册不变，目标外部仅search，read_source待后续取消MCP注册，内部精准读取保留；见蓝图02。
- 检索路线以蓝图01/02/05及 evals 为准：fast 原 query 纯向量；enhanced 双语 BM25 与双语合并向量，经2:3 RRF k10前20后重排。HTTP search/context/ask 预设 top_k 为1～5、不可与 mode 同传；MCP 固定原 Top5、expansion none，模型不传 kind/mode/expansion/top_k/allow_*。必经失败报错，下游零生成；旧 HTTP 无 preset 降级保留，索引覆盖另报。
- 模板保持 v2/本地 BM25、云默认关闭。可信 NOODLE_MCP_CLIENT_PROFILES 按 client_id 配置，本人用 $owner，未配默认 local_bm25；profile、全局政策与精确资料授权共同满足才外发，显式未获准 fast/enhanced 报错不降级。解析、翻译、向量、重排、回答生成分别核验许可；翻译只送 query，不借生成许可。
- 阶段二已完成 Top5 后的 fast 余弦/enhanced 重排分数缓存实验，未找到满足门槛的候选，两档默认保持 off，不加早过滤，本轮零真实问答生成。旧题已曝光、候选未人审、7道历史翻译 fallback 继续单列；复用历史译文/重排不算新增强全链路成功。新翻译提示全题验证和人工语义仍待完成，质量与采纳以 evals 公开报告为准，不能写成完全达标。
- 后续严格A→B→C：先固定证据验证逐事项结构化合成，再冻结A验证Query拆分改写，按结果接内部Agent；外部单工具收敛C1独立排期；A离线机制不代替真实语义通过，B不自动开工。当前仅文档授权，禁止任何真实模型/Embedding/重排调用；原许可不自动恢复。外部首版只提供检索证据，目标text/source_path/source_ref三字段，内部合成需独立可信许可，外部answer扩展另定；缺证不循环补搜。
- 私有执行细节留本地 PLAN，公开状态以 README/evals 为准。Web/G3、LangGraph、笔记与图谱尚未实施；G3 从 Web 工作台开始，G4 补图谱及发布体验。先复盘，获用户继续指令再推进，完整 MVP 发布以实际验收为准。
- 用户资料、密钥、数据库、解析缓存和私密报告不入仓。公开样例放专门 fixture 目录并记录使用权；.gitignore 不能替代暂存审阅。
- 远端已为 YeagerZhao/NoodleKB，用户已授权后续 Git 维护。日常改动按本轮范围审阅、检查、提交和普通 push，不强推；版本标签及 GitHub Release 另按明确发布指令和 docs/OPEN_SOURCE_AND_RELEASE.md 的条件执行。
