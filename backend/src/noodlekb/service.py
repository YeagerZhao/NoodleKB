"""G1 的单文件资料链路：原件只读，历史回读只使用已保存快照。"""

import hashlib
import os
import re
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from uuid import uuid4

from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .access import grant_conditions, OWNER, readable_view, require_read
from .file_lifecycle import file_identity, path_key, require_same_identity
from .library_binding import bind_library
from .markdown import markdown_lines, parse_markdown
from .models import ClientGrant, EvidenceAnchor, FileRevision, ParsedView, ReadClient, SourceFile
from .parsing import ingest as pdf_ingest

PARSE_PROFILE_HASH = hashlib.sha256(
    b"markdown-atx-v2;utf8-sig;fenced-code;valid-backtick-info;one-based-lines"
).hexdigest()
MAX_MARKDOWN_BYTES = 10 * 1024 * 1024
INTERNAL_PARTS = {".git", ".noodle", ".noodle-assets", ".local", ".local-only", ".venv", "node_modules", "__pycache__"}
_OBSERVATION_ERRORS = {
    "FILE_UNREADABLE", "FILE_TOO_LARGE", "INVALID_MARKDOWN_CONTENT", "INVALID_ENCODING",
    "PDF_INVALID", "PDF_ENCRYPTED", "PDF_TOO_MANY_PAGES", "PDF_EMPTY",
}


def check_unlinked_path(root: Path, relative: Path):
    current = root
    for part in ("", *relative.parts):
        current = current / part
        if current.is_symlink() or current.is_junction():
            raise KnowledgeError("PATH_OUT_OF_SCOPE", "同步不跟随符号链接或目录联接。", 403)


class FileService:
    def __init__(self, engine: Engine, knowledge_root: Path, data_root: Path, *, index_profile=None, embedding_client=None, allow_query_cloud=False, default_search_mode="lexical", answer_client=None, allow_generation_cloud=False, rerank_client=None, allow_rerank_cloud=False, translation_client=None, allow_translation_cloud=False, fast_min_score=None, enhanced_min_score=None):
        if engine.dialect.name != "postgresql":
            raise ValueError("G1 requires PostgreSQL")
        self.engine = engine
        self.knowledge_root = Path(knowledge_root).resolve()
        self.data_root = Path(data_root).resolve()
        if not self.knowledge_root.is_dir():
            raise KnowledgeError("INVALID_ROOT", "资料根目录不存在。")
        if self.knowledge_root.is_relative_to(self.data_root):
            raise KnowledgeError("INVALID_ROOT", "内部保存目录不能包含整个资料目录。")
        from .index_profiles import IndexProfile
        self.index_profile = index_profile or IndexProfile()
        self.embedding_client = embedding_client
        self.allow_query_cloud = allow_query_cloud
        self.default_search_mode = default_search_mode
        self.embedding_before_send = None
        self.answer_client = answer_client
        self.allow_generation_cloud = allow_generation_cloud
        self.answer_before_send = None
        self.answer_token_counter = None
        self.rerank_client = rerank_client
        self.allow_rerank_cloud = allow_rerank_cloud
        self.rerank_before_send = None
        self.rerank_token_counter = None
        self.translation_client = translation_client
        self.allow_translation_cloud = allow_translation_cloud
        self.translation_before_send = None
        from .evidence_selection import parse_threshold
        self.fast_min_score = parse_threshold(fast_min_score, "NOODLE_FAST_MIN_SCORE")
        self.enhanced_min_score = parse_threshold(enhanced_min_score, "NOODLE_ENHANCED_MIN_SCORE")
        self._guard = None
        self._write_lock = threading.Lock()
        # A discovery snapshot must not race a managed rename. Always take
        # this before _write_lock and never reacquire it from single-file sync.
        self._inventory_lock = threading.Lock()
        self._project_roots = {}
        self._organization_decisions = threading.Lock()
        self._organization_continuing = set()
        self.warmup_timing = {}

    def start(self):
        """数据库会话锁在服务存活期间保持；不自动建表，不接管其他实例。"""
        if self._guard is not None:
            return
        connection = self.engine.connect()
        try:
            self._lock_key = bind_library(connection, self.knowledge_root, self.data_root)
            from .project_scope import load_roots
            load_roots(self, connection)
            self.data_root.mkdir(parents=True, exist_ok=True)
            (self.data_root / "snapshots").mkdir(exist_ok=True)
            connection.commit()
            from .runtime_resources import warm_local_runtime
            self.warmup_timing = warm_local_runtime(self)
        except Exception:
            # 会话锁不随事务回滚释放；启动失败时关闭真正的数据库会话。
            connection.invalidate()
            connection.close()
            raise
        self._guard = connection

    def stop(self):
        with self._write_lock:
            if self._guard is not None:
                connection, self._guard = self._guard, None
                if connection.closed or connection.invalidated:
                    connection.close()
                    return
                try:
                    connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": self._lock_key})
                    connection.commit()
                except DBAPIError as error:
                    connection.invalidate()
                    if not error.connection_invalidated:
                        raise
                except Exception:
                    connection.invalidate()
                    raise
                finally:
                    connection.close()

    def close(self):
        """Terminal cleanup; stop() alone still permits restarting the DB guard."""
        from .runtime_resources import close_provider_clients
        try:
            self.stop()
        finally:
            close_provider_clients(self.embedding_client, self.answer_client, self.rerank_client,
                                   self.translation_client, getattr(self, "planning_client", None))

    def _require_running(self):
        if self._guard is None or self._guard.closed or self._guard.invalidated:
            raise KnowledgeError("SERVICE_NOT_READY", "资料服务尚未就绪，请重新启动。", 503)

    @contextmanager
    def _write_transaction(self):
        # Session 只管理本次事务；连接由服务持有，结束事务不会关闭它或更换会话。
        try:
            with Session(bind=self._guard) as session, session.begin():
                yield session
        except DBAPIError as error:
            if error.connection_invalidated:
                raise KnowledgeError(
                    "SERVICE_NOT_READY", "持锁连接已断开，写入停止，请重新启动服务。", 503
                ) from None
            raise

    def _source(self, relative_path: str, suffix=".md", *, folder_scan: bool = False) -> tuple[Path, str, str]:
        requested = Path(relative_path)
        windows_path = PureWindowsPath(relative_path)
        if not relative_path or requested.anchor or windows_path.anchor or ".." in windows_path.parts:
            raise KnowledgeError("PATH_OUT_OF_SCOPE", "只允许资料目录内的相对路径。", 403)
        if any(part.casefold() in INTERNAL_PARTS for part in windows_path.parts):
            raise KnowledgeError("PATH_OUT_OF_SCOPE", "内部文件不能作为资料接入。", 403)
        from .project_paths import source_parts
        root, local = source_parts(self, requested)
        try:
            if folder_scan or root != self.knowledge_root:
                # Recheck inside the file write lock, just before opening the discovered path.
                check_unlinked_path(root, local)
            source = (root / local).resolve(strict=True)
        except PermissionError:
            raise KnowledgeError("FILE_UNREADABLE", "无法读取指定资料。", 403) from None
        except (OSError, RuntimeError):
            raise KnowledgeError("FILE_NOT_FOUND", "找不到指定资料。", 404) from None
        if not source.is_relative_to(root) or source.is_relative_to(self.data_root):
            raise KnowledgeError("PATH_OUT_OF_SCOPE", "文件不在允许的资料范围。", 403)
        if any(part.casefold() in INTERNAL_PARTS for part in source.relative_to(root).parts):
            raise KnowledgeError("PATH_OUT_OF_SCOPE", "内部目录的链接也不能作为资料接入。", 403)
        if not source.is_file():
            raise KnowledgeError("FILE_NOT_FOUND", "指定对象不是文件。", 404)
        if source.suffix.lower() != suffix:
            raise KnowledgeError("UNSUPPORTED_FORMAT", f"此接口只接受 {suffix} 文件。", 415)
        displayed = source.relative_to(root).as_posix()
        if root != self.knowledge_root:
            if source.stat().st_nlink != 1:
                raise KnowledgeError("PATH_OUT_OF_SCOPE", "项目不接入硬链接文件。", 403)
            displayed = Path(*requested.parts[:len(requested.parts)-len(local.parts)], displayed).as_posix()
        return source, displayed, path_key(displayed)

    def _active_file(self, session, key):
        return session.scalar(select(SourceFile).where(
            SourceFile.path_key == key, SourceFile.withdrawn_at.is_(None),
        ))

    def _check_input_identity(self, session, file, identity, key, fingerprint):
        from .file_lifecycle import pending_move_paths
        if key in pending_move_paths(session):
            raise KnowledgeError("ORGANIZATION_PENDING", "归档操作尚待核对，请先恢复原操作。", 409)
        require_same_identity(file, identity)
        if file is not None and file.fs_identity is None and file.observed_revision_id:
            previous = session.get(FileRevision, file.observed_revision_id)
            if previous is None or previous.content_sha256 != fingerprint:
                raise KnowledgeError("FILE_IDENTITY_UNCONFIRMED", "旧资料内容已变化，请先同步目录核对身份。", 409)
        if file is None and identity is not None:
            registered = session.scalar(select(SourceFile.file_id).where(
                SourceFile.withdrawn_at.is_(None), SourceFile.fs_identity == identity,
                SourceFile.path_key != key,
            ).limit(1))
            if registered:
                raise KnowledgeError("FILE_IDENTITY_CHANGED", "此文件可能已移动，请先同步资料目录。", 409)

    @contextmanager
    def _observe_input(self, relative_path, suffix, limit, *, folder_scan):
        key = path_key(Path(relative_path).as_posix())
        try:
            source, displayed, key = self._source(relative_path, suffix, folder_scan=folder_scan)
            try:
                with source.open("rb") as stream:
                    data = stream.read(limit + 1)
                    identity = file_identity(os.fstat(stream.fileno()))
            except FileNotFoundError:
                raise KnowledgeError("FILE_NOT_FOUND", "找不到指定资料。", 404) from None
            except OSError:
                raise KnowledgeError("FILE_UNREADABLE", "无法读取指定资料。", 403) from None
            if len(data) > limit:
                raise KnowledgeError("FILE_TOO_LARGE", f"本步文件大小上限为 {limit // (1024 * 1024)} MiB。", 413)
            yield data, identity, source, displayed, key
        except KnowledgeError as error:
            if error.code in _OBSERVATION_ERRORS:
                with self._write_transaction() as session:
                    file = self._active_file(session, key)
                    if file is not None:
                        file.observation_error = error.code
                        file.last_sync_at = datetime.now(timezone.utc)
            raise

    def _snapshot_bytes(self, revision: FileRevision) -> bytes:
        path = (self.data_root / revision.snapshot_ref).resolve()
        if not path.is_relative_to(self.data_root):
            raise KnowledgeError("SNAPSHOT_CORRUPTED", "保存内容的引用不合法。", 409)
        try:
            data = path.read_bytes()
        except OSError:
            raise KnowledgeError("SNAPSHOT_MISSING", "已保存的内容缺失，不能改读磁盘最新版。", 409) from None
        if len(data) != revision.byte_size or hashlib.sha256(data).hexdigest() != revision.content_sha256:
            raise KnowledgeError("SNAPSHOT_CORRUPTED", "已保存的内容与记录不一致。", 409)
        return data

    def _save_snapshot(self, data: bytes, fingerprint: str, suffix=".md") -> str:
        relative = f"snapshots/{fingerprint}{suffix}"
        destination = self.data_root / relative
        if destination.exists():
            if destination.read_bytes() != data:
                raise KnowledgeError("SNAPSHOT_CORRUPTED", "已有内容快照损坏，未覆盖。", 409)
            return relative
        self._write_internal_file(destination, data)
        return relative

    @staticmethod
    def _write_internal_file(destination: Path, data: bytes):
        # 私有内部目录由单实例写入；临时文件完整关闭后才发布，不修改用户原件。
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @contextmanager
    def job_transaction(self):
        with self._write_lock:
            self._require_running()
            with self._write_transaction() as session:
                yield session

    def sync_pdf(self, relative_path: str, allow_cloud: bool = False, *, folder_scan: bool = False) -> dict:
        with self._write_lock:
            self._require_running()
            return pdf_ingest.sync_pdf(self, relative_path, allow_cloud, folder_scan=folder_scan)

    def get_pdf_job(self, job_id: str) -> dict:
        return pdf_ingest.get_pdf_job(self, job_id)

    def set_pdf_permission(self, job_id: str, allowed: bool) -> dict:
        return pdf_ingest.set_pdf_permission(self, job_id, allowed)

    def retry_pdf_job(self, job_id: str) -> dict:
        return pdf_ingest.retry_pdf_job(self, job_id)

    def require_pdf_permission(self, job_id, session=None):
        return pdf_ingest.require_pdf_permission(self, job_id, session)

    def save_pdf_artifact(self, artifact: dict) -> tuple[str, str]:
        return pdf_ingest.save_pdf_artifact(self, artifact)

    @staticmethod
    def _decode(data: bytes) -> str:
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise KnowledgeError("INVALID_ENCODING", "Markdown 必须是 UTF-8 编码。", 422) from None

    def sync_markdown(self, relative_path: str, *, folder_scan: bool = False) -> dict:
        with self._write_lock:
            self._require_running()
            from .notes import require_unmanaged_note_path
            require_unmanaged_note_path(self, path_key(Path(relative_path).as_posix()))
            with self._observe_input(relative_path, ".md", MAX_MARKDOWN_BYTES, folder_scan=folder_scan) as observed:
                data, identity, source, displayed, key = observed
                # Manual ingestion can resolve an alias inside the library.
                # Guard the actual canonical path as well as the request key.
                require_unmanaged_note_path(self, key, identity)
                if b"\0" in data:
                    raise KnowledgeError("INVALID_MARKDOWN_CONTENT", "Markdown 包含无法保存的空字符。", 422)
                content = self._decode(data)
            fingerprint = hashlib.sha256(data).hexdigest()
            with self._write_transaction() as session:
                file = self._active_file(session, key)
                self._check_input_identity(session, file, identity, key, fingerprint)
                created = file is None
                if file is None:
                    file = SourceFile(
                        file_id=str(uuid4()), relative_path=displayed, path_key=key,
                        visibility="PRIVATE", status="EMPTY", last_sync_at=datetime.now(timezone.utc),
                    )
                    session.add(file)
                    session.flush()
                revision = session.get(FileRevision, file.observed_revision_id) if file.observed_revision_id else None
                changed = revision is None or revision.content_sha256 != fingerprint
                if changed:
                    reference = self._save_snapshot(data, fingerprint)
                    revision = FileRevision(
                        revision_id=str(uuid4()), file_id=file.file_id, content_sha256=fingerprint,
                        snapshot_ref=reference, byte_size=len(data), created_at=datetime.now(timezone.utc),
                    )
                    session.add(revision)
                    session.flush()
                else:
                    self._snapshot_bytes(revision)
                view = session.scalar(select(ParsedView).where(
                    ParsedView.revision_id == revision.revision_id,
                    ParsedView.parse_profile_hash == PARSE_PROFILE_HASH,
                ))
                if view is None:
                    title, headings, status = parse_markdown(content, source.stem)
                    view = ParsedView(
                        view_id=str(uuid4()), revision_id=revision.revision_id,
                        parse_profile_hash=PARSE_PROFILE_HASH, title=title, headings=headings, status=status,
                    )
                    session.add(view)
                    session.flush()
                    locators = headings
                    if not headings and status == "PARSED":
                        locators = [{"line_start": 1, "line_end": len(content.splitlines()), "section_path": []}]
                    for heading in locators:
                        session.add(EvidenceAnchor(
                            anchor_id=str(uuid4()), view_id=view.view_id, revision_id=revision.revision_id,
                            locator={key: heading[key] for key in ("line_start", "line_end", "section_path")},
                        ))
                if file.indexed_view_id != view.view_id:
                    # A new parser view invalidates search even when bytes are unchanged.
                    # Existing chunks and explicit historical view reads are retained.
                    file.indexed_view_id = file.indexed_profile_hash = None
                file.relative_path, file.observed_revision_id = displayed, revision.revision_id
                file.fs_identity, file.observation_error = identity, None
                file.status, file.last_sync_at = view.status, datetime.now(timezone.utc)
                result = {
                    "file_id": file.file_id, "revision_id": revision.revision_id, "view_id": view.view_id,
                    "relative_path": displayed, "content_sha256": fingerprint, "status": view.status,
                    "changed": changed, "title": view.title,
                }
                if folder_scan:
                    result["outcome"] = "created" if created else ("updated" if changed else "unchanged")
                return result

    def list_files(self, *, actor=OWNER, prefix=None, limit=None, offset=0) -> list[dict]:
        self._require_running()
        if type(offset) is not int or offset < 0 or (limit is not None and (type(limit) is not int or not 1 <= limit <= 200)):
            raise KnowledgeError("INVALID_RANGE", "分页范围无效。", 400)
        if prefix:
            candidate = PureWindowsPath(prefix)
            if candidate.anchor or ".." in candidate.parts:
                raise KnowledgeError("PATH_OUT_OF_SCOPE", "只允许资料目录内的相对范围。", 403)
            prefix = path_key(Path(prefix.replace("\\", "/")).as_posix()).rstrip("/")
        else:
            prefix = None
        with Session(self.engine) as session:
            query = select(SourceFile).where(SourceFile.withdrawn_at.is_(None))
            if prefix and prefix != ".":
                query = query.where((SourceFile.path_key == prefix) | SourceFile.path_key.startswith(prefix + "/", autoescape=True))
            if not actor.is_owner:
                query = query.where(
                    SourceFile.observation_error.is_(None),
                    select(ClientGrant.client_id).join(ReadClient).where(
                        ClientGrant.client_id == actor.client_id, ReadClient.enabled.is_(True), *grant_conditions(actor),
                        ClientGrant.file_id == SourceFile.file_id,
                        ClientGrant.revision_id == SourceFile.observed_revision_id,
                    ).exists(),
                )
            query = query.order_by(SourceFile.path_key).offset(offset)
            if limit is not None:
                query = query.limit(limit)
            rows = list(session.scalars(query))
            result = [{
                "file_id": file.file_id, "relative_path": file.relative_path,
                "observed_revision_id": file.observed_revision_id, "visibility": file.visibility,
                "status": "OBSERVATION_FAILED" if file.observation_error else file.status,
                "observation_error": file.observation_error, "last_sync_at": file.last_sync_at,
            } for file in rows]
            if not actor.is_owner:
                for file in rows:
                    require_read(session, actor, file.file_id, file.observed_revision_id, None)
            return result

    def _default_parsed_view(self, session, revision_id, kind):
        """One default-view rule for ordinary reads and index publication checks.

        Prefer the currently configured parser profile; keep the established
        sole-legacy-view fallback. Explicit historical reads do not use this rule.
        """
        preferred = (pdf_ingest.profile_hash(pdf_ingest.MINERU_PROFILE)
                     if kind == "PDF" else PARSE_PROFILE_HASH)
        views = list(session.scalars(select(ParsedView).where(ParsedView.revision_id == revision_id)))
        view = next((row for row in views if row.parse_profile_hash == preferred), None)
        if view is None and len(views) == 1:
            view = views[0]
        if view is None:
            if kind == "PDF" and not views:
                raise KnowledgeError("PDF_NOT_READY", "PDF 还没有可读取的解析结果。", 409)
            raise KnowledgeError("VIEW_AMBIGUOUS", "没有唯一适用的解析结果，请指定视图。", 409)
        return view

    def read_revision(self, file_id, revision_id=None, line_start=None, line_end=None, view_id=None, page=None, *, actor=OWNER) -> dict:
        self._require_running()
        with Session(self.engine) as session:
            file = session.get(SourceFile, file_id)
            if file is None:
                if not actor.is_owner:
                    raise KnowledgeError("FILE_NOT_FOUND", "找不到获授权的资料或版本。", 404)
                raise KnowledgeError("FILE_NOT_FOUND", "找不到该资料。", 404)
            authorized_view = None
            if not actor.is_owner:
                target = revision_id if revision_id is not None else (None if view_id is not None else file.observed_revision_id)
                authorized_view = readable_view(session, actor, file_id, target, view_id)
            if revision_id == "":
                raise KnowledgeError("REVISION_NOT_FOUND", "必须指定有效版本，或省略版本参数。", 404)
            if revision_id is None and view_id is None:
                if file.withdrawn_at is not None:
                    raise KnowledgeError("FILE_WITHDRAWN", "资料已撤回，请指定历史版本或视图。", 409)
                if file.observation_error:
                    raise KnowledgeError("FILE_OBSERVATION_FAILED", "本次未能读取资料，请指定历史版本或视图。", 409)
            view = authorized_view
            if view_id is not None:
                view = session.get(ParsedView, view_id) if view_id else None
                if view is None:
                    raise KnowledgeError("VIEW_NOT_FOUND", "找不到指定的解析结果。", 404)
            target_revision_id = revision_id
            if target_revision_id is None:
                # 固定视图就同时固定源版本，不能再回退到文件的最新版本。
                target_revision_id = view.revision_id if view is not None else file.observed_revision_id
            if not target_revision_id:
                raise KnowledgeError("REVISION_NOT_FOUND", "该资料尚无可读取版本。", 404)
            revision = session.get(FileRevision, target_revision_id)
            if revision is None or revision.file_id != file_id:
                if view is not None and revision_id is None:
                    raise KnowledgeError("VIEW_NOT_FOUND", "该解析结果不属于指定资料。", 404)
                raise KnowledgeError("REVISION_NOT_FOUND", "该版本不属于指定资料。", 404)
            if view is not None and view.revision_id != revision.revision_id:
                raise KnowledgeError("VIEW_NOT_FOUND", "该解析结果不属于指定版本。", 404)
            if file.kind == "PDF":
                if line_start is not None or line_end is not None:
                    raise KnowledgeError("INVALID_RANGE", "PDF 请使用物理页码回读。", 400)
                if view is None:
                    view = self._default_parsed_view(session, revision.revision_id, file.kind)
                result = pdf_ingest.read_pdf(self, session, file, revision, view, page)
                require_read(session, actor, file_id, revision.revision_id, result["view_id"])
                return result
            if page is not None:
                raise KnowledgeError("INVALID_RANGE", "Markdown 请使用行范围回读。", 400)
            if view is None:
                view = self._default_parsed_view(session, revision.revision_id, file.kind)
            content = self._decode(self._snapshot_bytes(revision))
            lines = markdown_lines(content, keepends=True)
            if line_start is not None or line_end is not None:
                start = 1 if line_start is None else line_start
                end = len(lines) if line_end is None else line_end
                if any(not isinstance(value, int) or isinstance(value, bool) for value in (start, end)) or not 1 <= start <= end <= len(lines):
                    raise KnowledgeError("INVALID_RANGE", "行范围须从1开始，并位于该版本正文内。")
                content = "".join(lines[start - 1:end])
            result = {
                "file_id": file_id, "revision_id": revision.revision_id, "view_id": view.view_id,
                "text": content, "content_sha256": revision.content_sha256, "headings": view.headings,
            }
            require_read(session, actor, file_id, revision.revision_id, view.view_id)
            return result


    def index_documents(self, prefix=None):
        """Owner management path: build lexical indexes separately from ingestion."""
        from .retrieval import index_documents
        return index_documents(self, prefix=prefix)

    def index_embeddings(self, prefix=None, allow_cloud=False, *, actor=OWNER):
        from .vector_index import index_embeddings
        return index_embeddings(self, prefix=prefix, allow_cloud=allow_cloud, actor=actor)

    def search(self, query, prefix=None, kind=None, top_k=5, *, actor=OWNER, mode=None, allow_cloud=False, allow_rerank_cloud=False, preset=None):
        """HTTP and MCP share the same filtered lexical retrieval implementation."""
        from .retrieval import search
        return search(self, query, prefix=prefix, kind=kind, top_k=top_k, actor=actor, mode=mode, allow_cloud=allow_cloud,
                      allow_rerank_cloud=allow_rerank_cloud, preset=preset)

    def ask_knowledge(self, query, prefix=None, kind=None, top_k=5, *, actor=OWNER,
                      mode=None, allow_query_cloud=False, allow_generation_cloud=False, allow_rerank_cloud=False, expansion="none", progress=None, preset=None):
        from .qa import ask_knowledge
        return ask_knowledge(self, query, prefix=prefix, kind=kind, top_k=top_k, actor=actor,
                             mode=mode, allow_query_cloud=allow_query_cloud,
                             allow_generation_cloud=allow_generation_cloud, allow_rerank_cloud=allow_rerank_cloud, expansion=expansion, progress=progress, preset=preset)

    def retrieve_context(self, query, prefix=None, kind=None, top_k=5, *, actor=OWNER, mode=None,
                         allow_query_cloud=False, allow_rerank_cloud=False, expansion="none", preset=None):
        from .context_service import retrieve_context
        return retrieve_context(self, query, prefix=prefix, kind=kind, top_k=top_k, actor=actor,
                                mode=mode, allow_query_cloud=allow_query_cloud,
                                allow_rerank_cloud=allow_rerank_cloud, expansion=expansion, preset=preset)
