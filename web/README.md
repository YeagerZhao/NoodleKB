# NoodleKB Web Workbench (G3-C / C0)

Local development only. Start the NoodleKB backend bound to loopback, then
run `npm ci` and `npm run dev` in this directory. Open
`http://127.0.0.1:5173/` and sign in using the local backend's existing
owner or read-client credential. To use a second local backend, set
`NOODLE_WEB_API_TARGET` to its HTTP loopback origin before starting Vite.
The proxy forwards the browser request and never injects an Owner token.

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
and grant text processing and saving in the generation bar. Images need
separate permission when required. Chat permissions never cover this step.
Open **查看生成任务** in the same conversation to recover an accepted job.
Reloading only checks progress. To make a second note, send **再生成一份笔记**
and choose a new path. A readable draft may still be blocked from publication.

The browser can recover the same turn after reload without resending the
question. Re-select scope before the next turn. Cloud answering requires an
owner session, backend configuration and explicit permission for that turn.
The legacy workbench answer HTTP handler remains for compatibility; no UI
calls it.

The server session expires after eight hours or on process restart. Browser
credentials are not persisted by the frontend. Only explicitly listed
routes accept the session cookie. Existing Bearer and MCP routes retain
their rules. This slice assumes a single local backend process; do not expose
the dev proxy or treat it as a hosted multi-user deployment.
