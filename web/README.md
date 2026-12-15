# NoodleKB Web Workbench

Local development only. Start the NoodleKB backend bound to loopback, then
run `npm ci` and `npm run dev` in this directory. The default API port is
8000. For the backend example on port 8765, set
`$env:NOODLE_WEB_API_TARGET='http://127.0.0.1:8765'` in PowerShell before starting Vite.
The proxy forwards the browser request and never injects an Owner token.

On Windows, double-click [Open-NoodleKB.cmd](../Open-NoodleKB.cmd) with
the backend virtual environment and root configuration in place. It opens
the default browser using a one-time proof valid for 60 seconds. Do not
share the link. Choose cloud access or local-only access once per owner
session. To change that choice, sign out and sign in again. Revisit
`http://127.0.0.1:5173/` to reuse the session or use the separate reader login.

## Prepare and find sources

As the owner, choose **同步目录** to scan the entire configured library.
Missing files may be withdrawn. Use **准备** on a new PDF to start MinerU
parsing or check the original job. On a readable file, open **••• → 资料准备与索引**
to check the revision, keyword index, vector coverage and model settings.
Build the keyword index locally, then send the title and text chunks for
embedding if needed. Local-only sessions can sync and build the keyword
index. See the [API contract](../backend/README.md#工作台资料准备).

The folder tree and filename filter cover the loaded pages. Use **加载更多**
to include more files. On the home page, press `Ctrl+P` to filter by name
or path. Press Enter to open a single readable match. Click a folder row
to enter it, a file row to read it, or **笔记** to choose a saved note.
**打开本地 Markdown** previews a file in the browser without importing it.

Press `Ctrl+K` to search original text or saved notes. The default is local
keyword search. Cloud access adds Fast and Enhanced for original text.
Use ↑ and ↓ to select a hit, Enter to open it, and the reader's back button
to return to the results. Press Esc to close search. After a note is saved,
the workbench keeps the query and clears outdated note hits. Press Enter
to search again. Refresh before checking changes made in another session.

## Read and edit

Switch between **笔记**, **PDF** or **原文**, and **对照**. The outline follows
the active heading. Use **查找正文** for Markdown or enter a PDF page number.
In comparison mode, sync uses unambiguous source links or page mappings.
Use **更多 → 绑定当前小节** to bind a heading to the current source position
for this reading session. Reading positions stay in memory until reload.

On a Windows backend, the owner can edit the latest note with **更多 → 编辑 Markdown**.
Press `Ctrl+S` to save a new version. Use **更多 → 历史版本** to inspect a prior
revision and **回到最新版** to return.

PDF.js renders the fixed revision to canvas using same-origin bytes with
a dedicated MIME type and no attachment header. Byte-range requests check
the fixed ETag. A first range yielding 204 may trigger a full fetch.

## Use the assistant

Toggle **资料助手** with `Ctrl+Shift+L`. By default, **跟随阅读** uses the
source revision and parse view verified by the reader. Choose **固定** to
keep it when switching documents, or **改为跟随阅读** to follow again.
You can select up to 20 files. Folder and library requests freeze up to
200 indexed, readable source revisions per turn. Select a smaller folder
if the scope exceeds that cap. Local lookup and opening an explicit PDF
page do not require an answer model.

Cloud answering requires an owner session with cloud access and configured
providers. Fast uses vector retrieval by default. Enhanced adds planning,
hybrid retrieval, reranking and evidence selection. Preview a citation or
click it to open its fixed source. **最近对话** tracks up to eight conversation
IDs in this tab. Signing out clears that list. Reloading can recover the same
turn without resending the question. Check the scope before asking again.

With one current parsed PDF in scope, send **生成笔记**. Confirm the
preview, choose an unused Markdown path under the allowed notes directory,
and submit in the generation bar. Session consent covers text and any
required page images. Already accepted jobs continue after sign-out.
Open **查看生成任务** in the conversation or **任务记录 → 查看任务详情** on the
home page to check stage times, total time and any available draft. Reloading
only checks progress. A readable draft can still be unsaved. Wait for **笔记已保存**
before continuing. To make another note, send **再生成一份笔记** and choose a new path.

After a note is saved, try **第二节改短** in the same conversation. The
assistant counts level-two content headings, skipping 快速导航 and 原文处理说明.
Review the evidence and proposed change, then confirm or reject. **继续精简这一节**
refers to the last confirmed section. Expand **本轮执行记录** to see which
steps the program selected and which the model chose. If the target is
ambiguous, open the note and select **更多 → 让资料助手提议修改**.

## Organize originals

After syncing, choose “授权并进入工作台” and type “按主题整理收件箱”. The assistant can compare titles, short excerpts and the current folder layout, create a category under `sources`, and move supported items without a second prompt. Ambiguous items stay put. For a preview, use “智能分类收件箱”, then “执行刚才可直接归位的”. A manual correction has its own confirmation and a link back to the batch. For a local-only preview, click “预览整理” on a folder row. “按规则整理收件箱” explicitly uses local filename rules.

The tab remembers the plan ID. Reloading queries receipts without submitting another move. A partially completed batch displays each outcome. Review pending operations before starting a new plan. Use “其他预览选项” to preview a named client's access to a particular source revision and its linked note versions. A separate action confirms the grant. Rejecting the remaining proposal leaves completed items intact. See the [backend contract](../backend/README.md#原件整理).

## Session boundaries

The server session expires after eight hours or on process restart. Browser
credentials are not persisted by the frontend. Only explicitly listed
routes accept the session cookie. Existing Bearer and MCP routes retain
their rules. The workbench uses a single local backend process. Keep the
development proxy on loopback.
