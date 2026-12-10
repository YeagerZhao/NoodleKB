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

D1c adds an opt-in **多轮问答** mode for the owner in the same side panel.
Select exact source revisions with **加入当前资料**. The browser can recover
the same turn after a reload without sending the question again. Re-select
sources for the next turn and explicitly allow sending evidence to use the
backend's configured answer provider; both server and turn must allow cloud
generation. Opening a selected PDF page can run without the model.
The existing modes remain available; this change doesn't switch the default.

The server session expires after eight hours or on process restart. Browser
credentials are not persisted by the frontend. Only explicitly listed
routes accept the session cookie. Existing Bearer and MCP routes retain
their rules. This slice assumes a single local backend process; do not expose
the dev proxy or treat it as a hosted multi-user deployment.
