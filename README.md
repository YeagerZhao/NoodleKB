# NoodleKB

本地文件夹驱动的个人知识管理 Agent，面向资料整理、阅读笔记、引用问答和多个桌面 Agent 共用知识库。

**项目正在开发，尚未发布完整 MVP。** 当前已交付资料接入、历史回读、授权、检索证据后端和来源笔记保存；Web、内置 LangGraph Agent、笔记生成及知识图谱仍在后续路线中。

## 当前能力与边界

| 能力 | 状态与限制 |
| --- | --- |
| Markdown/PDF 接入 | 保存文件身份、不可变修订与解析视图；PDF经授权用MinerU解析，按页回读，图片按需保存 |
| 手动目录同步 | 发现/更新资料、识别明确移动与撤回，区分读取失败和确实缺失 |
| 固定版本回读 | 内部及受限HTTP可读指定修订和解析视图；MCP不提供通用读文件工具 |
| 两档检索 | fast原query向量Top5；enhanced双语BM25与向量，经2:3 RRF k10前20后重排 |
| MCP证据服务 | 单工具NoodleKB_Search工具，组织原文并判断支持关系，返回选中证据、相对路径与固定引用；本轮真实质量结果见评测说明 |
| 兼容HTTP问答 | 既有ask_knowledge的HTTP/SSE/内部评测保留，不注册MCP |
| 来源笔记保存 | 一原文多篇Markdown笔记、编辑与历史读取、幂等及中断恢复；当前编辑限Windows后端，尚不进入检索 |
| Web、笔记生成与导航图 | 尚未实现，见[MVP蓝图](docs/blueprint/README.md) |

当前只支持Markdown和PDF。先显式同步/解析，再显式建索引；搜索不会自动解析或重建向量。切片模板采用v2；MCP产品默认fast，但云许可默认关闭，须先完成服务配置和授权。900/135结构化切片与text-embedding-v4/1024是已选、可配置的方案，需自行准备参考tokenizer；不是模板开箱必须下载的资产。

## MCP怎样使用

外部只提供 `NoodleKB_Search(query, prefix?, preset?)`。query是问题，prefix可限定资料根下的目录及其子目录，或单个文件，preset仅可选fast或enhanced；省略时采用可信客户端配置的默认档位，未配置客户端默认fast。

- **快速档**：原问题向量Top5 → 严格保留余弦分数大于阈值的命中（默认0.60，可不足5条）→ 有界原文补齐与重叠合并 → 直接返回；不调用生成式LLM，仍需Embedding API。
- **增强档**：复用一次规划和逐问双语检索、RRF及重排；有界补齐原文后，按各子问自己的命中分配片段，最多三路并行筛选。模型只选证据编号，代码绑定问题编号并合并相同原文；最终最多15段，不额外生成答案。

结果示意：

~~~json
{"preset":"enhanced","status":"matched","questions":["第一个子问","第二个子问"],"results":[{"text":"实际原文片段","question_ids":[1,2],"source_path":"sources/example.pdf","source_ref":"固定修订、解析视图及页码引用"}]}
~~~

两档统一返回preset、status、questions和results；fast的questions只有原问题，question_ids由代码填[1]；enhanced保留规划子问，按从1开始的题号标明结果关联。Q1、Q2各自命中并选中同一原文时，代码去重合并为question_ids:[1,2]，不把仅由Q1命中的片段自动交给Q2。最终不返回supports或内部selected_ids。

已取消固定全局6,000参考token裁剪，保留单命中1,800参考token的补齐边界。发送前按每次实际消息（含提示、问题和正文）加输出预留检查配置预算，超限明确报错，不截掉其他子问的证据或返回无匹配。计数是参考值，不是提供方精确计费。

没有结果时仍保留preset和questions，status为no_results、results为空；尚未规划时questions只有原问题。fast仅matched/no_results，matched表示分数粗筛有结果。enhanced保留matched/partial/no_results：分别表示模型判断全部所问事项有支持、仅部分支持、没有选中片段。统一JSON字段不要求两档使用相同状态集合；模型判断不是正确性证明，空结果不证明全库无答案。

授权向量在PostgreSQL内保留本请求临时快照，排名只发送查询向量；请求结束清理临时表和连接，网络等待期间没有活动数据库事务。快速档跳过不用的词法语料准备。

启动只用公开短句预热本地分词和参考token计数，不扫描私人语料或调用云服务保温。提供方按需创建并复用HTTP连接池，服务最终关闭时统一回收；启动、停止与最终关闭的区别及并行计时见[后端说明](backend/README.md#检索计时与执行方式)。

入口冻结本次获授权资料和版本，后续召回与回读都使用这份范围；撤权及更新对新请求生效。既有HTTP读取/问答仍保留实时复查，不改变后台写入的权限、版本和发布保护。source_path供宿主用自己的根目录映射打开当前文件，source_ref保留历史身份；读当前文件不等于读历史快照。

fast只需要查询Embedding许可及可用向量索引，不需要正文判断许可或回答模型。enhanced仍需可信客户端allow_evidence_cloud=true、全局生成许可、规划和重排各自配置及许可；未配置客户端的正文许可仍为false，不自动开启云。旧local_bm25配置须人工迁移，HTTP词法仅保留为底层诊断与评测；云失败仍明确报错。

## 实测状态

G3-A已通过Windows文件操作27项测试，38项相关接口、隔离PG及旧功能用例最终取得通过记录（首跑37项通过；修正CRLF断言后定向1项通过）。一份公开测试原文保存两篇笔记、编辑及重启恢复演示成功。新增0007笔记三表，开发库升级前完成备份还原核对，原有记录与两份Markdown快照保持不变；未调用生成模型，未重测RAG质量，常驻服务加载状态需另行确认。详见[笔记接口](backend/README.md#来源笔记保存g3-a)和[选型记录](docs/TECHNICAL-SELECTION.md#g3-a来源笔记保存已实施)。

G1和G2既有知识服务工程已通过分阶段验收，历史两工具、Codex固定回读及缓存实验保留当时结果；不能当成本轮单工具和语义筛选的成绩。单分数阈值此前未满足无损门槛而关闭；当前fast按用户取舍采用严格>0.60保守初值，增强档分数阈值仍关闭。本轮分别验证原文补齐、语义筛选及Query规划，真实对照和已知限制见[评测说明](evals/README.md)，不把离线机制通过写成语义准确率达标。

单工具交付轮已通过90项相关离线、40项隔离PostgreSQL回归及真实Codex双档调用。固定上下文24次真实筛选保留已标事实、清空6个来源不足任务；8道组合新题的最终事实覆盖67.78%→76.67%，但仍有支持范围过度声称、主题片段误收和完整题误判partial。属于工程可用、语义质量仍需谨慎的候选能力，详见[实测与限制](evals/README.md)。

此前性能对照已用同8题两档做完整MCP真实前后对照：成功请求中位fast6.28→2.63秒、enhanced20.12→12.10秒，事实覆盖不变；16组固定模型回放从候选到JSON完全一致。3组真实请求变慢、另3次超时尝试单列，不能承诺每次请求都更快。52项相关纯逻辑、43项隔离PG回归及独立审查通过，详见[分阶段耗时与证据对照](evals/README.md)。本次新增预热、连接复用及Embedding/BM25并行的实测另列，不沿用这组历史成绩。

私人课程、笔记、面试资料及逐题轨迹只保存在本地；公开仅合成夹具、可复现机制与匿名结果。参考事实由Agent依据真实原文构建，未经过用户人工金标审核，不伪称人审或独立盲测。

## 开始使用与开发

运行方法见[后端开发说明](backend/README.md)：Python3.12+、uv、PostgreSQL16及按需配置的解析、向量、重排和LLM服务。从[.env.example](.env.example)开始，真实凭证只放本地。

文档检查：

~~~shell
python scripts/check_docs.py
~~~

GitHub Actions当前只运行文档检查，后端测试尚未接入远端CI；文档检查不代表产品验收。

## 产品路线与文档

整理和索引独立，Inbox可选。一份原文可形成多篇章节Markdown笔记，原子单元保存在内部。G3先完成笔记保存与生成工作流，再做Web阅读、搜索和编辑工作台，随后接入LangGraph个人Agent与自主整理；G4补来源/主题/双链导航图、跨宿主复用和发布。图谱不做GraphRAG，问答不做缺证后的自主追加检索。

- [MVP需求、架构、路线与决策](docs/blueprint/README.md)
- [技术选型与验证记录](docs/TECHNICAL-SELECTION.md)（G0–G3-A 的对照数据、最终选择与后续更新）
- [后端配置、接口与MCP](backend/README.md)、[评测结果与限制](evals/README.md)
- [贡献指南](CONTRIBUTING.md)、[开源与发布方案](docs/OPEN_SOURCE_AND_RELEASE.md)
- [变更记录](CHANGELOG.md)、[安全说明](SECURITY.md)、[第三方来源](THIRD_PARTY_NOTICES.md)
- [旧工程来源记录](docs/LEGACY_REFERENCES.md)

PLAN、Review、实施复盘、求职稿和私人运行输出仅本地维护，不作为公开使用的前置条件。沿用[AGPL-3.0许可证](LICENSE)，第三方代码、资源、模型和服务条件分别记录。
