"""Bounded note paths and Windows file handles held through publication.

The service lock serializes its own callers. On Windows, a share-mode-zero
handle also denies other ordinary file opens until the caller finishes its DB
commit. This is not a sandbox against a malicious local process changing the
directory tree. Other platforms must keep edit candidates without overwriting.
"""

import hashlib
import os
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
import stat

from .errors import KnowledgeError
from .file_lifecycle import file_identity as _filesystem_identity


_WINDOWS = os.name == "nt"
_DEVICE_NAMES = {"con", "prn", "aux", "nul", "conin$", "conout$"} | {
    prefix + number for prefix in ("com", "lpt") for number in "123456789¹²³"
}


def _path_error():
    return KnowledgeError("PATH_OUT_OF_SCOPE", "笔记只允许使用受管 notes 目录内的普通 Markdown 路径。", 403)


def _io_error(error):
    code = getattr(error, "winerror", None)
    if isinstance(error, FileExistsError) or code in {80, 183}:
        return KnowledgeError("TARGET_EXISTS", "笔记目标已存在，未覆盖。", 409)
    if isinstance(error, FileNotFoundError) or code in {2, 3}:
        return KnowledgeError("NOTE_FILE_NOT_FOUND", "找不到笔记文件。", 404)
    if code in {32, 33}:
        return KnowledgeError("NOTE_FILE_BUSY", "笔记文件正在被使用，请释放文件后重试。", 409)
    return KnowledgeError("NOTE_FILE_IO_ERROR", "无法安全访问笔记文件，原始错误详情未公开。", 409)


def normalize_note_path(service, relative_path) -> str:
    """Return a canonical notes/.../*.md path without creating directories."""
    from .service import INTERNAL_PARTS, check_unlinked_path

    if not isinstance(relative_path, str) or not relative_path or len(relative_path) > 4096:
        raise _path_error()
    requested = PureWindowsPath(relative_path)
    parts = relative_path.replace("\\", "/").split("/")
    if requested.anchor or len(parts) < 2 or parts[0].casefold() != "notes":
        raise _path_error()
    for part in parts:
        if (not part or part in {".", ".."} or part.endswith((".", " "))
                or any(ord(char) < 32 or ord(char) == 127 or char in '<>:"|?*' for char in part)
                or part.casefold() in INTERNAL_PARTS
                or part.split(".", 1)[0].casefold() in _DEVICE_NAMES):
            raise _path_error()
    if Path(parts[-1]).suffix.casefold() != ".md":
        raise _path_error()
    canonical = "/".join(("notes", *parts[1:]))
    root, relative = Path(service.knowledge_root), Path(canonical)
    try:
        check_unlinked_path(root, relative)
        target = (root / relative).resolve()
        if (not root.is_dir() or not target.is_relative_to(root)
                or target.is_relative_to(Path(service.data_root).resolve())):
            raise _path_error()
        current = root
        for index, part in enumerate(relative.parts):
            current /= part
            try:
                info = current.lstat()
            except FileNotFoundError:
                break
            expected = stat.S_ISREG if index == len(relative.parts) - 1 else stat.S_ISDIR
            if not expected(info.st_mode):
                raise KnowledgeError("NOTE_FILE_UNSAFE", "笔记路径包含非普通文件或目录。", 409)
    except (OSError, RuntimeError) as error:
        raise _io_error(error) from None
    return canonical


def _target(service, relative_path, *, create_parents=False):
    canonical = normalize_note_path(service, relative_path)
    target = Path(service.knowledge_root) / canonical
    if create_parents:
        current = Path(service.knowledge_root)
        try:
            for part in Path(canonical).parts[:-1]:
                current /= part
                current.mkdir(exist_ok=True)
                # Check each newly created/existing component, including junctions.
                normalize_note_path(service, canonical)
        except OSError as error:
            raise _io_error(error) from None
    return target


def identity_of(stream) -> str:
    """Use the G1 single-link file identity; unknown ownership is not accepted."""
    try:
        info = os.fstat(stream.fileno())
    except OSError as error:
        raise _io_error(error) from None
    identity = _filesystem_identity(info)
    if (not stat.S_ISREG(info.st_mode) or identity is None
            or getattr(info, "st_file_attributes", 0) & 0x400):
        raise KnowledgeError("NOTE_FILE_UNSAFE", "笔记目标不是可确认身份的普通文件。", 409)
    return identity


def _windows_stream(target, *, create, writable, for_rename=False):
    import ctypes
    from ctypes import wintypes
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel.CreateFileW
    create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create_file.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL
    access = 0x80000000 | (0x40000000 if writable else 0)  # GENERIC_READ/WRITE
    if for_rename:
        access |= 0x00010000  # DELETE is required to rename the opened file.
    handle = create_file(str(target), access, 0, None, 1 if create else 3,
                         0x80 | 0x00200000, None)  # NORMAL | OPEN_REPARSE_POINT
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, (os.O_RDWR if writable else os.O_RDONLY) | os.O_BINARY)
    except BaseException:
        close_handle(handle)
        raise
    try:
        return os.fdopen(descriptor, "r+b" if writable else "rb")
    except BaseException:
        os.close(descriptor)
        raise


def require_note_edit_supported():
    if not _WINDOWS:
        raise KnowledgeError("NOTE_EDIT_UNSUPPORTED", "当前平台尚不支持受保护的笔记覆盖，请保留候选。", 409)


@contextmanager
def exclusive_note_file(service, relative_path, *, create=False):
    """Yield one binary handle; Windows exclusivity lasts until context exit."""
    if not create:
        require_note_edit_supported()
    target = _target(service, relative_path, create_parents=create)
    try:
        stream = _windows_stream(target, create=create, writable=True) if _WINDOWS else target.open("x+b")
    except OSError as error:
        raise _io_error(error) from None
    try:
        identity_of(stream)
        yield stream
    finally:
        stream.close()


def inspect_note_file(service, relative_path):
    """Read an existing note without creating directories or disclosing its body."""
    target = _target(service, relative_path)
    try:
        stream = _windows_stream(target, create=False, writable=False) if _WINDOWS else target.open("rb")
    except FileNotFoundError:
        return None
    except OSError as error:
        if getattr(error, "winerror", None) in {2, 3}:
            return None
        raise _io_error(error) from None
    with stream:
        identity = identity_of(stream)
        try:
            before = os.fstat(stream.fileno())
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            after = os.fstat(stream.fileno())
        except OSError as error:
            raise _io_error(error) from None
        if (identity_of(stream) != identity or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns):
            raise KnowledgeError("NOTE_FILE_CHANGED", "笔记文件在读取时发生变化，请重新核对。", 409)
        return {"identity": identity, "content_sha256": digest, "byte_size": after.st_size}


def write_note_bytes(stream, data):
    """Write the prepared bytes through the already protected, owned handle."""
    if not isinstance(data, bytes):
        raise KnowledgeError("INVALID_NOTE_CONTENT", "笔记写入内容必须是已校验的字节。", 422)
    try:
        stream.seek(0)
        stream.write(data)
        stream.truncate()
        stream.flush()
        os.fsync(stream.fileno())
    except OSError as error:
        raise _io_error(error) from None
