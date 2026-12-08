# NoodleKB Web Workbench (G3-C / C0)

Local development only. Start the NoodleKB backend bound to loopback, then
run `npm ci` and `npm run dev` in this directory. Open
`http://127.0.0.1:5173/` and sign in using the local backend's existing
owner or read-client credential. To use a second local backend, set
`NOODLE_WEB_API_TARGET` to its HTTP loopback origin before starting Vite.
The proxy forwards the browser request and never injects an Owner token.

C0 implements same-origin browser sessions and authorized directory browsing.
Files are projected from the loaded pages of the existing list API. The
next slice adds fixed-revision PDF bytes, saved-note figures and ref jumps.
There are no simulated generate or chat routes.

The server session expires after eight hours or on process restart. Browser
credentials are not persisted by the frontend. Only explicitly listed
routes accept the session cookie. Existing Bearer and MCP routes retain
their rules. This slice assumes a single local backend process; do not expose
the dev proxy or treat it as a hosted multi-user deployment.
