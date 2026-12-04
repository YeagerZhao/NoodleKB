# 独立蓝图的逐步实施工作区

日期：2026-12-04。G0 准备已交付。G1 的单份接入、版本回读、手动目录同步、移动识别和撤回均已验证，工程验收完成。

本目录与旧执行目录相互独立，采用 [本版五份主文档](../README.md)。

[项目规划审查](./REVIEW-2026-12-02.md) 汇总当前蓝图的优先问题、阶段依赖和验收建议。

| 步骤 | 状态与入口 |
| --- | --- |
| Step 00：独立仓库、Git 与公开维护基线 | 已交付；[PLAN](./step-00-repository-bootstrap/PLAN.md)、[REPORT](./step-00-repository-bootstrap/REPORT.md)、[命名调整](./step-00-repository-bootstrap/REPORT-02.md) |
| 设计收敛 | [PLAN](./design-refinement-2026-12-02/PLAN.md)、[REPORT](./design-refinement-2026-12-02/REPORT.md) |
| G0 前最后修复 | [修复记录](./PRE-G0-FIXES-2026-12-02.md)；交付后解释 G0 并继续复盘 |
| G0：样例与开工准备 | [PLAN](./step-01-g0/PLAN.md)、[REPORT](./step-01-g0/REPORT.md)、[旧代码走读](./step-01-g0/LEGACY-WALKTHROUGH.md)、[三个接入对象](./step-01-g0/CLIENTS-AND-ENVIRONMENT.md)；准备已交付 |
| G1 首步：Markdown 保存与回读 | [PLAN](./step-02-g1/PLAN.md)、[REPORT](./step-02-g1/REPORT.md)、[数据库选型](./step-02-g1/DATABASE-CHOICE.md)、[代码走读与面试](./step-02-g1/CODE-WALKTHROUGH.md)；本地验证通过，首次流程复盘中 |
| G1 首步修补：明确版本与解析视图 | [修补计划](./step-02-g1/FIX-PLAN.md)、[修补报告](./step-02-g1/REPORT-02.md)；16项后端测试通过，待本轮复盘 |
| G1 单份 PDF 接入 | [PLAN](./step-03-g1-pdf/PLAN.md)、[REPORT](./step-03-g1-pdf/REPORT.md)；初轮真实结果见报告 |
| G1 PDF 下载与回读改进 | [设计](./step-03-g1-pdf/MINERU-ARTIFACTS.md)、[第二轮报告](./step-03-g1-pdf/REPORT-02.md)；原 SVM 批次恢复、52 页回读、按需裁图已验证，复盘见报告 |
| G1 手动目录同步 | [实施方案](./step-04-g1-folder-sync/PLAN.md)、[实施报告](./step-04-g1-folder-sync/REPORT.md)；第一轮发现与更新已验证，复盘见报告 |
| G1 收尾 | [实施方案](./step-05-g1-file-lifecycle/PLAN.md)、[实施报告](./step-05-g1-file-lifecycle/REPORT.md)；结题验收已通过，待共同复盘 |
| G1 现状 Review | [审查报告](./G1-REVIEW-2026-12-03.md)；代码和隔离验收通过，日常开发库升级已在 G2 第一轮完成 |
| G2 阶段规划 | [五轮实施路线](./g2-retrieval-and-reading/PLAN.md)；第一、二轮及六项修补已验证；[修补报告](./g2-retrieval-and-reading/ROUND-02-REPORT-02.md)、[第三轮详细计划](./g2-retrieval-and-reading/ROUND-03-PLAN.md)、[第三轮报告](./g2-retrieval-and-reading/ROUND-03-REPORT.md)，向量与RRF已实现并完成真实课程对照 |
| G2 第一轮 | [实施报告](./g2-retrieval-and-reading/ROUND-01-REPORT.md)；受限回读与 MCP，真实 Codex 宿主通过，待共同复盘 |
| G2 第二轮 | [实施方案](./g2-retrieval-and-reading/ROUND-02-PLAN.md)、[实施报告](./g2-retrieval-and-reading/ROUND-02-REPORT.md)；切片、词法搜索及固定回读，待共同复盘 |
| 当前 / G2 第三轮 | [实施报告](./g2-retrieval-and-reading/ROUND-03-REPORT.md)；向量、RRF、真实课程对照与宿主固定回读，待共同复盘 |
| G2 检索质量优化方案 | [最终优化方案](./g2-retrieval-and-reading/QUALITY-OPTIMIZATION-PLAN.md)；四项Review已落实，第一轮先诊断、范围夹具及BM25；方案定稿，尚未实施 |
| G2 后续问答交付 | 沿用五轮安排。第四轮将单次问答包装为共享 `ask_knowledge` 并通过真实 MCP 宿主回读引用，第五轮 Web 阅读页复用；G3 验内置 Agent 的工具选择、已有结果综合及缺证后说明/澄清，不要求自主追加阅读。第四、五轮开工按 [最新蓝图验收](../03-refactor-keep-drop-and-roadmap.md) 细化 |
| 后续 | 根据真实结果制定 PLAN，不预先铺完整编码任务 |

## 1. 每轮推进方式

1. 回读主蓝图、实际代码及上一轮报告，明确本轮目标和不变量。
2. 只制定一个可验收步骤，写清选型、一个简单备选、架构位置、输入输出、涉及文件和必要验证。
3. 先通俗解释再实施。关键发现、问题和改变方案时及时说明实际执行路径。
4. 执行后生成同目录 REPORT.md，工程结果和复盘状态分开。若同一步有多轮实施，后续用 REPORT-02.md 等。
5. 交付后先与用户复盘，回答不懂之处并写回报告；用户表示复盘结束或明确继续后，再选择下一步。

G0 无业务代码，不虚构代码修改或模型评测。后续本人掌控通过实际走读、一个小修改和一个失败例验证，不机械考试或代填已理解。

## 2. 可读实施记录的结构

每轮 REPORT 保留以下适用内容，删除不适用提示：

| 部分 | 要写清什么 |
| --- | --- |
| 状态 | 日期、计划、代码/配置版本；工程已完成/未完成，复盘待讨论/讨论中/已结束 |
| 结果 | 本轮实际交付什么，如何服务一个用户场景，哪些尚未验证 |
| 选择 | 为何选此技术或机制，备选有什么代价，当前边界是什么 |
| 路径 | 从一个真实输入串起入口、关键函数、数据/文件变化和输出；关键命令保留用途与结果 |
| 代码 | 链接实际文件和函数，解释数据结构、关键判断和失败分支，按追问再深入 |
| 问题与验证 | 现象、证据、原因、最小处理及验证；区分业务、测试、环境和外部服务问题 |
| 共同复盘 | 用户真实问题、直接回答、例子/代码对应、正文修订；未确认不标掌握 |
| 下一步 | 实际阻塞与候选方向；复盘结束后再制定下一 PLAN |

详尽以能解释因果和回查证据为准，不抄全量工具日志，不制造排障故事。报告只引用必要原始数据；阶段汇总可引用逐轮记录，避免再抄一套教程。

## 3. 最小验证

文档看结构、链接和口径；代码按影响面检查；权限、写回和恢复使用可丢弃目录中的实际用例。不默认跑全量旧系统、压力、灾备或重复模型调用。

解析质量、检索效果、回答质量、图谱正确性和工程可靠性分别验收，不能用一次运行成功替代全部结论。[03](../03-refactor-keep-drop-and-roadmap.md) 给出阶段要求。

## 4. 工程推进底线

旧工程保持原位、只读参考，旧数据不迁移、不删除。未来实际选中的源码保留来源及哈希，按新契约验证后接入；不要求为新仓库启动先归档整个旧工作树，也不宣称本轮已完整备份旧源码。禁止悄悄恢复一原文唯一笔记、跨源 Concept 归并、问答工具内部的自主检索循环、独立原子文件或第四类图节点等已收敛之外的设计。

未来功能在本版之外另行评估，不为写简历先实现未证明必要的复杂度。
