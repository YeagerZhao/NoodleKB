"""Opt-in loopback test with a disposable Codex home. Never starts a model turn."""
import json
import os
import shutil
import subprocess
import threading
import time

import pytest
import uvicorn

from test_notes import note_request
from test_read_access import app_for

pytestmark = pytest.mark.skipif(os.getenv("NOODLE_TEST_CODEX_HOST") != "1",
                                reason="Opt in with NOODLE_TEST_CODEX_HOST=1 and an installed Codex CLI.")


def _search_with_host(port, home, token, fixed, saved, authorize):
    (home / "config.toml").write_text(
        f'[mcp_servers.noodlekb]\nurl="http://127.0.0.1:{port}/mcp/"\n'
        'bearer_token_env_var="G4_MCP_CLIENT"\n', encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "SYSTEMROOT", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "PATHEXT", "HOME", "WINDIR",
    }}
    env.update(CODEX_HOME=str(home), G4_MCP_CLIENT=token, NO_PROXY="127.0.0.1,localhost")
    binary = shutil.which("codex.exe") or shutil.which("codex")
    assert binary, "Install Codex CLI before enabling this test."
    with subprocess.Popen([binary, "app-server"], cwd=home, env=env, text=True, encoding="utf8",
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as host:
        timer = threading.Timer(50, host.kill)
        timer.start()

        def send(message):
            host.stdin.write(json.dumps(message) + "\n")
            host.stdin.flush()

        def call(seq, method, params):
            send({"id": seq, "method": method, "params": params})
            for line in host.stdout:
                message = json.loads(line)
                if message.get("id") == seq:
                    if "error" in message:
                        raise RuntimeError(f"Codex host failed at {method}")
                    return message["result"]
            raise RuntimeError(f"Stopped or timed out at {method}")

        try:
            call(1, "initialize", {"clientInfo": {"name": "g4_test", "title": "G4 test", "version": "1"},
                                   "capabilities": {"experimentalApi": True}})
            send({"method": "initialized", "params": {}})
            thread = call(2, "thread/start", {"cwd": str(home), "ephemeral": True,
                                               "approvalPolicy": "never", "sandbox": "read-only"})

            def search(seq):
                reply = call(seq, "mcpServer/tool/call", {
                    "threadId": thread["thread"]["id"], "server": "noodlekb", "tool": "NoodleKB_Search",
                    "arguments": {"target": "notes", "query": "文件身份"},
                })
                assert not reply.get("isError")
                return (reply.get("structuredContent") or json.loads(reply["content"][0]["text"]))["results"]

            assert not search(3)
            authorize(True)
            [hit] = search(4)
            assert hit["note_id"] == saved["note_id"] and hit["note_revision_id"] == saved["revision_id"]
            assert all(hit["source"][key] == value for key, value in fixed.items())
            authorize(False)
            assert not search(5)
        finally:
            host.stdin.close()
            try:
                host.wait(timeout=4)
            except subprocess.TimeoutExpired:
                host.kill()
            timer.cancel()


def test_installed_codex_reads_only_authorized_published_version(database, roots, tmp_path):
    app = app_for(database, roots)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", access_log=False))
    worker = threading.Thread(target=server.run, daemon=True)
    worker.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(.05)
        assert server.started
        port = server.servers[0].sockets[0].getsockname()[1]
        home = tmp_path / "isolated-host"
        home.mkdir()
        (roots[0] / "guide.md").write_text("# 文件身份\n改名保留身份。\n副本另有身份。\n", encoding="utf8")
        doc = app.state.service.sync_markdown("guide.md")
        fixed = {key: doc[key] for key in ("file_id", "revision_id", "view_id")}
        saved = app.state.notes.create_note(**note_request(doc, title="文件身份", markdown="# 文件身份\n改名保留身份。\n"))
        app.state.notes.save_standalone(title="独立笔记", markdown="# 文件身份\n私人记录。\n",
                                        idempotency_key="personal", relative_path="notes/records/private.md")
        access = app.state.access
        principal = "codex-demo"
        token = access.create_client(principal, issue_mcp=True, allow_mcp_notes=True)["mcp_token"]
        try:
            _search_with_host(port, home, token, fixed, saved,
                              lambda allowed: access.set_grant(principal, **fixed, allowed=allowed))
        finally:
            access.set_enabled(principal, False)
    finally:
        server.should_exit = True
        worker.join(8)
        assert not worker.is_alive()
