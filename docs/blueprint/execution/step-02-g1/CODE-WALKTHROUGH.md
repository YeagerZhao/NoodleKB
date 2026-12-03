# G1 代码走读：数据怎样保存，以及需要掌握什么

日期：2026-12-03。本指南从初版业务提交3ff3ee1起逐轮维护，当前版本与视图选择以本轮修补为准；初版证据见 [REPORT](./REPORT.md)，最新修改与16项测试见 [修补报告](./REPORT-02.md)。学习状态：复盘中，尚无用户确认已理解。

## 1. 当前实现可以怎样定位

已经完成的是“资料接入与历史回读”的第一个可运行增量：指定一份 Markdown，登记身份、保留内容版本和位置，再通过本人认证读取。完整 G1 还包括 PDF、目录同步及持久后台任务等内容，尚未完成；RAG 和 Agent 是其后的阶段。

资料登记信息放 PostgreSQL，旧正文放本地快照，接口和业务规则用 Python 实现。系统不会改写原始 Markdown，也没有为它生成学习笔记。

## 2. 先看存储位置

~~~text
配置的资料目录/
  svm.md                       用户原件，接入时只读

配置的内部保存目录/
  snapshots/
    <内容指纹H1>.md            第一版完整字节
    <内容指纹H2>.md            修改后的完整字节

PostgreSQL（Docker 独立数据卷）
  files                        资料登记
  file_revisions               版本登记，指向磁盘快照
  parsed_views                 按规则解析出的结构
  evidence_anchors             结构中的位置记录
~~~

上面是示意目录，真实位置由 NOODLE_KNOWLEDGE_ROOT 和 NOODLE_DATA_DIR 决定。PostgreSQL 自己管理表的磁盘存储，程序通过连接访问它，不手工维护所谓“每张表一个 JSON 文件”。Docker 数据卷保存数据库数据；停止容器不等于删除数据卷，也不等于已经做好备份。


Docker 是运行环境，PostgreSQL 是其中运行的数据库软件。当前 Python 后端运行在 Windows，通过本机端口15432连接容器内5432端口的 PostgreSQL。原件及快照仍由 Python 在本机读写，不放进数据库容器。

~~~text
请求 → api.py → service.py
                 ├─ 读取本地原件 / 保存本地快照
                 └─ SQLAlchemy + psycopg → PostgreSQL（Docker 中）
~~~

SQL 是操作数据库的语言。SQLAlchemy 帮 Python 构造和执行数据库操作；psycopg 是实际与 PostgreSQL 通信的驱动；Alembic 记录并执行建表及后续表结构变化。这些工具分工不同，不是装了 Docker 就会自动登记资料。

### Docker 和 PostgreSQL 怎样使用

常规 Docker Desktop 可用时，在仓库根目录执行以下命令。它们分别启动数据库、查看状态和停止数据库；本轮只读查看状态，没有重新执行启动或停止。

~~~powershell
docker compose -f compose.g1.yml up -d db
docker compose -f compose.g1.yml ps
docker compose -f compose.g1.yml stop db
~~~

compose.g1.yml 是启动说明：image 指软件镜像；db 是服务名；127.0.0.1:15432:5432 表示将本机端口映射到容器数据库端口；volumes 将数据库内容保存到独立数据卷。停止容器保留数据，数据卷也不等于备份。[Docker 启动说明](https://docs.docker.com/reference/cli/docker/compose/up/)、[停止说明](https://docs.docker.com/reference/cli/docker/compose/stop/)。

本机工具执行因已有客户端配置访问受限，使用单独的空客户端配置并指定 Linux 引擎，具体情形已记在 REPORT；上面仍是普通 Docker 环境的标准命令。

数据库启动后，按 backend/README 执行 alembic upgrade head，才会创建业务表。需要手工查看数据时，可进入数据库的命令行工具 psql：

~~~powershell
docker compose -f compose.g1.yml exec db psql -U noodlekb -d noodlekb_dev
~~~

这里 exec 是在已运行容器内执行命令；-U 指定数据库用户，-d 指定数据库名。psql 是客户端，PostgreSQL 是响应查询的数据库服务。[Docker exec 说明](https://docs.docker.com/reference/cli/docker/compose/exec/)。

进入后可输入：

~~~sql
SELECT file_id, relative_path, observed_revision_id FROM files;
SELECT revision_id, file_id, snapshot_ref FROM file_revisions;
~~~

SELECT 是读取记录；FROM 指从哪张表读取。应用接入时还会执行 INSERT 新增记录和 UPDATE 修改当前指针，这些由业务代码通过 SQLAlchemy 发出，不需要用户每接入一份资料就手写 SQL。[SQLAlchemy 官方入门](https://docs.sqlalchemy.org/en/20/orm/quickstart.html)。

实际代码的 session.scalar(select(SourceFile).where(SourceFile.path_key == path_key)) 表示“在 files 中按规范化路径找一条资料”。session.add 后由 flush 发送新增；给 file.observed_revision_id 赋值后，由后续 flush/提交发送更新。create_engine 创建连接管理对象，实际用连接时才与数据库通信。

数据库里还会看到 alembic_version，它是迁移工具记录建表进度的小表；它与四张业务表不是同一用途。Python 服务关闭再打开，不会因此删除这些记录。

## 3. 四张表的实际字段怎样理解

数据结构定义在 [models.py](../../../../backend/src/noodlekb/models.py)。SQLAlchemy 把 Python 类对应到数据库表：一个 SourceFile 对象对应 files 表的一行。

| 表 | 需要先看懂的字段 | 解决什么问题 |
| --- | --- | --- |
| files | file_id、relative_path、path_key、observed_revision_id、visibility、status、last_sync_at | file_id 表示资料身份；path_key 是便于比较的规范化路径，Windows 下也处理大小写；observed_revision_id 指向最新已接入版本 |
| file_revisions | revision_id、file_id、content_sha256、snapshot_ref、byte_size、created_at | 保存版本属于谁、内容指纹、相对快照位置和大小；没有把旧正文塞进这张表 |
| parsed_views | view_id、revision_id、parse_profile_hash、title、headings、status | 保存某版本按某套规则提取出的标题和章节结构 |
| evidence_anchors | anchor_id、view_id、revision_id、locator | 保存指定解析结果和版本中的位置，例如第3～4行及所属章节 |

file_id、revision_id 等实际由 uuid4 生成，当前以 String(36) 保存；内容 SHA256 是64个十六进制字符。编号用于身份，哈希用于比较内容，不互相替代。headings 和 locator 使用 PostgreSQL JSONB，可在表的一列里保存结构化列表或对象。

前面用 JSON 演示 files 和 file_revisions 的两行记录，容易让人误以为系统创建了两个 JSON 文件。实际没有创建这两个文件。这里改用表格呈现数据库记录；F1、R1 等仍是教学简称。

files 中的一行：

| file_id | relative_path | observed_revision_id | visibility |
| --- | --- | --- | --- |
| F1 | svm.md | R1 | PRIVATE |

file_revisions 中的一行：

| revision_id | file_id | content_sha256 | snapshot_ref |
| --- | --- | --- | --- |
| R1 | F1 | H1 | snapshots/H1.md |

headings 是英文 heading 的复数，在这里表示“从 Markdown 提取出的标题结构列表”，由 parse_markdown 生成，供读取章节及位置使用，不是 AI 总结。比如原文第3行是 ## 间隔，第4行是正文，其中一个元素可写成：

~~~json
{"level": 2, "title": "间隔", "line_start": 3, "line_end": 4, "section_path": ["SVM学习", "间隔"]}
~~~

level=2 对应两个 #，title 是标题文字，line_start/line_end 是从1开始的行范围，section_path 是它所属的标题层级。这个 JSON 示例表示数据库一列里的结构，仍不是独立文件。API 请求和响应也使用 JSON，这是数据传输格式，不能与磁盘文件或数据库整张表混为一谈。

上述展示资料、版本和一个小节，其他标题及书签同样有各自记录。原文修改并重新接入后，files 的当前指针变为 R2；R1、V1、A1 仍保留，快照 H1 不被新版覆盖。

数据库的主键是每行的唯一编号；外键要求它指向的记录存在。当前 path_key 唯一，避免同一路径重复登记；revision_id 与 parse_profile_hash 的组合唯一，避免同一版本、同一规则重复存解析结果。外键还不足以说明全部业务含义，读取代码仍须检查 R1 是否属于 F1。

## 4. 保存流程：先定位真实代码，再理解每个判断

sync_markdown 是本项目自己写的 Python 方法，名字可理解为‘接入或更新一份 Markdown’；不是 Python、Docker 或 PostgreSQL 自带命令。service.sync_markdown("svm.md") 的参数是相对路径，处理后返回文件和版本等信息。当前是单向接入，不自动生成笔记、向量或同步外部编辑。

入口是 [api.py](../../../../backend/src/noodlekb/api.py) 的 POST /v1/sync-markdown，接收 relative_path。require_owner 检查本人凭证，然后调用 [service.py](../../../../backend/src/noodlekb/service.py) 的 sync_markdown。

核心顺序是：

1. _source 检查相对路径和实际指向的位置，排除目录外、内部目录及非 Markdown 文件。
2. 读取一次字节，限制大小为10 MiB；用 hashlib.sha256(data).hexdigest() 计算内容指纹。原始换行等字节变化也会影响指纹，未做语义相同判定。
3. 进入数据库事务，按 path_key 查询身份；首次创建 F1。session.add 让 SQLAlchemy 管理这条待写记录，session.flush 把 SQL 发给当前事务。
4. 对比最近接入版本的内容指纹；没变就复用该版本并检查现有快照。变化则检查 UTF-8 编码，先保存快照，再登记新版本。
5. 按“版本＋解析规则”查询 parsed_views；没有才运行 parse_markdown。解析器逐行识别 # 标题，使用一个列表作为栈维护当前父级标题，关闭结束的小节并记录行范围；忽略围栏代码里的 #。
6. 保存解析结果及书签，更新 files 的当前版本和接入时间。事务正常退出时提交，之后才真正向调用者返回成功。

flush 不等于 commit：flush 把 SQL 送进仍可撤回的事务，commit 才确认整组数据库修改。这里 UUID 已由 Python 生成，不要把 flush 解释成“为了取得数据库生成的 ID”。首次 files 暂时允许当前版本为空，创建版本后再补指针，解决文件与当前版本相互引用的建立顺序。

_save_snapshot 将字节写进同目录临时文件，执行 flush 和 os.fsync 后关闭，再用 os.replace 放到正式位置。这里文件流的 flush 是将 Python 缓冲送给系统，与 session.flush 是两件事。此写法减少半文件被当成成品的风险，不等于完整掉电恢复保证。

数据库事务不包含磁盘操作。如果快照保存后数据库提交失败，可能留下没有记录引用的文件；本轮没有自动回收。所谓修订不可变，目前由服务只新增版本、不覆盖旧快照的写法维持，不是数据库触发器或操作系统禁止所有外部修改。

## 5. 三种变化应当得到什么结果

| 操作 | 文件编号 | 版本编号 | 快照 |
| --- | --- | --- | --- |
| 原文没变，再次接入 | 仍是 F1 | 仍是 R1 | 复用并校验 H1 |
| 修改原文，再次接入 | 仍是 F1 | 新建 R2 | 新内容 H2 |
| 原样复制成另一个路径并接入 | 新建 F2 | 为 F2 新建版本 | 相同内容可复用 H1 |

若 F1 从旧内容改成新内容、之后恢复旧内容并再次接入，会新建一次内容版本，但快照可复用 H1，因为比较的是当前版本，而非禁止历史中出现相同内容。当前无法自动跟踪改名或移动，不能据此宣称路径改变后仍可保持 F1。

## 6. 指定版本怎样准确回读

read_revision 先查文件，再确定所选视图及版本。只传 view_id 时固定其所属修订；两者都不传时使用最新已接入版。空串参数拒绝，不当作省略。随后校验文件、修订和视图归属，由 _snapshot_bytes 读取快照、核对大小及 SHA256，按可选行范围截取并返回所选解析结构。

当前实现先读取并校验完整快照，再截取行，不能说仅指定几行就只产生那几行的磁盘读取。损坏或缺失时报告错误，不把原件最新版冒充旧版。接入时间表示系统已知状态，不代表实时发现所有外部修改。

evidence_anchors 已保存，但尚无按 anchor_id 回读接口。本轮已支持 view_id；不指定时优先该修订的当前解析规则，没有当前规则且只有一份旧结果时兼容读取。多个未知旧结果无明确选择时返回409。解析规则升至v2，重新同步可新增视图但不覆盖v1；历史引用要固定并传入 view_id，revision_id 只固定原文字节。

## 7. 这些文件分别为什么存在，按什么顺序读

先读当前 [PLAN](./PLAN.md) 和 REPORT，知道范围；然后按下面顺序，只追一个正常请求。第一次遇到辅助函数可以先记下作用，之后再看失败分支。

| 顺序 | 文件 | 这次阅读要回答的问题 |
| --- | --- | --- |
| 1 | backend/README.md | 怎样运行，支持什么，当前有什么限制 |
| 2 | models.py | 数据是什么，表如何关联，哪些字段必须唯一 |
| 3 | service.py 的 sync_markdown/read_revision | 请求怎样变成记录和快照，又怎样读回来 |
| 4 | service.py 的路径、快照、标题解析和锁函数 | 内容不变、文件损坏、越界或第二实例时如何处理 |
| 5 | api.py | 参数怎样检查，怎样认证，怎样调用业务和返回错误 |
| 6 | settings.py、errors.py | 配置来自哪里，业务错误如何表达 |
| 7 | alembic/versions/0001_markdown_core.py | 怎样真正创建四张表、约束和索引 |
| 8 | tests/test_markdown_service.py、tests/test_api.py、tests/conftest.py | 哪些行为已被验证，测试为何不会混进应用表 |
| 9 | pyproject.toml、uv.lock、compose.g1.yml | 依赖范围与具体版本如何记录，数据库怎样单独运行 |

models.py 描述当前表结构，Alembic 迁移执行有历史记录的结构变化；以后改表时不能只改模型。alembic/env.py 是迁移工具连接数据库并加载模型的入口；alembic.ini 是工具配置；script.py.mako 是以后新迁移的模板，不是业务逻辑。__init__.py 让目录成为 Python 包，本轮没有业务逻辑。

settings.py 从进程环境读取配置，.env 由启动命令加载，不由它自行打开；凭证不写入源码。pyproject.toml 声明依赖范围和测试设置，uv.lock 记录具体解析结果；不用逐条阅读锁文件。compose.g1.yml 只运行开发数据库，不包含完整产品部署。

项目根 README 是当前状态导航；docs/blueprint 的01～05分别是需求、架构与参考、路线与验收、简历面试目标、选型理由；它们含未实现内容。execution 的 PLAN/REPORT 描述本轮范围和实际证据，不能把目标蓝图当成当前代码。

## 8. 面试要掌握到什么程度

最低目标是可以脱离讲稿画出数据关系、按一次请求追到关键函数，并解释实际失败边界。进阶目标是能独立修改一小处行为并运行相关现有测试；这只是建议学习练习，本轮未替用户完成或判定掌握。

| 可能追问 | 应能说明的关键点 |
| --- | --- |
| 为什么不直接读原件 | 原件可变，历史引用要固定当次内容；默认最新也是已接入版 |
| 为什么不拿哈希当 file_id | 哈希表示内容，相同内容可属于不同文件；修改内容不能让资料身份消失 |
| 为什么还有解析规则编号 | 同一字节在不同规则下结构可能不同，缓存和位置要绑定规则 |
| flush 和 commit 有何不同 | 前者写入当前事务，后者确认；提交失败不能返回接入成功 |
| 文件保存成功、数据库失败怎么办 | 可能留下未引用快照；当前会报错，完整清理恢复尚未实现 |
| 两个请求或两个服务同时写怎么办 | 线程锁串行化本进程写入；PG 会话锁拒绝同库同根的第二实例；写入用持锁连接，断开后停止，不冒充多 Worker 系统 |
| 唯一约束、外键和代码校验各做什么 | 数据库保证部分记录规则，代码检查版本归属、路径及权限等业务含义 |
| 你怎么证明它能工作 | 本轮16项后端测试含真实 PG 与接口，首步另有实际 HTTP 演示；不拿这些证明 PDF 或 RAG 效果 |

应能读懂 SQLAlchemy 的类映射、select 查询、Session 与上下文管理器，能说明 pathlib 的路径解析、uuid4、hashlib、临时文件和异常传播的用途。PostgreSQL 内核、复杂分布式调度不属于本轮实现，不作为已经使用的能力介绍。

面试表达示例：“我为 NoodleKB 实现了本地资料的版本化接入层。FastAPI 接收请求，独立服务负责路径校验和版本规则；PostgreSQL 保存身份、修订和解析位置，本地按内容指纹保存完整快照。重复接入复用当前版本，修改则新增版本；回读指定修订时核验快照，不会改读原件新内容。数据库更新放在事务内，但文件操作不受回滚控制，这部分当前还没有完整恢复机制。”

当前可使用的项目条目：资料接入与版本溯源：基于 FastAPI、SQLAlchemy 与 PostgreSQL 实现 Markdown 身份登记、内容修订和快照回读，通过内容指纹避免未变化内容重复建版，并校验历史快照完整性及资料路径范围。

## 9. G1 还差什么

| G1 项目 | 现状 | 剩余内容 |
| --- | --- | --- |
| 数据库和最小服务 | 首步已验证 | 结合后续功能扩展迁移，不预先建全部目标表 |
| Markdown 接入 | 单文件已验证 | 显式目录扫描、扫描时链接边界及不支持格式处理 |
| PDF 接入 | 未完成 | 真实 PDF、解析产物保存、章节/页码定位、少量人工质量核对 |
| 资料身份与生命周期 | 同路径修改已验证 | 无歧义移动识别、缺失/撤回与状态管理，不能靠哈希猜同一文件 |
| 持久任务与维护 | 未完成 | 数据库任务状态、单消费者、中断后重放、状态/必要重试入口 |
| 异步解析发布与外发 | 未接入 | 固定版本快照作为输入、发布前复核输入；首次云调用时验证拒绝授权零请求 |

下一轮建议先细化一份 SVM 课件 PDF 的接入和定位，并为慢解析建立最小持久任务链路；再根据结果补目录同步及其他 G1 验收项。现在只说明方向，不自动开始编码。切片、Embedding、混合检索、RAG、Web 阅读和只读 MCP 联通属于 G2；主动整理、笔记生成和写回恢复属于 G3，不混入 G1 的完成判定。

## 10. 字段有无冗余：本次审查的实际结论

这些是设计审查结论与建议，不表示本轮已修改模型或执行数据库迁移。三张主要业务表各有职责，但不能据此断言现有每个字段和第四张表都必需。

| 字段或结构 | 当前是否重复 | 为什么有它，怎样看待 |
| --- | --- | --- |
| relative_path / path_key | path_key 可以从路径计算 | 前者保存展示路径，后者用于 Windows 规范化查找和唯一约束，当前保留合理；需由同一入口产生 |
| file_id / revision_id / content_sha256 | 含义不同 | 分别表示资料、一次内容修订、内容指纹；不应合并 |
| files.status / parsed_views.status | 当前确实重复 | file.status 直接复制 view.status，列表读取方便；没有证据证明必须保存副本，可以改为读取当前视图的状态；若保留需明确是摘要并同事务更新 |
| headings 的位置 / evidence_anchors.locator | 当前确实重复 | 同一组行范围和章节路径保存两遍，而当前还没有按书签读取的消费者；应在实际引用接入时确定位置的唯一保存处，可让目录引用书签，或在需要独立书签前只保留 headings |
| evidence_anchors.revision_id | 可经 view_id 查询得到 | 当前可以精简；若保留，两份关系必须一致，不能仅以查询方便为由重复保存 |
| content_sha256 / snapshot_ref | 当前路径含哈希，但含义不同 | 指纹说明预期内容，引用说明存储位置；建议保留，不通过拆路径来获取校验值 |

一个具体约束缺口：现有两个独立外键只保证 view_id 指向的解析结果存在、revision_id 指向的版本存在，不保证二者相配。假如 V1 属于 R1，数据库仍可能接受书签写 V1 和 R2，只要各自记录都存在。现有 sync_markdown 用同一个版本变量保持一致，尚无证据表明实际出现错误；当前回读也没有消费该书签。

我倾向于删除书签中可推导的版本列，通过 view_id 查所属版本；只有真实需求证明需要重复列时，才进一步设计组合约束。状态副本和双份位置也要随实际消费者收敛，不能为了现有代码已写就宣称完全必要。本轮只提出建议，不趁复盘顺带变更数据库。

## 11. 用本轮实际查询理解“数据怎样存在”

2026-12-03，只读查询自建 guide.md 的记录，编号缩为前8位：

| 相对路径 | 文件编号 | 版本编号 | 内容指纹 | 字节数 | 是否当前版本 |
| --- | --- | --- | --- | --- | --- |
| guide.md | 04b3ccbc | 74256286 | 5b2fd726 | 630 | 否 |
| guide.md | 04b3ccbc | e735d76e | 55051d13 | 687 | 是 |

同一个文件有两条版本记录，数据库保留它们之间的关系；不同快照保存相应字节。表格来自两张表的关联查询，不是又生成了一份 JSON 数据文件。容器在查询时处于健康运行状态；本轮没有启动后端、重新摄入或修改资料。

本次用户继续追问设计目的、冗余、Docker/PostgreSQL 用法、JSON、headings、文件职责及 sync_markdown。正文已补上述基础说明；下一步仍先复盘，尚无用户确认已理解。


## 12. api.py 接收什么请求，又返回给谁

用户追问：“api.py：接收请求，是干什么用的，接什么返回什么？”

api.py 是其他程序调用后端的入口。请求是发给正在运行后端的一条 HTTP 消息，里面包括要做的动作、对象或参数，以及需要的凭证。当前可由脚本或 HTTP 工具调用；未来 Web 按钮或其他接入程序也可以发出请求。网页目前尚未实现。

以接入 guide.md 为例，请求示意如下，凭证是占位符，编号也用简称；本轮未真实发送这些请求：

~~~http
POST http://127.0.0.1:8765/v1/sync-markdown
Authorization: Bearer <本人凭证>
Content-Type: application/json

{"relative_path": "guide.md"}
~~~

它告诉后端“请接入资料目录里已有的 guide.md”。传入的是相对路径，不是把文件正文上传过来。FastAPI 读取并校验 JSON；require_owner 检查凭证，随后执行实际代码：

~~~python
@private.post("/sync-markdown")
def sync_markdown(body: SyncMarkdownRequest):
    return app.state.service.sync_markdown(body.relative_path)
~~~

装饰器表示哪个 URL 和动作由这个函数处理；private 路由已有 /v1 前缀。body.relative_path 取得请求中的路径；app.state.service 是启动时创建的资料服务对象；它执行读取、登记、快照和版本等规则。返回的 Python 字典由 FastAPI 转换为 JSON，通过 HTTP 回给最初发请求的程序。

成功时 HTTP 状态码为200，返回内容节选可写为：

~~~json
{"file_id": "F1", "revision_id": "R1", "relative_path": "guide.md", "changed": true, "status": "PARSED"}
~~~

含义是“文件和版本编号是多少、这次是否新增内容版本、解析状态如何”。实际还返回 view_id、内容指纹和标题等字段。它是响应数据，不是自动保存成一个 JSON 文件。当前没有配置凭证或凭证不对时，返回401及 AUTH_REQUIRED；参数格式不对返回422及 INVALID_REQUEST，不会把它当成功结果。

| 入口 | 接收什么 | 返回什么 |
| --- | --- | --- |
| POST /v1/sync-markdown | 本人凭证、JSON 中的 relative_path | 文件/版本编号、是否变化和解析状态等 |
| GET /v1/files | 本人凭证，无需请求正文 | 已登记文件的列表，包括路径、当前版本和状态等 |
| GET /v1/files/{file_id}/read | 本人凭证、URL 中的文件编号，可选版本、视图及行范围 | 对应正文 text、版本/解析编号、标题结构等 |
| GET /health | 无需凭证 | status=alive，仅表示服务存活 |

接收窗口和业务流程分开，是为了让 HTTP 认证、参数和返回格式集中在 api.py，而资料保存规则集中在 service.py。以后新增接入方式可以复用资料服务；当前不声称 MCP 或前端已经完成。api.py 还负责创建应用、启动及关闭资料服务，本次先围绕一个请求理解。
