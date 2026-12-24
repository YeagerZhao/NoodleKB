# 在 Windows 试用 NoodleKB

第一次只做一件事。把仓库自带的 [guide.md](../evals/fixtures/g0/source/guide.md) 放进独立的演示库，在工作台搜 **指纹**，再打开命中的原文。这个过程不需要模型密钥、向量服务或 PDF 解析服务。

[只跑离线用例](#只跑离线用例) · [从工作台开始](#从工作台开始) · [排查启动问题](#排查启动问题) · [返回项目首页](../README.md)

## 获取代码

下面使用 PowerShell。请准备 Git、Python 3.12 和 uv。运行工作台还需要 Docker Desktop（Linux 容器，支持 `docker compose`）与 Node.js 24、npm。首次下载源码、依赖和容器镜像需要联网。

```powershell
git clone https://github.com/YeagerZhao/NoodleKB.git
Set-Location NoodleKB
python scripts/check_g0_samples.py
```

出现 `PASS: 7 public sample fingerprints` 说明样例文件字节符合清单。下面两条路线可以任选，都从仓库根目录开始。

## 只跑离线用例

安装 Python 依赖后运行三条独立测试。不启动 Web、Docker 或云模型。

```powershell
Set-Location backend
uv sync --locked --group dev --python 3.12
uv run --no-sync python -m pytest -q tests/test_hybrid.py::test_rrf_matches_hand_calculation_and_preserves_metadata_and_ranks
uv run --no-sync python -m pytest -q tests/test_part_retrieval.py::test_duplicate_pdf_text_is_removed_before_rerank_within_each_route_only
uv run --no-sync python -m pytest -q tests/test_workbench_chat_evidence.py::test_model_free_search_and_same_page_citations
Set-Location ..
```

每条预期显示 `1 passed`。这些用例验证排序、去重和引用绑定，使用构造数据，不测真实模型效果。

| 打开测试 | 观察什么 |
| --- | --- |
| [排名融合](../backend/tests/test_hybrid.py) | 候选 b 同时出现在两路排名中，合并后排第一。该用例用函数默认参数，[Enhanced 调用处](../backend/src/noodlekb/part_retrieval.py)另传权重 2、3 和 k=10 |
| [同页去重](../backend/tests/test_part_retrieval.py) | a 与 b 位于同版 PDF 的同一页且文本相同，重排前留下 a。另一页的 c 也保留 |
| [同页双引用](../backend/tests/test_workbench_chat_evidence.py) | 表格和正文同页但数值不同。页面仅读一次，保留 E1 和 E2 两个独立出处 |

## 从工作台开始

**只在全新检出里初始化。** 如果这台电脑已有工作台在运行，请勿覆盖原配置或占用原服务端口。先用离线用例，或换到独立环境。已有用户请按[后端说明](../backend/README.md)核对目标库和文件夹，升级前备份。

### 1　准备演示库

启动 Docker Desktop。第一个 PowerShell 窗口从仓库根目录运行。若已按项目首页执行过初始化并看到成功提示，直接从下面的 `docker compose` 命令继续。

```powershell
python scripts/init_demo.py
```

看到 `Created .env and knowledge/guide.md` 才继续。若命令提示已有配置或目录，请停下核对，保留原数据。

[初始化脚本](../scripts/init_demo.py)只使用 Python 标准库。它根据[模板](../.env.example)生成随机数据库密码、本人密钥和独立的 Compose 项目名，复制一份自编样例。真实配置和样例副本都被 Git 忽略。后端从 `backend` 目录启动，资料根为仓库下的 `knowledge`，内部快照放在 `.local/app-data`。请保留生成的 `.env`，重启需要同一项目名和密码。

```powershell
docker compose -f compose.g1.yml up -d --wait db
docker compose -f compose.g1.yml ps
```

检查数据库为 `healthy`。Compose 只启动 PostgreSQL 和 pgvector，默认绑定本机 15432 端口。

### 2　启动 API

在第一个窗口继续运行。迁移命令负责在新库里建立数据表，`current` 可核对迁移位置。

```powershell
Set-Location backend
uv sync --locked --group dev --python 3.12
uv run --no-sync --env-file ../.env alembic upgrade head
uv run --no-sync --env-file ../.env alembic current
uv run --no-sync --env-file ../.env uvicorn noodlekb.api:create_app --factory --host 127.0.0.1 --port 8000
```

当前迁移应显示 `0021_agent_checkpoints (head)`。保持 API 窗口运行。打开 [API 健康检查](http://127.0.0.1:8000/health) 可以确认进程存活。已有库先查看[升级与恢复边界](WORKFLOWS.md#备份与升级)。

### 3　启动 Web 并登录

第二个 PowerShell 窗口从同一仓库根目录运行。

```powershell
Set-Location web
npm.cmd ci
npm.cmd run dev
```

保持第二个窗口运行。从资源管理器打开仓库根目录，双击 [Open-NoodleKB.cmd](../Open-NoodleKB.cmd)。它需要已运行的 API 和 Web，通过一次性链接在默认浏览器登录。不要分享登录链接或密钥。选择 **仅本地阅读与查找**。同一会话可直接回到 [工作台](http://127.0.0.1:5173/)。退出、会话到期或 API 重启后再用启动器登录。

### 4　跟完一次搜索

1. 从对话首页左侧进入 **资料库**。窄屏可先点「展开项目栏」。本例使用根目录的 `guide.md`，无需创建项目。
2. 选 **同步目录 → 开始同步**。看到 `guide.md` 后关闭同步结果。同步扫描整个资料根，明确缺失的资料可能被撤回。「打开本地 Markdown」只做浏览器预览。
3. 在文件行末打开 **更多操作 → 资料准备与索引 → 建立本地索引**。等待关键词索引出现片段。搜索不会自动建索引。
4. 点 **搜索资料** 或按 `Ctrl+K`，选择原文、全库、本地关键词，输入 **指纹**，点 **搜索**。
5. 点开结果，检查第一章包含“内容指纹用来判断内容有没有改变，不能单独决定文件身份。” 再搜 `zzkb987xyz`，应无结果。

**想知道程序做了什么？** 在浏览器开发者工具的网络面板找 `POST /v1/workbench/search`。检查 `results[0].locator`，然后点开结果，比较 `GET /v1/files/{file_id}/read` 中的修订、视图和行范围。代码从 [React 搜索框](../web/src/Discovery.tsx) 到 [FastAPI 搜索接口](../backend/src/noodlekb/workbench_discovery.py) 和 [固定版本回读](../backend/src/noodlekb/service.py)。请勿公开 Cookie 或完整网络日志。

> **历史参考**　2026-12-16 的 Windows 隔离 HTTP 验证中，这份样例产生 3 个关键词片段、0 个向量。「指纹」命中第 5–10 行，目标句在第 9 行。切片配置变化可能影响命中范围。

### 5　停止与再次打开

在两个服务窗口分别按 `Ctrl+C`。在仓库根目录停止演示数据库并保留数据卷。

```powershell
docker compose -f compose.g1.yml stop db
```

下次保留原配置，重新运行第 1 步的 Compose 启动命令、第 2 步的 uvicorn 命令和第 3 步的 Web 启动命令，再双击登录入口。同一版本无需重新初始化、安装依赖或重复建索引。

## 排查启动问题

| 现象 | 先查这里 |
| --- | --- |
| 初始化发现已有配置 | 检查是否在已有库的仓库里。不要删除已有文件来绕过保护 |
| 数据库端口已占用 | 首次启动新库前同时修改 `.env` 中的 `NOODLE_DB_PORT` 和 `NOODLE_DATABASE_URL` 端口。保留原项目名和数据卷 |
| 登录提示无法连接 | 用 `127.0.0.1:5173`，核对 API 端口与 [Vite 代理](../web/vite.config.mjs)。自定义 API 端口时，在启动 Web 的窗口提前设置 `NOODLE_WEB_API_TARGET` |
| 看到文件却搜不到 | 核对同步结果、当前修订的关键词索引和搜索范围。笔记与原文分开查 |
| Fast 或 Enhanced 不可用 | 本练习没有配置查询向量和云许可。两档需要可用的向量索引，增强档还需要规划、重排和选证配置。见[右栏授权与取证](../backend/README.md#工作台右栏取证) |

## 接下来可以做什么

在资料库点「对话首页」，按[项目示例](WORKFLOWS.md#从一个项目开始)建一个独立目录，或按[工作台说明](../web/README.md)尝试阅读。要试 PDF、问答、生成与自主整理，请先核对[外部服务配置](../backend/README.md#5-云服务pdf-解析与开发检查)。准备 PDF 会发送原件，生成向量会发送切片。授权后对话默认自动选档，Enhanced 还可能发送候选正文。外部服务可能收费。不要把资料目录、环境文件和运行日志提交到 Git。
