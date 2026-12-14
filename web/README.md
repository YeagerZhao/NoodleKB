# NoodleKB Web Workbench (G3-C / C0)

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

Use **同步目录** to scan the configured library as the owner. This can
withdraw missing files. Open **准备** on a row to check the current
revision, parse status, keyword index, vector coverage and model settings.
New PDFs wait for an explicit MinerU submission. Build the local index
first, then send title and text chunks for embedding if needed. Reopening
the panel checks the original parse job. Local-only sessions can sync and
build the keyword index. See the [API contract](../backend/README.md#工作台资料准备).

C0 implements local sessions and authorized directory browsing; folders are
projected from the loaded pages. C1 adds safe Markdown reading, local
file-only preview and a fixed-revision PDF/notes reader. Open a source
from its details, then choose a saved note from the association list.
Reading never navigates to a download URL: the same-origin byte endpoint
has a dedicated MIME type, no attachment header, and PDF.js draws to
Canvas. Byte-range requests are checked against the fixed ETag; a first
range yielding 204 may use the previous workbench's full-fetch mode.
Original links with fixed page or heading-line anchors can drive sync;
you can also bind the active note heading to the current source position
for the current reading session. An ambiguous reverse mapping is skipped.
There is no generated-note submission or chat UI in C1.

The right-hand **资料助手** panel has one input for lookup, reading, and grounded
follow-up questions. Add an exact revision with **加入当前资料**, or explicitly
choose the current folder or library. Folder and library requests freeze up
to 200 currently indexed, readable source revisions per turn. Select a
smaller folder if the scope exceeds that cap. Local lookup and opening an
explicit PDF page do not require an answer model. The home search is separate.

As the owner, add one current parsed PDF and send **生成笔记**. Confirm the
preview, choose an unused Markdown path under the allowed notes directory,
and submit in the generation bar. Session consent covers text and any
required page images. Already accepted jobs continue after sign-out.
Open **查看生成任务** in the same conversation to recover an accepted job.
Reloading only checks progress. To make a second note, send **再生成一份笔记**
and choose a new path. A readable draft may still be blocked from publication.

After a note is saved, try **第二节改短** in the same conversation. The
assistant counts level-two content headings, skipping 快速导航 and 原文处理说明.
Review the evidence and proposed change, then confirm or reject. **继续精简这一节**
refers to the last confirmed section. Expand **本轮执行记录** to see which
steps the program selected and which the model chose. If the target is
ambiguous, open the note and select **更多 → 让资料助手提议修改**.

The browser can recover the same turn after reload without resending the
question. Re-select scope for questions. A follow-up edit can use a unique
saved receipt without re-selecting its source. Cloud answering requires an
owner session with cloud access and configured providers. Fast uses vector
retrieval by default. Enhanced adds planning, hybrid retrieval, reranking
and evidence selection. The home search lists ranked candidates separately.
The legacy workbench answer HTTP handler remains for compatibility; no UI
calls it.

The server session expires after eight hours or on process restart. Browser
credentials are not persisted by the frontend. Only explicitly listed
routes accept the session cookie. Existing Bearer and MCP routes retain
their rules. This slice assumes a single local backend process; do not expose
the dev proxy or treat it as a hosted multi-user deployment.
