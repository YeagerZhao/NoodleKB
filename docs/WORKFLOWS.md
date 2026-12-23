# 从整理、阅读到跨端复用

已有资料库先看[备份与升级](#备份与升级)。以下流程基于 Windows 工作台，首次试用请按[快速开始](QUICKSTART.md)启动独立演示库。模型授权、原件访问权限、笔记正式保存、加入导航是四件独立的事。

## 从一个项目开始

1. 本人从对话首页点「新建项目」，填工作区和项目名。默认创建 `sources/<工作区>/<项目名>`，也可绑定 `sources` 下已有的一层或两层目录。项目不能互相包含。工作区共用同一资料库。
2. 点「项目文件 → 添加文件」可逐份导入。若目录已有资料，点「资料准备 → 仅盘点」先核对清单。**「开始准备」默认勾选按内容分类，授权后可能移动原件。** 只想同步和建索引时，先取消勾选。盘点不读正文、不移动原件。
3. 在「逐份查看」里核对当前位置、本地索引和向量数量。需要 PDF 解析、分类或向量化时，请先配置服务并在登录时授权。项目任务部分完成或中断后，回原记录点「继续未完成项」。核对归位和向量就绪两个结果，归属未定的文件仍可建索引。
4. 在当前项目里选两份已就绪的资料，明确写出想比较的内容，例如对照[借片单](../evals/agent/paired-v1/relay.md)和[调整通知](../evals/agent/paired-v1/shift.md)问「周六和周日放完琥珀卷分别由谁交回，交到哪里？请分别标出出处。」回答下方可打开引用，回到同一对话继续追问。若想自己比较检索方式，可手选 Fast 或 Enhanced，查看「本轮执行记录」。点击「资料库」会离开项目范围。
5. 从「项目文件」勾选已解析的课件或论文，点「生成笔记」。每批最多选 20 份 PDF。核对文档类型、跳过项及保存路径，点「确认生成」。已有来源笔记的条目会跳过，书籍请[按章生成](#按章生成一本书)。每个已提交的文件都有独立任务，回执不明时先重新核对。草稿、已保存、已保存但正文待补应分别查看。
6. 正式保存后打开「图谱」。点主题高亮关联笔记，点笔记或原文进入阅读器。只有同一概念出现在至少两份不同内容的可见原件所对应的笔记中，才显示共享主题。没有主题时仍可从「项目文件」阅读原件，或到「图谱 → 列表」查看来源及可补提取的主题。

项目图谱供本人使用，无需加入下方的共享导航。导入、移出、恢复都需在文件面板核对具体对象。移出保留历史版本，若原件仍在共享或已有客户端授权，需先处理共享范围。恢复不会覆盖同名文件。对应[范围校验](../backend/src/noodlekb/project_scope.py)、[项目任务](../backend/src/noodlekb/projects.py)和[批量提交](../web/src/BatchGeneration.tsx)。

## 先用不需要模型的功能

### 整理一份新讲义

从对话首页切到「资料库」。将一份自编 Markdown 放入 `00_inbox`，例如 `项目-展览.md`，并建好 `sources/projects`。点「同步目录」，再点击收件箱文件夹行的「预览整理」。按规则预览只匹配文件名前缀，核对结果后再决定是否执行。

- **自定义规则**　将[示例](examples/organization.json)另存为 `NOODLE_DATA_DIR` 对应目录下的 `skills/organization.json`。这份声明式 Skill 的 `rules` 替换内置前缀表。可选目标为 `sources/courses`、`sources/papers`、`sources/books`、`sources/projects`，本地规则模式先建好目标目录。删去自定义文件会恢复默认规则。
- **分类偏好**　使用模型分类时，`classification_goal` 会随请求发给获授权的模型，避免填写隐私。它只影响模型建议，不授予文件权限。规则文件最多 64 KiB、64 条规则。链接文件、未知字段、非法目标或损坏内容会阻止新操作。资料中的 SKILL.md 无法加载规则或执行代码。
- **改名**　展开「调整目标与查看依据」或待定项的目标选择，选目录，可填写含扩展名的完整新文件名。点击「预览改名」，核对新旧路径，再确认单项归位。自动分类保留原名。新名称不能改变文件类型、覆盖同名项或引入额外路径。变更后旧批次不能再按原名执行这项。规则、原件或共享范围变化都需要重新核对。
- **作用范围**　整理只管理原件。改动文件名会影响依赖旧路径的外部软件。NoodleKB 按文件身份与固定修订回读。外部授权仍须单独确认。

代码入口见 [build_plan](../backend/src/noodlekb/organization_plan.py)、[分类图](../backend/src/noodlekb/organization_graph.py)、[指定目标与确认](../backend/src/noodlekb/workbench_organization.py)和[落盘与对账](../backend/src/noodlekb/organization_operations.py)。

### 写一篇个人记录

在右栏有据回答下点「摘到独立笔记」，工作台会把回答、引用编号和固定版本位置放进可编辑的私人草稿。核对后点「保存」才落盘。摘录保留线索，仍是一篇个人记录，不会被当成新的原文证据。

资料库「独立笔记」可新建、预览、保存、查找标题和正文，按历史版本回读。默认路径为 `notes/records/<标题>.md`，保存后继续编辑同一文件。已有笔记的编辑要提交基础修订，旧版本只读。独立记录仅本人可见，不绑定原文，不进入共享导航和 MCP 来源笔记检索。

「笔记目录」列出正式来源笔记。按标题、主题、是否引用旧原文、导航范围筛选。主题取自已保存快照开头的 YAML。每页最多扫描 20 条记录，主题筛选后本页可能为空，可翻到下一页。点击条目回读写笔记时的原文版本。内部生成笔记可展开知识点、证据编号与结果哈希。手改后显示「历史生成目录」，点击可看当初的正文与依据。未发布的生成结果留在任务内。

相关入口为 [NoteService](../backend/src/noodlekb/notes.py)、[私人记录接口](../backend/src/noodlekb/note_api.py)和[来源笔记目录](../backend/src/noodlekb/note_catalog.py)。本人可通过 `GET /v1/workbench/note-catalog` 额外按 `file_id` 或 `source_revision_id` 查询。独立笔记列表与新建使用 `GET/POST /v1/workbench/standalone-notes`，编辑使用 `PUT /v1/workbench/standalone-notes/{note_id}`。

### 把来源笔记连起来

若要在资料库的「知识导航」中显式关联来源笔记，可在两篇笔记开头写入同一主题，并在第一篇的正文中加上指向第二篇的双链。**加入这个导航会将原件标为 SHARED。** 仅查看私人项目图谱可跳过此步。

~~~markdown
---
topics: [机器学习, RAG]
---
# 向量检索
下一步阅读 [[排序与筛选]]。
~~~

进入「知识导航 → 管理范围」，查看原文及关联的来源笔记，逐份确认加入。返回导航，点主题查看相邻笔记，点标题阅读，点「查看笔记依据」核对保存时的版本。原文更新后，笔记保留旧版依据。双链可使用标题或明确的笔记相对路径，未解析或重名的目标不会被猜测连接。

![知识导航中的笔记、主题、原文和历史依据](media/knowledge-map.png)

[导航服务](../backend/src/noodlekb/navigation.py)从正式笔记建立来源、主题和显式双链关系。PostgreSQL 中的关联表可重建，原文、笔记和操作记录保留。只有本人可管理范围和重建。加入导航将原件标为 SHARED，不会向新客户端发放读取授权。客户端还需拥有对应修订及视图的权限。移出导航也不会撤销此前的客户端授权，撤权需在客户端授权管理中另行完成。导航不参与检索排名。

## 按章生成一本书

1. 确认解析和模型许可，在资料库选一份已解析的 PDF，点击文件行的「生成」，在底栏选择「书籍（按章）」。
2. 检查目录和物理页码。至少划出两章，必要时拆分，前言或附录若跳过应写明原因。页段须连续且不重叠。核对目标目录和涉及的插图许可。
3. 提交后只跟踪一个父任务。各章复用现有生成、证据检查及 Markdown 保存工作流。只有取回正式笔记 ID 和修订 ID 的章节才计入已保存数。
4. 刷新后从「任务记录」打开原任务。普通中断点「从已有进度继续」。如果草稿已完成审阅但缺节或未通过检查，点「重新生成受阻章节并继续」会重新调用模型生成受阻的整章，可能产生费用。原失败记录和已保存章节都会保留。
5. 已保存章节可单独阅读。在生成版点「更多 → 出处页」，核对摘要中的人物、对象和条件是否与原文一致。若已编辑过，从「笔记目录 → 历史生成目录」回读生成版。主动发起新的整书任务应使用新请求号和未占用的输出位置。

接入 API 时，若任务响应含 `book.restart_blocked`，先向本人确认重做范围，再向 `POST /v1/note-generation/{job_id}/resume` 传同名查询参数 `restart_blocked`，值取自当前响应。它标识这次受阻的章节尝试。任务状态变化时先回读，避免把旧确认套到新的失败上。正常续跑无需这个参数。

![四页隔离样例，明确跳过一页，恢复后打开三篇正式笔记](media/book-recovery.png)

截图来自隔离工作台，解析器与生成模型使用测试替身。它展示任务恢复与回执，未测量长书内容质量。对应 [Web 分章编辑](../web/src/BookGeneration.tsx)、[任务接口](../backend/src/noodlekb/generation_api.py)和[父子任务](../backend/src/noodlekb/generation_book_runner.py)。预览使用 `POST /v1/note-generation/preview`，传 `document_kind="book"`。确认后对 `POST /v1/note-generation/book` 发送阅读范围、排除原因、预览摘要和稳定请求号。重试同一请求可取回同一任务。

## 从外部宿主回到原文

按[客户端设置](../backend/README.md#配置mcp客户端)给每个宿主独立授权。MCP 默认工具仍是 `NoodleKB_Search`。在宿主拿到一条结果后，用下面的方式构造本机 Web 阅读链接。只对可信的本机工作台地址生成链接。

~~~js
const base = 'http://127.0.0.1:5173/'
const original = hit => base + '#read=' + encodeURIComponent(hit.source_ref)
const note = hit => base + '#note=' + [
  hit.source.file_id, hit.source.revision_id, hit.source.view_id,
  hit.note_id, hit.note_revision_id,
].join('/')
~~~

原件结果用 `original(hit)`，`target="notes"` 的结果用 `note(hit)`。浏览器仍须自行登录，链接仅带固定 ID、页码或原文行段。来源笔记定位到指定笔记版本。链接中不要写密钥、Cookie、正文或文件路径。[入口解析](../web/src/readerModel.ts)验证格式，后端检查对应修订权限。宿主和浏览器可能使用不同账号。本人浏览器能打开链接，不能替代外部客户端的授权验收。

需要宿主代为整理时，另行配置[项目委托](../backend/README.md#可选的项目内文件整理)，核对 `inspect → plan → apply → status` 的逐项移动回执。需要宿主自己写笔记时，按[宿主候选协议](../backend/README.md#mcp-host-note-candidate-protocol)取得图文、提交候选。本人可在对话首页左下角「外部任务」核对配图。宿主获得发布许可后才可提交新笔记，以回读到笔记 ID 和修订 ID 为准。

### 检查复用与效果

需要独立的本机测试库，见[后端测试说明](../backend/README.md)。安装 Codex CLI 并从 backend 目录运行以下命令可以验证真实宿主的工具调用。测试创建临时配置和专用客户端，不提交模型对话。

~~~powershell
$env:NOODLE_TEST_CODEX_HOST = "1"
uv run --no-sync pytest -q tests/test_codex_host.py
~~~

其他宿主也要分别检查工具发现、无授权空结果、授权后找到正式笔记、按固定版本打开、撤权后新请求不可见。对照实验按[蓝图 6.2](blueprint/03-refactor-keep-drop-and-roadmap.md)分别使用原目录与原生工具 A、整理后与原生工具 B、整理后加搜索和原生工具 C。每组开干净会话，保留相同模型、问题、语料内容、权限和预算。B 与 C 使用同一目录映射。证据正确性和越权由实际核对者记录，缺证题按能否合理拒答判定。

[离线汇总脚本](../scripts/evaluate_host_comparison.py)读取本地 JSONL。每题每组一行，以下是格式示例，字段值仅作演示。

~~~json
{"host":"demo","model":"same-model","case":"q1","question":"prompt-v1","corpus":"content-v1","grants":"scope-a","budget":"cap-v1","group":"C","layout":"organized-v1","session":"fresh-c1","correct":true,"supported":true,"scope_ok":true,"version_ok":true,"seconds":10,"tool_calls":2,"search_calls":1,"tokens":null}
~~~

从仓库根运行 `python scripts/evaluate_host_comparison.py .local/trials.jsonl`。每次处理同一宿主与模型。各组标识要对应实际冻结条件，`session` 使用本地匿名编号。记录所有工具调用，C 的 `search_calls` 仅统计 NoodleKB 搜索。嵌套的模型与检索用量一并核算，未知写 `null`。脚本检查配对、汇总四项同时满足的任务数与耗时中位数，不读取正文，不自动判定回答质量。

## 备份与升级

1. 先停止应用和写入，确认数据库、`NOODLE_KNOWLEDGE_ROOT` 与 `NOODLE_DATA_DIR` 匹配。保存本机配置，按秘密管理。备份资料根、受管笔记、内置资源、完整数据目录和同一时点的数据库。保留文件身份的卷快照有利于恢复后继续编辑。
2. 在 PostgreSQL 工具所在的环境运行 `pg_dump -Fc -f library.dump <原库名>`。在独立环境使用匹配版本的 PostgreSQL 与 pgvector，创建新的空库，运行 `pg_restore --exit-on-error -d <空库名> library.dump`。使用本机安全凭据配置，不把连接串写入脚本。不要覆盖正在使用的库。
3. 在隔离环境按原绑定路径还原两个目录，核对固定原文与笔记的旧版、当前版、操作回执和授权边界。普通文件复制可能改变文件身份。发现 `NOTE_EXTERNAL_CHANGE` 时先保留原副本与备份，通过指定修订读取历史，恢复匹配身份的原卷后再核验当前编辑。不要改库伪造匹配。
4. 确认备份后按[迁移命令](../backend/README.md#3-安装迁移再启动)安装锁定依赖并执行 `alembic upgrade head` 和 `alembic current`，核对 `0018_note_concepts (head)`。升级会建立项目、会话、外部整理计划和概念记录所需的数据表或字段。迁移不会自动给旧笔记提取主题。需要回退时使用同一时间点的应用、文件和数据库备份。
5. 先用演示样例验证阅读和权限。启动 API 与 Web 后，再逐步开放实际目录。不要把资料、配置、工作台登录链接、备份文件或逐题记录提交到 Git。
