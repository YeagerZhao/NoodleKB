"""Loopback-only browser sessions. Existing bearer and MCP auth are independent."""
from dataclasses import dataclass, field, replace
from hashlib import sha256
from secrets import compare_digest, token_hex, token_urlsafe
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .access import OWNER
from .errors import KnowledgeError
from .workbench_launch import WORKBENCH, sign_launch

COOKIE = "noodlekb_workbench"
TTL_SECONDS = 8 * 60 * 60
MAX_SESSIONS = 128
LAUNCH_SECONDS = 60
COOKIE_ROUTES = frozenset({
    ("GET", "/v1/workbench/mcp/clients"),
    ("POST", "/v1/workbench/mcp/clients"),
    ("PUT", "/v1/workbench/mcp/clients/{client_id}"),
    ("POST", "/v1/workbench/mcp/clients/{client_id}/revoke"),
    ("POST", "/v1/workbench/mcp/clients/{client_id}/rotate"),
    ("POST", "/v1/workbench/mcp/decisions/{approval_id}"),
    ("GET", "/v1/workbench/chat/threads"),
    ("GET", "/v1/workbench/projects"),
    ("POST", "/v1/workbench/projects"),
    ("POST", "/v1/workbench/projects/pick-folder"),
    ("PUT", "/v1/workbench/projects/{project_id}/permissions"),
    ("GET", "/v1/workbench/projects/{project_id}/runs"),
    ("POST", "/v1/workbench/projects/{project_id}/runs"),
    ("GET", "/v1/workbench/projects/{project_id}/runs/{run_id}"),
    ("GET", "/v1/workbench/projects/{project_id}/files"),
    ("POST", "/v1/workbench/projects/{project_id}/files"),
    ("GET", "/v1/workbench/projects/{project_id}/graph"),
    ("GET", "/v1/workbench/library/graph"),
    ("POST", "/v1/workbench/projects/{project_id}/notes/{note_id}/topics"),
    ("GET", "/v1/workbench/host-activity"),
    ("GET", "/v1/note-generation/host/{job_id}/figures"),
    ("GET", "/v1/note-generation/host/{job_id}/figures/{figure_id}"),
    ("POST", "/v1/note-generation/host/{job_id}/figures/review"),
    ("GET", "/v1/files"),
    ("GET", "/v1/workbench/capabilities"),
    ("POST", "/v1/workbench/sync"),
    ("POST", "/v1/workbench/organization/preview"),
    ("POST", "/v1/workbench/organization/agent"),
    ("GET", "/v1/workbench/organization/plans/{plan_id}"),
    ("POST", "/v1/workbench/organization/plans/{plan_id}/assign"),
    ("POST", "/v1/workbench/organization/plans/{plan_id}/execute"),
    ("POST", "/v1/workbench/organization/plans/{plan_id}/reject"),
    ("GET", "/v1/workbench/sources/{file_id}/preparation"),
    ("POST", "/v1/workbench/sources/{file_id}/preparation"),
    ("POST", "/v1/workbench/search"),
    ("GET", "/v1/workbench/note-catalog"),
    ("GET", "/v1/workbench/standalone-notes"),
    ("POST", "/v1/workbench/standalone-notes"),
    ("PUT", "/v1/workbench/standalone-notes/{note_id}"),
    ("GET", "/v1/workbench/navigation"),
    ("POST", "/v1/workbench/navigation/rebuild"),
    ("POST", "/v1/workbench/navigation/visibility"),
    ("GET", "/v1/workbench/generation-history"),
    ("POST", "/v1/workbench/ask"),
    ("POST", "/v1/workbench/chat/turns"),
    ("POST", "/v1/workbench/chat/turns/{turn_id}/resume"),
    ("POST", "/v1/workbench/chat/turns/{turn_id}/confirm-project"),
    ("POST", "/v1/workbench/chat/turns/{turn_id}/continue-project"),
    ("POST", "/v1/workbench/chat/turns/{turn_id}/generation-source"),
    ("POST", "/v1/workbench/chat/turns/{turn_id}/classification"),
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
    ("POST", "/v1/note-generation/batch"),
    ("POST", "/v1/note-generation"),
    ("POST", "/v1/note-generation/book"),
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


class Launch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    challenge: str = Field(pattern=r"^[a-f0-9]{64}$")
    proof: SecretStr = Field(min_length=64, max_length=64)


class ModelPermission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    cloud: bool


def require_model_permission(request: Request):
    # Called after authentication. Bearer requests keep their own explicit policies.
    if "authorization" not in request.headers and getattr(request.state, "workbench_cloud", None) is not True:
        raise KnowledgeError("WEB_CLOUD_DISABLED", "本次登录未授权模型服务，请退出后重新选择。", 403)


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
    cloud: bool | None = None
    followups: set[str] = field(default_factory=set, compare=False, repr=False)


class BrowserSessions:
    def __init__(self):
        self._sessions: dict[str, BrowserSession] = {}
        self._launches: dict[str, float] = {}
        self._lock = Lock()

    def challenge(self):
        value = token_hex(32)
        with self._lock:
            now = monotonic()
            self._launches = {k: v for k, v in self._launches.items() if v > now}
            if len(self._launches) >= MAX_SESSIONS:
                raise KnowledgeError("LAUNCH_CAPACITY", "请稍后再打开工作台。", 429)
            self._launches[value] = now + LAUNCH_SECONDS
        return value

    def redeem(self, body, owner_key, origin):
        expected = sign_launch(owner_key, origin, body.challenge)
        denied = KnowledgeError("LAUNCH_INVALID", "打开链接已失效，请重新双击 Open-NoodleKB.cmd。", 401)
        if not compare_digest(expected.encode(), body.proof.get_secret_value().encode()):
            raise denied
        with self._lock:
            if self._launches.pop(body.challenge, 0) <= monotonic():
                raise denied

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

    def watch_publication(self, request, turn_id):
        # The grant dies with the original session. No cookie is stored on disk.
        key = self._key(request.cookies.get(COOKIE))
        with self._lock:
            session = self._sessions.get(key)
            if session and session.cloud and session.client_digest is None and session.expires > monotonic():
                session.followups.add(turn_id)

    def permits_followup(self, turn_id):
        with self._lock:
            return any(turn_id in s.followups and s.cloud and s.client_digest is None
                       and s.expires > monotonic() for s in self._sessions.values())

    def choose_models(self, request, cloud):
        origin = _origin(request)
        _require_same_origin(request, origin)
        key = self._key(request.cookies.get(COOKIE))
        with self._lock:
            session = self._sessions.get(key)
            if not session or session.origin != origin or session.expires <= monotonic():
                raise KnowledgeError("AUTH_REQUIRED", "请先登录工作台。", 401)
            if session.client_digest is not None:
                raise KnowledgeError("OWNER_REQUIRED", "仅本人可授权模型。", 403)
            # The owner can withdraw consent during a session. Expanding it
            # still requires a fresh login, including from a stale browser tab.
            if session.cloud is False and cloud:
                raise KnowledgeError("WEB_PERMISSION_SET", "请退出后重新登录并授权模型。", 409)
            self._sessions[key] = replace(session, cloud=cloud, followups=session.followups if cloud else set())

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
        request.state.workbench_cloud = session.cloud
        return access.authenticate_client_digest(session.client_digest) if session.client_digest else OWNER


def install_workbench_sessions(app: FastAPI, sessions: BrowserSessions):
    def signed_in(request, origin, digest):
        token = sessions.issue(origin, digest, request.cookies.get(COOKIE))
        response = JSONResponse({"role": "owner" if digest is None else "reader"},
                                headers={"Cache-Control": "no-store"})
        response.set_cookie(COOKIE, token, max_age=TTL_SECONDS, path="/v1", httponly=True,
                            secure=request.url.scheme == "https", samesite="strict")
        return response

    @app.get("/v1/workbench/launch")
    def launch_challenge(request: Request):
        if _origin(request) != WORKBENCH:
            raise KnowledgeError("WEB_ORIGIN_REQUIRED", "请使用本机工作台地址。", 403)
        return JSONResponse({"challenge": sessions.challenge()}, headers={"Cache-Control": "no-store"})

    @app.post("/v1/workbench/launch")
    def launch(request: Request, body: Launch):
        origin = _origin(request)
        _require_same_origin(request, origin)
        if origin != WORKBENCH:
            raise KnowledgeError("WEB_ORIGIN_REQUIRED", "请使用本机工作台地址。", 403)
        sessions.redeem(body, app.state.access.owner_key, origin)
        return signed_in(request, origin, None)

    @app.post("/v1/workbench/session")
    def sign_in(request: Request, body: Login):
        origin = _origin(request)
        _require_same_origin(request, origin)
        credential = body.credential.get_secret_value()
        actor = app.state.access.authenticate(credential)
        digest = None if actor.is_owner else sha256(credential.encode()).hexdigest()
        return signed_in(request, origin, digest)

    @app.get("/v1/workbench/session")
    def current_session(request: Request):
        actor = sessions.authenticate(request, app.state.access)
        info = {"role": "owner" if actor.is_owner else "reader"}
        if request.state.workbench_cloud is not None:
            info["cloud"] = request.state.workbench_cloud
        return JSONResponse(info, headers={"Cache-Control": "no-store"})

    @app.put("/v1/workbench/session/models")
    def choose_models(request: Request, body: ModelPermission):
        sessions.choose_models(request, body.cloud)
        return JSONResponse({"role": "owner", "cloud": body.cloud}, headers={"Cache-Control": "no-store"})

    @app.delete("/v1/workbench/session", status_code=204)
    def sign_out(request: Request):
        origin = _origin(request)
        _require_same_origin(request, origin)
        sessions.revoke(request.cookies.get(COOKIE), origin)
        response = Response(status_code=204, headers={"Cache-Control": "no-store"})
        response.delete_cookie(COOKIE, path="/v1", httponly=True,
                               secure=request.url.scheme == "https", samesite="strict")
        return response
