# 开源代码库组织参照：Adaptive-rag

调研日期：2026-12-02。用途仅为最终开源仓库的组织、说明和维护，不改变 [现有 MVP 需求与架构](./blueprint/README.md)，不引入新的业务能力。

## 1. 参照依据与核验范围

参照项目为 [JEen-wang/Adaptive-rag](https://github.com/JEen-wang/Adaptive-rag)。本轮阅读当前 main 的 README、目录、部分核心源码、CI 和评测说明；未安装运行，未复现实验，也未取得固定提交 SHA。这是一次静态阅读记录，后续真正复用实现时应记录当时的具体提交与许可。

它以 FastAPI 入口、ChatService 服务编排、LangGraph 状态图、检索/工具及 Provider 分工组织代码。值得学的是入口可以沿目录追到执行和证据，不必把其电商业务、复杂路由或部署组合迁入 NoodleKB。[ChatService](https://github.com/JEen-wang/Adaptive-rag/blob/main/app/services/chat_service.py)、[Graph](https://github.com/JEen-wang/Adaptive-rag/blob/main/app/agents/graph.py)

## 2. NoodleKB 的最终仓库怎样组织

下图沿用既定架构，只补充公开工程的外围组织。它是代码出现后的职责地图，当前不创建整套空目录。

~~~text
NoodleKB/
├── README.md                     # 当前可用状态、真实运行入口、限制和导航
├── LICENSE / THIRD_PARTY_NOTICES.md
├── CONTRIBUTING.md / SECURITY.md / CHANGELOG.md
├── .env.example / .gitignore
├── .github/workflows/            # 随实际代码增加检查；当前只检查文档
├── backend/
│   ├── pyproject.toml / uv.lock  # 后端出现后选择并实际按锁安装
│   ├── app/                     # 沿用蓝图：API、领域、检索、Agent、写回等
│   ├── alembic/                 # 实际数据库迁移
│   └── tests/                   # 行为正确性与必要集成用例
├── frontend/                    # 代码、依赖锁与界面测试
├── evals/
│   ├── fixtures/                # 有权公开的语料、来源、哈希与预期
│   ├── datasets/                # 问题、原文证据和评价口径
│   └── reports/                 # 少量固定、脱敏、与发布提交绑定的报告
├── docker/                      # 可用后维护一个明确支持的部署入口
├── scripts/                     # 必要开发、检查与评测入口
└── docs/
    ├── blueprint/               # 现有五份设计和逐轮 PLAN/REPORT
    ├── OPEN_SOURCE_AND_RELEASE.md
    └── REPOSITORY_DESIGN_REFERENCE.md
~~~

后续产生真实代码时，再按需补快速开始、模块说明和接口文档；不提前编写不存在的启动命令。用户自己的知识文件夹保存在仓库之外，公开夹具与私人运行数据分开。

## 3. 可以直接学习的公开方式

| 做法 | NoodleKB 落实方式 | 何时形成 |
| --- | --- | --- |
| 按阅读目的组织文档 | README → 快速使用 → 架构/API → 评测与限制；教学和面试另有入口 | 现在建导航，随实现补使用内容 |
| 每层职责有实际入口 | 每个功能记录输入、调用链、关键函数、输出和失败分支，链接代码 | 对应模块交付时 |
| 测试与效果评测分开 | tests 检查行为正确性，evals 检查解析、检索、回答及笔记效果 | 对应阶段 |
| 限制公开可见 | README 说明主要限制，报告写环境、失败和未运行项 | 每轮及发布时 |
| 面试材料能回查证据 | 每条简历能力对应实现和当前报告；设计不写成已完成 | MVP 验收后 |

该项目按快速开始、架构、配置/API、评测及教学分层导航，适合作为阅读组织的参照；NoodleKB 不需要复制同等数量的教程。[文档索引](https://github.com/JEen-wang/Adaptive-rag/blob/main/docs/README.md)

## 4. 需要改进后采用的地方

- **让锁文件参与安装。** 参照项目 CI 先检查 uv.lock 与清单一致，随后用 pip 可编辑安装；这一流程本身没有要求 pip 从 uv.lock 安装。NoodleKB 后端出现后，应让本地和 CI 使用同一种实际锁定安装方式。当前不为文档骨架添加后端依赖。[CI](https://github.com/JEen-wang/Adaptive-rag/blob/main/.github/workflows/ci.yml)
- **公开可核对的评测证据。** 参照项目提供汇总和命令，但注明该轮原始 JSON 未随仓库分发。NoodleKB 保留少量选定的脱敏报告及逐题结果，注明提交、语料/配置哈希、实际模型、运行命令、指标定义和失败样本；日常大批输出留在仓库外。[实测说明](https://github.com/JEen-wang/Adaptive-rag/blob/main/eval/MEASURED.md)
- **简历与实现共用事实。** 参照项目 README 保留简历原文，并注明其中部分技术和指标与当前实现口径不同。NoodleKB 不保留两套互相冲突的宣传；历史方案进历史记录，当前介绍写当前已验证内容。[README](https://github.com/JEen-wang/Adaptive-rag/blob/main/README.md)
- **准确说明名字背后的保证。** 参照项目 ChatService 在图执行期间发送进度，校验最终答案后才分片发送答案；待确认动作存在进程内字典。NoodleKB 应分别说明进度 SSE、模型生成流，以及内存状态、持久任务和文件恢复的真实边界。不能只凭“流式”“审批”字样判断已经具备某种保证。[ChatService](https://github.com/JEen-wang/Adaptive-rag/blob/main/app/services/chat_service.py)

这些是文档与交付的经验，不是对参照项目生产可用性的完整审计，也不改变 NoodleKB 已定的状态、权限和恢复设计。

## 5. 当前不照搬的内容

不因参照项目而加入五路问答路由、多跳检索、自纠错、Redis/Qdrant、多实例部署或新的面试指标。固定 RAG、整理与笔记 Agent、单后端及 MCP 对外服务继续遵循原蓝图。

首个可用版维护一个明确支持的安装/部署入口和一套主要验证环境。有真实兼容需求后再扩 CI 矩阵和部署方式；不以大量模块、徽章或测试数量证明项目完成。

## 6. 对本轮的具体影响

本轮只建立独立本地仓库、可移植的设计入口、README 状态规则、提交规则、文档检查与发布方案。本文件增加外部参照的学习记录。未移植 Adaptive-rag 代码、未使用其评测成绩，也未修改 NoodleKB 的产品需求、RAG 或 Agent 架构。
