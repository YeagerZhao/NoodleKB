# NoodleKB

本地文件夹驱动的个人知识管理 Agent，面向资料整理、阅读笔记、引用问答和多个桌面 Agent 共用知识库。

**项目正在开发，尚未发布完整 MVP。** 当前重点是资料接入、历史回读、授权和检索证据后端；Web、内置 LangGraph Agent、笔记生成及知识图谱仍在后续路线中。

## 当前能力与边界

| 能力 | 状态与限制 |
| --- | --- |
| Markdown/PDF 接入 | 保存文件身份、不可变修订与解析视图；PDF经授权用MinerU解析，按页回读，图片按需保存 |
| 手动目录同步 | 发现/更新资料、识别明确移动与撤回，区分读取失败和确实缺失 |
| 固定版本回读 | 内部及受限HTTP可读指定修订和解析视图；MCP不提供通用读文件工具 |
| 两档检索 | fast原query向量Top5；enhanced双语BM25与向量，经2:3 RRF k10前20后重排 |
| MCP证据服务 | 单search工具，组织原文并判断支持关系，返回选中证据、相对路径与固定引用；本轮真实质量结果见评测说明 |
| 兼容HTTP问答 | 既有ask_knowledge的HTTP/SSE/内部评测保留，不注册MCP |
| Web、笔记与导航图 | 尚未实现，见[MVP蓝图](docs/blueprint/README.md) |

当前只支持Markdown和PDF。先显式同步/解析，再显式建索引；搜索不会自动解析或重建向量。模板采用v2、本地BM25且云默认关闭。900/135结构化切片与text-embedding-v4/1024是已选、可配置的方案，需自行准备参考tokenizer；不是模板开箱必须下载的资产。

## MCP怎样使用

外部只提供 `search(query, prefix?, preset?)`。query是问题，prefix可缩小到某个资料目录，preset可选fast或enhanced；省略时采用可信客户端配置的默认档位。

- **快速档**：原问题向量Top5 → 有界原文补齐与重叠合并 → 一次模型判断证据支持什么。
- **增强档**：一次模型规划最多3个子问及中英表达 → 每子问BM25 L20与双语合并向量V20 → 2:3 RRF k10取20 → 重排取5 → 轮转汇合去重最多15 → 原文组织 → 一次证据判断，最终返回0～5段。
- **零云本地入口**：未配置客户端默认local_bm25，不调用模型；有结果返回retrieved，supports为空，不冒称已判断能否回答。

结果示意：

~~~json
{"status":"partial","results":[{"text":"实际原文片段","supports":["问题中已获支持的事项"],"source_path":"sources/example.pdf","source_ref":"固定修订、解析视图及页码引用"}]}
~~~

没有支持时是 `{"status":"no_match","results":[]}`，不追加missing、coverage、候选分数或一份内层答案。matched表示模型判断所问事项已覆盖，partial表示部分支持；它们不是程序证明。外部Agent根据证据组织最终回答，不重复生成一份服务端答案。没有匹配不能证明整个知识库绝对无答案。

入口冻结本次获授权资料和版本，后续召回与回读都使用这份范围；撤权及更新对新请求生效。既有HTTP读取/问答仍保留实时复查，不改变后台写入的权限、版本和发布保护。source_path供宿主用自己的根目录映射打开当前文件，source_ref保留历史身份；读当前文件不等于读历史快照。

云两档还会发送正文给证据判断模型，需可信客户端 `allow_evidence_cloud=true` 及全局生成许可；增强规划复用查询翻译配置。完整配置和错误行为见[后端说明](backend/README.md#7-只读客户端和-mcp)。未授权不静默换档，也不发请求。

## 实测状态

G1和G2既有知识服务工程已通过分阶段验收，历史两工具、Codex固定回读及缓存实验保留当时结果；不能当成本轮单工具和语义筛选的成绩。单分数阈值此前未满足事实保留门槛，默认关闭。本轮分别验证原文补齐、语义筛选及Query规划，真实对照和已知限制见[评测说明](evals/README.md)，不把离线机制通过写成语义准确率达标。

本轮单工具已通过90项相关离线、40项隔离PostgreSQL回归及真实Codex双档调用。固定上下文24次真实筛选保留已标事实、清空6个来源不足任务；8道组合新题的最终事实覆盖67.78%→76.67%，但仍有支持范围过度声称、主题片段误收和完整题误判partial。属于工程可用、语义质量仍需谨慎的候选能力，详见[实测与限制](evals/README.md)。

私人课程、笔记、面试资料及逐题轨迹只保存在本地；公开仅合成夹具、可复现机制与匿名结果。参考事实由Agent依据真实原文构建，未经过用户人工金标审核，不伪称人审或独立盲测。

## 开始使用与开发

运行方法见[后端开发说明](backend/README.md)：Python3.12+、uv、PostgreSQL16及按需配置的解析、向量、重排和LLM服务。从[.env.example](.env.example)开始，真实凭证只放本地。

文档检查：

~~~shell
python scripts/check_docs.py
~~~

GitHub Actions当前只运行文档检查，后端测试尚未接入远端CI；文档检查不代表产品验收。

## 产品路线与文档

整理和索引独立，Inbox可选。一份原文可形成多篇章节Markdown笔记，原子单元保存在内部。G3先做统一Web的阅读、搜索、引用，再接入LangGraph、笔记与整理；G4补来源/主题/双链导航图、跨宿主复用和发布。图谱不做GraphRAG，问答不做缺证后的自主追加检索。

- [MVP需求、架构、路线与决策](docs/blueprint/README.md)
- [后端配置、接口与MCP](backend/README.md)、[评测结果与限制](evals/README.md)
- [贡献指南](CONTRIBUTING.md)、[开源与发布方案](docs/OPEN_SOURCE_AND_RELEASE.md)
- [变更记录](CHANGELOG.md)、[安全说明](SECURITY.md)、[第三方来源](THIRD_PARTY_NOTICES.md)
- [旧工程来源记录](docs/LEGACY_REFERENCES.md)

PLAN、Review、实施复盘、求职稿和私人运行输出仅本地维护，不作为公开使用的前置条件。沿用[AGPL-3.0许可证](LICENSE)，第三方代码、资源、模型和服务条件分别记录。
