"""Loopback-only browser sessions. Existing bearer and MCP auth are independent."""
from dataclasses import dataclass
from hashlib import sha256
from secrets import token_urlsafe
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .access import OWNER
from .errors import KnowledgeError

COOKIE = "noodlekb_workbench"
TTL_SECONDS = 8 * 60 * 60
MAX_SESSIONS = 128
COOKIE_ROUTES = frozenset({
    ("GET", "/v1/files"),
    ("GET", "/v1/workbench/capabilities"),
    ("POST", "/v1/workbench/search"),
    ("GET", "/v1/workbench/generation-history"),
    ("POST", "/v1/workbench/ask"),
    ("POST", "/v1/workbench/chat/turns"),
    ("POST", "/v1/workbench/chat/turns/{turn_id}/edit-decision"),
    ("GET", "/v1/workbench/chat/threads/{thread_id}"),
    ("GET", "/v1/workbench/chat/turns/{turn_id}"),
    ("GET", "/v1/workbench/chat/receipts/{client_turn_id}"),
    ("GET", "/v1/workbench/chat/turns/{turn_id}/events"),
    ("GET", "/v1/files/{file_id}/read"),
    ("GET", "/v1/notes/{note_id}"),
    ("GET", "/v1/workbench/sources/{file_id}/pdf-bytes"),
    ("GET", "/v1/workbench/sources/{file_id}/notes"),
    ("GET", "/v1/workbench/notes/{note_id}/revisions/{note_revision_id}/image"),
    ("POST", "/v1/note-generation/preview"),
    ("POST", "/v1/note-generation"),
    ("GET", "/v1/note-generation"),
    ("GET", "/v1/note-generation/{job_id}"),
    ("GET", "/v1/note-generation/{job_id}/draft"),
    ("POST", "/v1/note-generation/{job_id}/resume"),
    ("GET", "/v1/workbench/notes/{note_id}/history"),
    ("PUT", "/v1/notes/{note_id}"),
})


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    credential: SecretStr = Field(min_length=1, max_length=512)


def _origin(request: Request) -> str:
    # The dev proxy preserves Host; do not trust caller-supplied forwarded host.
    try:
        target = urlsplit(f"{request.url.scheme}://{request.headers.get('host', '')}")
        host_ok = (target.hostname in {"localhost", "127.0.0.1", "::1"}
                   and target.scheme in {"http", "https"} and target.username is None
                   and not target.path and not target.query and not target.fragment
                   and target.netloc == request.headers.get("host")
                   and (target.port is None or 1 <= target.port <= 65535))
    except ValueError:
        host_ok = False
    if not host_ok:
        raise KnowledgeError("WEB_ORIGIN_REQUIRED", "工作台只接受本机地址。", 403)
    return f"{target.scheme}://{target.netloc}"


def _require_same_origin(request: Request, origin: str) -> None:
    if request.headers.getlist("origin") != [origin]:
        raise KnowledgeError("WEB_ORIGIN_REQUIRED", "工作台写请求必须来自同一页面。", 403)


@dataclass(frozen=True)
class BrowserSession:
    origin: str
    expires: float
    client_digest: str | None


class BrowserSessions:
    def __init__(self):
        self._sessions: dict[str, BrowserSession] = {}
        self._lock = Lock()

    @staticmethod
    def _key(token):
        return sha256(token.encode()).hexdigest() if token and len(token) <= 128 else None

    def issue(self, origin, client_digest, previous):
        token = token_urlsafe(32)
        now = monotonic()
        with self._lock:
            self._sessions = {k: v for k, v in self._sessions.items() if v.expires > now}
            old = self._key(previous)
            if (existing := self._sessions.get(old)) and existing.origin == origin:
                self._sessions.pop(old)
            if len(self._sessions) >= MAX_SESSIONS:
                raise KnowledgeError("WEB_SESSION_CAPACITY", "本机会话已满，请退出不用的会话后重试。", 429)
            self._sessions[self._key(token)] = BrowserSession(origin, now + TTL_SECONDS, client_digest)
        return token

    def revoke(self, token, origin):
        key = self._key(token)
        with self._lock:
            if (existing := self._sessions.get(key)) and existing.origin == origin:
                self._sessions.pop(key)

    def authenticate(self, request, access):
        origin = _origin(request)
        if request.method not in {"GET", "HEAD"}:
            _require_same_origin(request, origin)
        key = self._key(request.cookies.get(COOKIE))
        with self._lock:
            session = self._sessions.get(key)
            if session and session.expires <= monotonic():
                self._sessions.pop(key)
                session = None
        if not session or session.origin != origin:
            raise KnowledgeError("AUTH_REQUIRED", "请先登录工作台。", 401)
        return access.authenticate_client_digest(session.client_digest) if session.client_digest else OWNER


def install_workbench_sessions(app: FastAPI, sessions: BrowserSessions):
    @app.post("/v1/workbench/session")
    def sign_in(request: Request, body: Login):
        origin = _origin(request)
        _require_same_origin(request, origin)
        credential = body.credential.get_secret_value()
        actor = app.state.access.authenticate(credential)
        digest = None if actor.is_owner else sha256(credential.encode()).hexdigest()
        token = sessions.issue(origin, digest, request.cookies.get(COOKIE))
        response = JSONResponse({"role": "owner" if actor.is_owner else "reader"},
                                headers={"Cache-Control": "no-store"})
        response.set_cookie(COOKIE, token, max_age=TTL_SECONDS, path="/v1", httponly=True,
                            secure=request.url.scheme == "https", samesite="strict")
        return response

    @app.get("/v1/workbench/session")
    def current_session(request: Request):
        actor = sessions.authenticate(request, app.state.access)
        return JSONResponse({"role": "owner" if actor.is_owner else "reader"},
                            headers={"Cache-Control": "no-store"})

    @app.delete("/v1/workbench/session", status_code=204)
    def sign_out(request: Request):
        origin = _origin(request)
        _require_same_origin(request, origin)
        sessions.revoke(request.cookies.get(COOKIE), origin)
        response = Response(status_code=204, headers={"Cache-Control": "no-store"})
        response.delete_cookie(COOKIE, path="/v1", httponly=True,
                               secure=request.url.scheme == "https", samesite="strict")
        return response
