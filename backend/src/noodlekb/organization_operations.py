"""Execute one owner-approved, fixed-source move. The planner owns rule selection."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import stat
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .file_lifecycle import file_identity, path_key, update_position, _move_matches
from .models import ClientGrant, FileRevision, OrganizationOperation, ParsedView, ReadClient, SourceFile
from .note_files import _DEVICE_NAMES, _windows_stream
from .note_models import Note, NoteRevision
from .notes import managed_note_inventory, require_unmanaged_note_path
from .project_paths import require_move, source_parts
from .service import INTERNAL_PARTS

TARGET_FOLDERS = frozenset({"sources/courses", "sources/papers", "sources/books", "sources/projects"})
_PENDING = ("PREPARED", "NEEDS_REVIEW")


def _fail(code, message):
    raise KnowledgeError("ORGANIZATION_" + code, message, 409)


def _unsafe():
    _fail("PATH_UNSAFE", "路径不在允许范围、含链接，或不是受支持的普通文件。")


def _changed():
    _fail("SOURCE_CHANGED", "原件、版本或文件身份已变化，请同步后重新检查。")


def _occupied():
    _fail("TARGET_EXISTS", "目标已被占用，未覆盖。")


def _safe_part(part):
    return bool(part and not part.endswith((" ", "."))
                and part.casefold() not in INTERNAL_PARTS | {"notes"}
                and part.split(".", 1)[0].rstrip(" ").casefold() not in _DEVICE_NAMES
                and not any(ord(c) < 32 or ord(c) == 127 or c in '<>:"|?*\\' for c in part))


def valid_category(folder: str) -> bool:
    """Validate a relative directory name. Physical checks still run at execution."""
    if not isinstance(folder, str) or len(folder) > 4096:
        return False
    parts = folder.split("/")
    return (2 <= len(parts) <= 4 and parts[0] == "sources"
            and all(_safe_part(p) and p == p.strip() and not p.startswith(".") and len(p) <= 255
                    for p in parts[1:]))


def _validate_names(from_path, to_path, requested_name=None):
    for raw in (from_path, to_path):
        if (not isinstance(raw, str) or not raw or len(raw) > 4096 or "\\" in raw
                or PureWindowsPath(raw).anchor):
            _unsafe()
        parts = raw.split("/")
        if len(parts) < 2 or parts[0].casefold() not in {"00_inbox", "sources"}:
            _unsafe()
        if not all(_safe_part(part) for part in parts):
            _unsafe()
    source, target = Path(from_path), Path(to_path)
    if requested_name is not None and (
        not isinstance(requested_name, str) or requested_name != target.name or len(requested_name) > 255
        or requested_name != requested_name.strip() or requested_name.startswith(".")
        or requested_name.casefold() == "skill.md" or source.suffix.lower() != target.suffix.lower()
    ):
        _unsafe()
    if (not valid_category(target.parent.as_posix()) or (requested_name or source.name) != target.name
            or source.suffix.lower() not in {".md", ".pdf"} or from_path.casefold() == to_path.casefold()):
        _unsafe()


def _source_path(service, relative):
    root, local = source_parts(service, relative)
    return root / local


def _directory(service, relative):
    root, local = source_parts(service, relative)
    parent = root
    for part in ("", *local.parent.parts):
        parent /= part
        info = parent.lstat()
        attrs = getattr(info, "st_file_attributes", 0)
        if (not stat.S_ISDIR(info.st_mode) or attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or part and attrs & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM)):
            _unsafe()
    canonical = parent.resolve(strict=True)
    if (not canonical.is_relative_to(root) or canonical.is_relative_to(service.data_root)
            or canonical.parts != parent.parts):
        _unsafe()
    return info


def _exists(path):
    # Windows names can collide by case, including files absent from the DB.
    with os.scandir(path.parent) as entries:
        return any(entry.name.casefold() == path.name.casefold() for entry in entries)


def _category(service, relative, create, expected=None):
    """Bind an existing target or the direct parent of one planned child."""
    folder = Path(relative).parent
    target = _source_path(service, folder)
    if target.is_relative_to(service.data_root):
        _unsafe()
    try:
        actual = _directory(service, relative)
    except FileNotFoundError:
        if not create:
            _unsafe()
        actual = None
    # Another item in this batch may already have created the same child.
    # In that case the plan still pins its parent. Check both for links.
    parent_bound = actual is None or (create and isinstance(expected, str) and expected.startswith("parent:"))
    bound = _directory(service, folder.as_posix()) if parent_bound else actual
    if actual is None and _exists(target):
        _occupied()
    if actual is not None and actual.st_dev != bound.st_dev:
        _fail("CROSS_VOLUME", "仅支持同一卷内的移动。")
    if expected is not None and expected != _directory_id(bound, parent_bound):
        _fail("DIRECTORY_CHANGED", "目标目录或其父目录已变化，请重新预览。")
    return bound, actual is None


def _directory_id(info, parent):
    if not info.st_ino:
        _unsafe()
    return ("parent:" if parent else "dir:") + f"{info.st_dev}:{info.st_ino}"


def category_identity(service, folder, *, create_folder=False):
    if not valid_category(folder):
        _unsafe()
    try:
        info, missing = _category(service, folder + "/_", create_folder is True)
        return _directory_id(info, missing)
    except (OSError, RuntimeError):
        _unsafe()


def _assert_file(path, identity, revision, *, basic=False):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or file_identity(info) != identity or not identity
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or info.st_size != revision.byte_size):
        _changed()
    if not basic and not _move_matches(path, identity, revision):
        _changed()


def _pending(session, exclude=None):
    query = select(OrganizationOperation.payload).where(OrganizationOperation.state.in_(_PENDING))
    if exclude is not None:
        query = query.where(OrganizationOperation.operation_id != exclude)
    return session.scalars(query)


def _check(service, session, item, *, basic=False, operation_id=None, arrived=False):
    old, new = item["from_path"], item["to_path"]
    _validate_names(old, new, item.get("requested_name"))
    require_move(service, old, new)
    file = session.get(SourceFile, item["file_id"])
    if (not file or not file.fs_identity or file.withdrawn_at or file.observation_error
            or file.relative_path != old or file.path_key != path_key(old)
            or file.observed_revision_id != item["revision_id"]
            or file.fs_identity != item.get("fs_identity", file.fs_identity)
            or Path(old).suffix.lower() != (".pdf" if file.kind == "PDF" else ".md")):
        _changed()
    revision = session.get(FileRevision, file.observed_revision_id)
    if not revision or revision.file_id != file.file_id:
        _changed()
    if item.get("view_id"):
        view = session.get(ParsedView, item["view_id"])
        if not view or view.revision_id != revision.revision_id:
            _changed()
    for other in _pending(session, operation_id):
        if (file.file_id == other["file_id"] or file.fs_identity == other["fs_identity"]
                or {old.casefold(), new.casefold()} & {other["from_path"].casefold(), other["to_path"].casefold()}):
            _fail("PENDING", "该路径有未核对的移动记录，请先恢复原操作。")
    managed = managed_note_inventory(service)
    require_unmanaged_note_path(service, path_key(old), file.fs_identity, inventory=managed)
    require_unmanaged_note_path(service, path_key(new), inventory=managed)
    if service._active_file(session, path_key(new)) is not None:
        _occupied()
    try:
        source, target = _source_path(service, old), _source_path(service, new)
        src_dir = _directory(service, old)
        dst_dir, missing = _category(service, new, item.get("create_folder") is True, item.get("target_identity"))
        if src_dir.st_dev != dst_dir.st_dev:
            _fail("CROSS_VOLUME", "仅支持同一卷内的移动。")
        if arrived and missing:
            _changed()
        if not missing and _exists(source if arrived else target):
            _occupied()
        actual, displayed, _ = service._source(new if arrived else old, source.suffix.lower(), folder_scan=True)
        if displayed != (new if arrived else old):
            _unsafe()
        _assert_file(actual, file.fs_identity, revision, basic=basic)
        if actual.stat(follow_symlinks=False).st_dev != dst_dir.st_dev:
            _fail("CROSS_VOLUME", "仅支持同一卷内的移动。")
    except (OSError, RuntimeError):
        _unsafe()
    return file, revision


def check_move(service, file_id, revision_id, from_path, to_path, *, basic=False,
               create_folder=False, target_identity=None, requested_name=None):
    """Read-only preflight. Only execute_move may authorize a write."""
    service._require_running()
    with Session(service.engine) as session:
        file, _ = _check(service, session, dict(file_id=file_id, revision_id=revision_id,
                                                from_path=from_path, to_path=to_path, requested_name=requested_name,
                                                create_folder=create_folder, target_identity=target_identity), basic=basic)
        return file.fs_identity


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _impact(session, file_id, revision_id, view_id, client_id):
    file = session.get(SourceFile, file_id)
    if not file or file.withdrawn_at or file.observed_revision_id != revision_id:
        _changed()
    if view_id:
        view = session.get(ParsedView, view_id)
        if not view or view.revision_id != revision_id:
            _changed()
    client = None
    if client_id is not None:
        if not view_id:
            _fail("VIEW_REQUIRED", "共享需要已解析的固定版本。")
        client = session.get(ReadClient, client_id)
        if not client or not client.enabled:
            _fail("CLIENT_UNAVAILABLE", "共享对象不存在或已停用。")
        from .access import _require_manual
        _require_manual(client)
    grants = sorted(tuple(row) for row in session.execute(
        select(ClientGrant.client_id, ClientGrant.revision_id, ClientGrant.view_id, ReadClient.enabled)
        .join(ReadClient, ReadClient.client_id == ClientGrant.client_id).where(ClientGrant.file_id == file_id)))
    # An exact source grant permits historical reads too. Include every revision
    # it exposes, not just Note.current_revision_id, in the signed impact.
    notes = [dict(row) for row in session.execute(
        select(Note.note_id, NoteRevision.revision_id, NoteRevision.title)
        .join(NoteRevision, NoteRevision.note_id == Note.note_id)
        .where(Note.source_file_id == file_id, NoteRevision.source_revision_id == revision_id,
               NoteRevision.source_view_id == view_id)
        .order_by(Note.note_id, NoteRevision.version)).mappings()]
    digest = _digest([file_id, revision_id, view_id, file.visibility, grants, notes,
                      client_id, client.revocation_version if client else None])
    expands = bool(client_id) and (client_id, revision_id, view_id, True) not in grants
    return {"impact_digest": digest, "affected_notes": notes, "sharing_changed": expands}


def share_impact(service, file_id, revision_id, view_id=None, share_client_id=None):
    """Used only by the authenticated owner plan builder."""
    service._require_running()
    with Session(service.engine) as session:
        return _impact(session, file_id, revision_id, view_id, share_client_id)


def _owner_key(service, actor, key):
    from .organization_plan import require_organizer
    require_organizer(actor)
    if (not isinstance(key, str) or not 1 <= len(key) <= 128 or key != key.strip()
            or any(ord(c) < 32 for c in key)):
        raise KnowledgeError("INVALID_INPUT", "请使用有效的操作编号。", 422)
    service._require_running()


def _lookup(session, key):
    return session.scalar(select(OrganizationOperation).where(OrganizationOperation.idempotency_key == key))


def _receipt(op):
    return {
        "operation_id": op.operation_id, "state": op.state, "error_code": op.error_code,
        **{key: op.payload.get(key) for key in (
            "file_id", "revision_id", "view_id", "from_path", "to_path", "share_client_id")},
    }


def get_operation(service, actor, idempotency_key):
    return get_operations(service, actor, [idempotency_key]).get(idempotency_key)


def get_operations(service, actor, keys):
    keys = list(keys)
    for key in keys:
        _owner_key(service, actor, key)
    if not keys:
        return {}
    with Session(service.engine) as session:
        return {op.idempotency_key: _receipt(op) for op in session.scalars(select(OrganizationOperation).where(
            OrganizationOperation.idempotency_key.in_(keys)))}


def _verify_impact(service, session, item):
    from .organization_plan import current_rule_digest
    if actor_id := item.get("mcp_client"):
        # Every delegated write has an immutable, live, version-specific reader.
        from .access import Actor, check_path, require_read
        client = session.get(ReadClient, actor_id)
        if (not client or not client.enabled or item.get("share_client_id") is not None
                or client.revocation_version != item["revocation_version"]):
            _fail("PERMISSIONS_CHANGED", "客户端授权已变化，请重新预览。")
        check_path(session, Actor(client_id=actor_id), item["to_path"])
        require_read(session, Actor(client_id=actor_id), item["file_id"], item["revision_id"], item["view_id"])
    if current_rule_digest(service) != item["rule_digest"]:
        _fail("RULE_CHANGED", "整理规则已变化，请重新预览。")
    result = _impact(session, item["file_id"], item["revision_id"], item.get("view_id"), item.get("share_client_id"))
    if item.get("impact_digest") is not None and result["impact_digest"] != item["impact_digest"]:
        _fail("PERMISSIONS_CHANGED", "授权或关联笔记已变化，请重新预览。")
    if item.get("share_client_id") is not None and item.get("affected_notes") != result["affected_notes"]:
        _fail("PERMISSIONS_CHANGED", "共享影响已变化，请重新预览。")
    return result["impact_digest"]


def _now():
    return datetime.now(timezone.utc)


def _prepare(service, key, item, digest):
    with service._write_transaction() as session:
        op = _lookup(session, key)
        if op is not None:
            if op.request_digest != digest:
                raise KnowledgeError("IDEMPOTENCY_CONFLICT", "操作编号已用于另一项归档请求。", 409)
            return _receipt(op), True
        state, code = "PREPARED", None
        try:
            # Older plans without a pinned directory are valid only for the
            # original four, pre-existing destinations.
            if not item.get("target_identity") and (
                item.get("create_folder") or Path(item["to_path"]).parent.as_posix() not in TARGET_FOLDERS
            ):
                _unsafe()
            file, _ = _check(service, session, item, basic=True)
            item["fs_identity"] = file.fs_identity
            item["impact_digest"] = _verify_impact(service, session, item)
        except KnowledgeError as exc:
            if exc.status >= 500:
                raise
            state, code = "CONFLICT", exc.code
        now = _now()
        op = OrganizationOperation(operation_id=str(uuid4()), idempotency_key=key, request_digest=digest,
                                   payload=item, state=state, error_code=code, created_at=now, updated_at=now)
        session.add(op)
        return _receipt(op), False


def _rename(source, destination, identity, revision):
    """Windows FileRenameInfo: no replacement, no copy fallback, pinned source."""
    if os.name != "nt":
        _fail("MOVE_UNSUPPORTED", "当前只支持在 Windows 执行受控归档。")
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class RenameInfo(ctypes.Structure):
        _fields_ = [("flags", wintypes.DWORD), ("root", wintypes.HANDLE),
                    ("length", wintypes.DWORD), ("name", wintypes.WCHAR)]

    name = str(destination).encode("utf-16-le")
    buffer = ctypes.create_string_buffer(ctypes.sizeof(RenameInfo) + len(name))
    info = RenameInfo.from_buffer(buffer)
    info.length = len(name)  # Zero flags mean ReplaceIfExists is false.
    ctypes.memmove(ctypes.addressof(buffer) + RenameInfo.name.offset, name, len(name))
    rename = ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
    rename.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    rename.restype = wintypes.BOOL
    with _windows_stream(source, create=False, writable=False, for_rename=True) as stream:
        opened = os.fstat(stream.fileno())
        if (file_identity(opened) != identity or not stat.S_ISREG(opened.st_mode)
                or opened.st_size != revision.byte_size
                or hashlib.file_digest(stream, "sha256").hexdigest() != revision.content_sha256):
            _changed()
        if not rename(msvcrt.get_osfhandle(stream.fileno()), 3, buffer, len(buffer)):  # FileRenameInfo
            error = ctypes.get_last_error()
            if error in {80, 183}:  # ERROR_FILE_EXISTS / ERROR_ALREADY_EXISTS
                _occupied()
            raise ctypes.WinError(error)


def _publish(session, op, file):
    item = op.payload
    now = _now()
    update_position(file, item["to_path"], path_key(item["to_path"]), now)
    client_id = item.get("share_client_id")
    if client_id is not None:
        key = (client_id, file.file_id, item["revision_id"], item["view_id"])
        if session.get(ClientGrant, key) is None:
            session.add(ClientGrant(client_id=client_id, file_id=file.file_id,
                                    revision_id=item["revision_id"], view_id=item["view_id"]))
    op.state, op.updated_at = "COMPLETED", now


def _apply(service, operation_id, recovering):
    with service._write_transaction() as session:
        op = session.get(OrganizationOperation, operation_id)
        item = op.payload
        arrived = False
        try:
            source = _source_path(service, item["from_path"])
            target = _source_path(service, item["to_path"])
            create = item.get("create_folder") is True
            if recovering:
                # Never infer success from the destination name alone.
                _directory(service, item["from_path"])
                _, missing = _category(service, item["to_path"], create, item.get("target_identity"))
                arrived = not _exists(source)
                if arrived != (not missing and _exists(target)):
                    _fail("REVIEW_REQUIRED", "两条路径无法唯一核对。")
            if not arrived:
                file, revision = _check(service, session, item, basic=not create, operation_id=operation_id)
                _verify_impact(service, session, item)
                if create:
                    # Check the source hash and permissions before making any directory.
                    if os.name != "nt":
                        _fail("MOVE_UNSUPPORTED", "当前只支持在 Windows 执行受控归档。")
                    _, missing = _category(service, item["to_path"], True, item.get("target_identity"))
                    if missing:
                        target.parent.mkdir()  # Never create an unplanned ancestor.
                    _directory(service, item["to_path"])
                _rename(source, target, file.fs_identity, revision)
                arrived = True
            file, _ = _check(service, session, item, operation_id=operation_id, arrived=True)
            _verify_impact(service, session, item)
        except (OSError, KnowledgeError) as exc:
            if isinstance(exc, KnowledgeError) and exc.status >= 500:
                raise
            if arrived or recovering:
                # Do not reverse the rename or let synchronization take either path.
                op.state, op.error_code = "NEEDS_REVIEW", "ORGANIZATION_REVIEW_REQUIRED"
            else:
                op.state = "CONFLICT"
                op.error_code = exc.code if isinstance(exc, KnowledgeError) else "ORGANIZATION_MOVE_FAILED"
            op.updated_at = _now()
        else:
            _publish(session, op, file)
        return _receipt(op)


def execute_move(service, actor, item, *, idempotency_key, confirm_share=False):
    """Apply a server-side plan item, or reconcile its own durable intent on retry."""
    _owner_key(service, actor, idempotency_key)
    keys = ("file_id", "revision_id", "view_id", "from_path", "to_path", "rule_digest",
            "fs_identity", "share_client_id", "impact_digest", "affected_notes", "create_folder", "target_identity",
            "requested_name")
    item = {key: item[key] for key in keys if key in item}
    if not all(item.get(k) for k in ("file_id", "revision_id", "from_path", "to_path", "rule_digest")):
        raise KnowledgeError("INVALID_INPUT", "请使用完整的归档计划。", 422)
    if item.get("share_client_id") is not None:
        if confirm_share is not True or not item.get("impact_digest") or not item.get("view_id"):
            _fail("CONFIRMATION_REQUIRED", "请核对共享对象、修订和受影响的笔记并明确确认。")
    digest = _digest([item, confirm_share])
    # One service owns the DB guard. The inventory lock spans discovery and
    # reconciliation, the existing non-reentrant lock serializes grants/writes.
    with service._inventory_lock, service._write_lock:
        service._require_running()
        receipt, recovering = _prepare(service, idempotency_key, item, digest)
        if receipt["state"] != "PREPARED":
            return receipt
        return _apply(service, receipt["operation_id"], recovering)
