"""Single-file adapter for the MinerU v4 Precision API."""

import http.client
import json
import re
import time
import zipfile
import zlib
from collections.abc import Callable
from io import BytesIO
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from ..errors import KnowledgeError
from .pdf import normalize_blocks

API_HOST = "mineru.net"
UPLOAD_HOSTS = {"mineru.oss-cn-shanghai.aliyuncs.com"}
RESULT_HOSTS = {*UPLOAD_HOSTS, "cdn-mineru.openxlab.org.cn"}
MAX_JSON_BYTES = 1024 * 1024
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_CONTENT_LIST_BYTES = 16 * 1024 * 1024
SOCKET_TIMEOUT = 20
BODY_DEADLINE = 60
PENDING_STATES = {"waiting-file", "pending", "running", "converting"}

MINERU_PROFILE = {
    "provider": "mineru.net",
    "api_version": "v4",
    "provider_build": "unknown",
    "input": "pdf",
    "artifact_version": "content-list-v1-to-noodlekb-pdf-v1",
    "request": {"model_version": "vlm", "language": "ch", "enable_formula": True, "enable_table": True},
    "is_ocr": False,
}


def _protocol() -> KnowledgeError:
    return KnowledgeError("MINERU_PROTOCOL", "MinerU 返回了不受支持或不完整的响应。", 502)


def _json(raw: bytes):
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise _protocol() from None


def _signed_target(url: str, hosts: set[str]) -> tuple[str, str]:
    if not isinstance(url, str) or any(ord(char) <= 32 or ord(char) >= 127 for char in url):
        raise _protocol()
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https" or parsed.hostname not in hosts
            or parsed.username is not None or parsed.password is not None
            or parsed.port not in (None, 443) or parsed.fragment
            or not parsed.path.startswith("/") or parsed.path.startswith("//")
        ):
            raise _protocol()
    except ValueError:
        raise _protocol() from None
    return parsed.hostname, parsed.path + ("?" + parsed.query if parsed.query else "")


def _request(
    method: str, host: str, path: str, policy: Callable[[], None], *, limit: int,
    headers: dict | None = None, body: bytes | None = None,
) -> bytes:
    # No redirect handler or request logging is installed. Signed URLs and provider
    # error bodies must not appear in job state or exception details.
    policy()
    connection = http.client.HTTPSConnection(host, timeout=SOCKET_TIMEOUT)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            if response.status == 401 and host == API_HOST:
                raise KnowledgeError("MINERU_AUTH_FAILED", "MinerU 未接受当前凭证。", 502)
            if 400 <= response.status < 500 and response.status != 408:
                raise KnowledgeError("MINERU_REJECTED", f"MinerU 拒绝请求（HTTP {response.status}）。", 502)
            if 300 <= response.status < 400:
                raise _protocol()
            raise _transport_error(method)
        if not limit:
            return b""
        deadline = time.monotonic() + BODY_DEADLINE
        data = bytearray()
        while len(data) <= limit:
            if time.monotonic() >= deadline:
                raise _transport_error(method)
            part = response.read1(min(64 * 1024, limit + 1 - len(data)))
            if not part:
                return bytes(data)
            data.extend(part)
        raise KnowledgeError("MINERU_RESULT_LIMIT", "MinerU 响应超过本步读取上限。", 502)
    except (OSError, http.client.HTTPException):
        raise _transport_error(method) from None
    except (ValueError, UnicodeError):
        raise _protocol() from None
    finally:
        connection.close()


def _transport_error(method: str) -> KnowledgeError:
    if method in {"POST", "PUT"}:
        return KnowledgeError("MINERU_REQUEST_UNCERTAIN", "无法确认 MinerU 是否收到提交或上传。", 502)
    return KnowledgeError("MINERU_NETWORK", "无法完成 MinerU 请求。", 502)


def _content_list(archive_data: bytes):
    try:
        with zipfile.ZipFile(BytesIO(archive_data)) as archive:
            candidates = []
            for member in archive.infolist():
                path = PurePosixPath(member.filename)
                if path.is_absolute() or PureWindowsPath(member.filename).drive or ".." in path.parts or "\\" in member.filename:
                    raise ValueError("invalid archive path")
                if path.name == "content_list.json" or path.name.endswith("_content_list.json"):
                    candidates.append(member)
            if len(candidates) != 1:
                raise ValueError("expected one Content List V1")
            member = candidates[0]
            if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ValueError("unsupported archive compression")
            if member.file_size > MAX_CONTENT_LIST_BYTES:
                raise KnowledgeError("MINERU_RESULT_LIMIT", "MinerU 内容清单超过读取上限。", 502)
            with archive.open(member) as stream:
                content = stream.read(MAX_CONTENT_LIST_BYTES + 1)
            if len(content) > MAX_CONTENT_LIST_BYTES:
                raise KnowledgeError("MINERU_RESULT_LIMIT", "MinerU 内容清单超过读取上限。", 502)
            return _json(content)
    except (ValueError, RuntimeError, NotImplementedError, OSError, zipfile.BadZipFile, zlib.error):
        raise KnowledgeError("MINERU_ARCHIVE_INVALID", "MinerU 压缩包缺少可读取的内容清单。", 502) from None


class MinerUParser:
    def __init__(self, token: str):
        self._token = token

    def _api(self, method, path, policy, body=None) -> dict:
        if not self._token:
            raise KnowledgeError("MINERU_NOT_CONFIGURED", "请先配置 MinerU 凭证。", 503)
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        raw = _request(method, API_HOST, path, policy, limit=MAX_JSON_BYTES,
                       headers=headers, body=json.dumps(body).encode() if body is not None else None)
        payload = _json(raw)
        if not isinstance(payload, dict) or type(payload.get("code")) is not int:
            raise _protocol()
        if payload["code"] != 0:
            raise KnowledgeError("MINERU_REJECTED", "MinerU 拒绝了请求，请检查凭证或服务额度。", 502)
        if not isinstance(payload.get("data"), dict):
            raise _protocol()
        return payload["data"]

    def reserve(self, filename: str, job_id: str, policy: Callable[[], None]) -> tuple[str, str]:
        # A synthetic name keeps local filenames out of the reservation request.
        del filename
        body = {
            **MINERU_PROFILE["request"],
            "files": [{"name": "document.pdf", "data_id": job_id, "is_ocr": MINERU_PROFILE["is_ocr"]}],
        }
        data = self._api("POST", "/api/v4/file-urls/batch", policy, body)
        batch_id, urls = data.get("batch_id"), data.get("file_urls")
        if not isinstance(batch_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", batch_id):
            raise _protocol()
        if not isinstance(urls, list) or len(urls) != 1:
            raise _protocol()
        _signed_target(urls[0], UPLOAD_HOSTS)
        return batch_id, urls[0]

    def upload(self, upload_url: str, source: bytes, policy: Callable[[], None]) -> None:
        host, path = _signed_target(upload_url, UPLOAD_HOSTS)
        _request("PUT", host, path, policy, limit=0, body=source)

    def poll(self, batch_id: str, job_id: str, policy: Callable[[], None]) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", batch_id):
            raise _protocol()
        data = self._api("GET", f"/api/v4/extract-results/batch/{batch_id}", policy)
        results = data.get("extract_result")
        if data.get("batch_id") != batch_id or not isinstance(results, list):
            raise _protocol()
        # A reserved batch can initially have no result while the service registers the file.
        if not results:
            return {"state": "pending", "remote_state": "waiting-file"}
        matches = [item for item in results if isinstance(item, dict) and item.get("data_id") == job_id]
        if len(matches) != 1:
            raise _protocol()
        result = matches[0]
        state = result.get("state")
        if not isinstance(state, str):
            raise _protocol()
        if state in PENDING_STATES:
            return {"state": "pending", "remote_state": state}
        if state == "failed":
            return {"state": "failed", "remote_state": state}
        if state == "done":
            url = result.get("full_zip_url")
            _signed_target(url, RESULT_HOSTS)
            return {"state": "done", "remote_state": state, "result_url": url}
        raise _protocol()

    def download(self, result_url: str, page_count: int, policy: Callable[[], None]) -> dict:
        host, path = _signed_target(result_url, RESULT_HOSTS)
        raw = _request("GET", host, path, policy, limit=MAX_ARCHIVE_BYTES)
        return normalize_blocks(_content_list(raw), page_count)
