# G1 第一小步：让一份 Markdown 能保存版本并读回来

日期：2026-12-03。起点：4088815。范围是第一条资料链路，不代表整个 G1 完成；PDF、后台解析任务及后续检索另按实际结果推进。

## 为什么先做这一步

用户以后无论问答、生成笔记还是让多个 Agent 读取，都需要知道“读的是哪个文件、哪个版本”。先用文字本来可读的 Markdown，把版本管理与 PDF 排版问题分开验证。

数据库记录文件编号、版本、位置和解析状态；原文及旧内容保存在本地。简单备选是一个 JSON 清单，但后续版本关系和任务共同更新较难维护，因此继续采用已选 PostgreSQL。FastAPI 提供最小调用入口，实际资料操作写在普通 Python 函数中。

## 本轮动作与范围

1. 核对已有 Python 和 Docker 环境，选一条数据库路径，不修改既有数据库。
2. 准备独立后端目录和依赖记录；先实现发现一份 Markdown、保存内容版本、记录标题/行位置、列表和指定版本回读。
3. 读取必须使用本人凭证，默认资料私密；路径限制在选定目录内。原件只读，快照写入独立内部目录。
4. 验证重复同步不重复建版、内容修改保留旧版、同内容副本保持不同身份、越界拒绝和快照损坏不冒充成功。
5. 真实数据库与 HTTP 演示通过后，更新 README 并留下报告，先复盘再决定下一步。

G0 建议的环境是 Windows 后端加 Docker 数据库。用户追问“为什么直接启动”后，本轮先解释角色及备选；用户已明确选择继续用 Docker 运行 PostgreSQL。只创建本项目独立数据库，端口绑定本机 15432，使用独立数据卷，不操作旧工程数据库。原候选 PostgreSQL 17 镜像下载缓慢，取消后改用已有的 PostgreSQL 16 镜像验证，本轮不声称 17 已通过。

## 开发边界

同步接口只处理显式指定的一份 .md 文件，不扫描整台电脑。原文按 UTF-8 读取，保存字节指纹和不可变快照；解析只提取标题、小节和行位置，不调用模型或生成知识点。数据表只增加 files、file_revisions、parsed_views、evidence_anchors。

FileService(engine, knowledge_root, data_root) 负责 start/stop、sync_markdown(relative_path)、list_files()、read_revision(file_id, revision_id=None, line_start=None, line_end=None)。返回普通字典；KnowledgeError 的 code/message/status 表达领域错误，不导入 FastAPI。

API 使用 create_app(settings=None)，本人凭证采用 Bearer token；/health 仅报告服务存活，不返回资料或路径。/v1/sync-markdown 接收 relative_path，/v1/files 列表，/v1/files/{file_id}/read 接收可选 revision_id、line_start、line_end。接口调用同一 FileService，不重复写版本逻辑。

正式启动前运行 Alembic 迁移，不在应用启动时偷偷建表。单个服务实例通过数据库锁拒绝同库同根目录的第二个实例；同步写入在服务内串行。技术实现和保证范围在实际报告说明，不声称跨文件与数据库具有共同事务。

## 最小验收

用 G0 自建 Markdown 实际运行：初次同步、未改重复同步、同内容副本、修改后新旧版回读、重建服务后回读；检查未认证、越界和非法格式。只跑本轮相关测试，不启动模型、PDF 服务、MCP 或全量旧系统测试。

数据库环境若受阻，区分代码完成与实际集成未验证，不用 SQLite 冒充 PostgreSQL 验收。每个关键入口写清解释和例子；本轮结束后先与用户复盘，不自动进入 PDF。
