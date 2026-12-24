"""Small per-client read grants, always bound to immutable document identifiers."""

import hashlib
import hmac
import os
import re
import secrets
from dataclasses import dataclass

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .file_lifecycle import file_identity, path_key
from .models import ClientGrant, FileRevision, ParsedView, ReadClient, SourceFile


@dataclass(frozen=True)
class Actor:
    client_id: str | None = None
    # Request-only retrieval restrictions, never stored as a grant.
    fixed_retrieval: tuple[str, str, str] | None = None
    folder_retrieval: str | None = None
    selected_retrieval: tuple[tuple[str, str, str], ...] | None = None
    # Same revision of the delegation must still exist when SQL captures the search pool.
    mcp_version: int | None = None

    @property
    def is_owner(self):
        return self.client_id is None


OWNER = Actor()


def grant_conditions(actor):
    """Apply inside the client grant EXISTS, before ranking, counting or pagination."""
    def contains(key):
        folders = func.jsonb_array_elements_text(ReadClient.mcp_policy[key]).table_valued("value")
        return select(1).select_from(folders).where(
            func.starts_with(SourceFile.path_key, folders.c.value + "/")
        ).correlate(ReadClient, SourceFile).exists()

    revision = () if actor.mcp_version is None else (ReadClient.revocation_version == actor.mcp_version,)
    return (*revision, or_(func.coalesce(func.jsonb_array_length(ReadClient.mcp_policy["allow_folders"]), 0) == 0,
                contains("allow_folders")), ~contains("deny_folders"))


def check_path(session, actor, path):
    if actor.is_owner:
        return
    client = session.get(ReadClient, actor.client_id)
    policy = (client.mcp_policy or {}) if client else {}
    allow = policy.get("allow_folders", [])
    key = path_key(path)
    if ((allow and not any(key.startswith(p + "/") for p in allow))
            or any(key.startswith(p + "/") for p in policy.get("deny_folders", []))):
        raise KnowledgeError("FILE_NOT_FOUND", "找不到获授权的资料或版本。", 404)


def _check_folder(session, actor, file_id):
    file = session.get(SourceFile, file_id)
    if file is not None:
        check_path(session, actor, file.relative_path)


def require_read(session, actor, file_id, revision_id, view_id):
    if actor.is_owner:
        return
    _check_folder(session, actor, file_id)
    conditions = [
        ReadClient.client_id == actor.client_id, ReadClient.enabled.is_(True),
        ClientGrant.client_id == ReadClient.client_id, ClientGrant.file_id == file_id,
        ClientGrant.revision_id == revision_id,
    ]
    if view_id is not None:
        conditions.append(ClientGrant.view_id == view_id)
    allowed = session.scalar(select(exists().where(*conditions)))
    if not allowed:
        raise KnowledgeError("FILE_NOT_FOUND", "找不到获授权的资料或版本。", 404)


def readable_view(session, actor, file_id, revision_id, view_id=None):
    """Resolve an authorized view without revealing metadata from other views."""
    _check_folder(session, actor, file_id)
    query = select(ParsedView).join(
        ClientGrant, and_(ClientGrant.view_id == ParsedView.view_id,
                         ClientGrant.revision_id == ParsedView.revision_id),
    ).join(ReadClient, ReadClient.client_id == ClientGrant.client_id).where(
        ClientGrant.client_id == actor.client_id, ReadClient.enabled.is_(True),
        ClientGrant.file_id == file_id,
    )
    if revision_id is not None:
        query = query.where(ParsedView.revision_id == revision_id)
    if view_id is not None:
        query = query.where(ParsedView.view_id == view_id)
    choices = list(session.scalars(query.order_by(ParsedView.view_id)))
    if not choices:
        raise KnowledgeError("FILE_NOT_FOUND", "找不到获授权的资料或版本。", 404)
    if len(choices) > 1:
        raise KnowledgeError("VIEW_AMBIGUOUS", "有多个获授权的解析视图，请指定 view_id。", 409)
    return choices[0]


def _require_manual(client):
    if client.mcp_policy is not None and not client.mcp_policy.get("static"):
        raise KnowledgeError("MCP_MANAGED", "请在工作台的外部授权中修改此客户端。", 409)


class AccessService:
    def __init__(self, service, owner_key):
        self.service = service
        self.owner_key = owner_key

    def authenticate(self, token):
        if not token:
            raise KnowledgeError("AUTH_REQUIRED", "需要有效的访问凭证。", 401)
        if hmac.compare_digest(token.encode(), self.owner_key.encode()):
            return OWNER
        return self.authenticate_client_digest(hashlib.sha256(token.encode()).hexdigest())

    def authenticate_client_digest(self, digest):
        with Session(self.service.engine) as session:
            client = session.scalar(select(ReadClient).where(
                ReadClient.token_sha256 == digest, ReadClient.enabled.is_(True),
            ))
            if client is not None:
                return Actor(client.client_id)
        raise KnowledgeError("AUTH_REQUIRED", "需要有效的访问凭证。", 401)

    def authenticate_mcp(self, token):
        if token:
            digest = hashlib.sha256(token.encode()).hexdigest()
            with Session(self.service.engine) as session:
                client = session.scalar(select(ReadClient).where(
                    ReadClient.mcp_token_sha256 == digest, ReadClient.enabled.is_(True)))
                if client is not None:
                    return Actor(client.client_id, mcp_version=client.revocation_version), client.revocation_version, client.mcp_policy
        raise KnowledgeError("AUTH_REQUIRED", "需要有效的 MCP 专用凭证。", 401)

    def create_client(self, client_id, *, issue_mcp=False, allow_mcp_notes=False):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", client_id):
            raise KnowledgeError("INVALID_CLIENT", "客户端编号只接受字母、数字、短横线和下划线。", 422)
        token = secrets.token_urlsafe(32)
        mcp_token = secrets.token_urlsafe(32) if issue_mcp else None
        with self.service.job_transaction() as session:
            if session.get(ReadClient, client_id) is not None:
                raise KnowledgeError("CLIENT_EXISTS", "客户端编号已存在。", 409)
            session.add(ReadClient(client_id=client_id, token_sha256=hashlib.sha256(token.encode()).hexdigest(),
                mcp_token_sha256=hashlib.sha256(mcp_token.encode()).hexdigest() if mcp_token else None,
                mcp_policy={"static": True, "notes": allow_mcp_notes} if issue_mcp else None, enabled=True))
        return {"client_id": client_id, "token": token} | ({"mcp_token": mcp_token} if issue_mcp else {})

    def set_enabled(self, client_id, enabled):
        with self.service.job_transaction() as session:
            client = session.get(ReadClient, client_id)
            if client is None:
                raise KnowledgeError("CLIENT_NOT_FOUND", "找不到该客户端。", 404)
            _require_manual(client)
            if client.enabled and not enabled:
                client.revocation_version += 1
            client.enabled = enabled
        return {"client_id": client_id, "enabled": enabled}

    def set_grant(self, client_id, file_id, revision_id, view_id, allowed):
        with self.service.job_transaction() as session:
            client = session.get(ReadClient, client_id)
            if client is None:
                raise KnowledgeError("CLIENT_NOT_FOUND", "找不到该客户端。", 404)
            _require_manual(client)
            revision = session.get(FileRevision, revision_id)
            view = session.get(ParsedView, view_id)
            if not revision or revision.file_id != file_id or not view or view.revision_id != revision_id:
                raise KnowledgeError("INVALID_GRANT", "文件、修订和解析视图必须来自同一份资料。", 422)
            if allowed:
                self._confirm_source(session, session.get(SourceFile, file_id))
            identity = (client_id, file_id, revision_id, view_id)
            grant = session.get(ClientGrant, identity)
            if allowed and grant is None:
                session.add(ClientGrant(client_id=client_id, file_id=file_id, revision_id=revision_id, view_id=view_id))
            elif not allowed:
                # A pending organization approval must not re-grant access,
                # even if this client had no active grant when it was revoked.
                client.revocation_version += 1
                if grant is not None:
                    session.delete(grant)
        return {"client_id": client_id, "file_id": file_id, "revision_id": revision_id, "view_id": view_id,
                "allowed": allowed}

    def _confirm_source(self, session, file):
        if file.fs_identity is None:
            raise KnowledgeError("GRANT_IDENTITY_UNCONFIRMED", "资料身份尚未确认，请先在原资料目录同步。", 409)
        if file.withdrawn_at is not None:
            return  # A withdrawn immutable history can still be granted explicitly.
        revision = session.get(FileRevision, file.observed_revision_id)
        try:
            path, _, _ = self.service._source(
                file.relative_path, ".pdf" if file.kind == "PDF" else ".md", folder_scan=True,
            )
            with path.open("rb") as stream:
                before = os.fstat(stream.fileno())
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                after = os.fstat(stream.fileno())
            current = path.stat(follow_symlinks=False)
            valid = (
                revision is not None and digest == revision.content_sha256
                and all(file_identity(info) == file.fs_identity and info.st_size == revision.byte_size
                        for info in (before, after, current))
                and before.st_mtime_ns == after.st_mtime_ns == current.st_mtime_ns
            )
        except (KnowledgeError, OSError):
            valid = False
        if not valid:
            raise KnowledgeError("GRANT_INPUT_CHANGED", "资料已变化，请先同步再授予访问。", 409)
