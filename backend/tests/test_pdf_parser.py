import json
import hashlib
import re
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfWriter

from noodlekb.errors import KnowledgeError
from noodlekb.parsing import mineru
from noodlekb.parsing.pdf import inspect_pdf, normalize_blocks, validate_artifact

FIXTURES = Path(__file__).resolve().parents[2] / "evals/fixtures/g0"
UPLOAD_URL = "https://mineru.oss-cn-shanghai.aliyuncs.com/api-upload/one?signature=upload-test"
RESULT_URL = "https://cdn-mineru.openxlab.org.cn/pdf/one.zip?signature=result-test"


def test_pdf_page_count_invalid_and_encrypted():
    assert inspect_pdf((FIXTURES / "source/reading-guide.pdf").read_bytes()) == 4
    with pytest.raises(KnowledgeError) as invalid:
        inspect_pdf((FIXTURES / "edge/broken.pdf").read_bytes())
    assert invalid.value.code == "PDF_INVALID"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.encrypt("test-only")
    encrypted = BytesIO()
    writer.write(encrypted)
    with pytest.raises(KnowledgeError) as denied:
        inspect_pdf(encrypted.getvalue())
    assert denied.value.code == "PDF_ENCRYPTED"


def test_normalize_headings_and_blocks_keeps_physical_pages():
    rows = [
        {"type": "text", "text": "First chapter", "text_level": 1, "page_idx": 0},
        {"type": "equation", "text": "$x^2$", "bbox": [7, 8, 9, 10], "page_idx": 1},
        {"type": "table", "table_caption": ["Measurements"], "table_body": "<table>1</table>", "page_idx": 2},
        {"type": "image", "image_caption": ["Diagram"], "page_idx": 2},
        {"type": "chart", "img_path": "images/chart.jpg", "bbox": [1, 2, 4, 6], "page_idx": 3},
    ]
    result = normalize_blocks(rows, 4, manifest_name="result/report_content_list.json",
                              members={"result/images/chart.jpg"})
    assert result["page_count"] == 4  # The source has a blank final page.
    assert [(block["page"], block["text"]) for block in result["blocks"]] == [
        (1, "First chapter"), (2, "$x^2$"), (3, "Measurements\n<table>1</table>"), (3, "Diagram")
    ]
    assert result["headings"] == [{"block_id": "p1-b1", "page": 1, "title": "First chapter", "level": 1}]
    assert "bbox" not in result["blocks"][1]  # Cloud coordinate basis is unverified.
    assert result["visuals"][-1] == {
        "visual_id": "p4-v5", "page": 4, "type": "chart", "caption": "",
        "archive_member": "result/images/chart.jpg", "bbox_candidate": [1, 2, 4, 6],
    }
    result["headings"][0]["page"] = 2
    with pytest.raises(KnowledgeError) as corrupt:
        validate_artifact(result, 4)
    assert corrupt.value.code == "PDF_PARSE_OUTPUT_INVALID"


@pytest.mark.parametrize("page", [None, True, -1, 4, "2"])
def test_no_guessed_or_out_of_range_page(page):
    with pytest.raises(KnowledgeError) as invalid:
        normalize_blocks([{"text": "Page is not known", "page_idx": page}], 4)
    assert invalid.value.code == "PDF_PAGE_LOCATION_MISSING"


def _archive(member="result/report_content_list.json"):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("result/report_content_list_v2.json", "[[]]")
        archive.writestr(member, '[{"type":"text","text":"Located at page three","page_idx":2}]')
    return buffer.getvalue()


def _envelope(data):
    return json.dumps({"code": 0, "data": data}).encode()


def _mock_connection(monkeypatch, responses, events):
    monkeypatch.setattr(mineru, "getproxies", lambda: {})
    responses = iter(responses)

    class Response(BytesIO):
        def __init__(self, status, body, headers=None):
            super().__init__(body)
            self.status = status
            self.headers = headers or {}
            self.length = self.headers.get("Content-Length")

        def getheader(self, name, default=None):
            return self.headers.get(name, default)

        def read1(self, size):
            body = super().read1(size)
            if self.length is not None:
                self.length -= len(body)
            return body

    class Connection:
        def __init__(self, host, *, timeout):
            self.host = host

        def connect(self):
            pass

        def request(self, method, path, *, body, headers):
            events.append((method, self.host, path, body, headers))

        def getresponse(self):
            reply = next(responses)
            return Response(*(reply(events[-1][-1]) if callable(reply) else reply))

        def close(self):
            pass

    monkeypatch.setattr(mineru.http.client, "HTTPSConnection", Connection)


def test_tunnel_keeps_target_host_and_does_not_send_on_connect_failure(monkeypatch):
    monkeypatch.setattr(mineru, "getproxies", lambda: {"https": "http://127.0.0.1:8050"})
    monkeypatch.setattr(mineru, "proxy_bypass", lambda host: False)
    conn = mineru._connection(mineru.API_HOST)
    assert (conn.host, conn.port, conn._tunnel_host) == ("127.0.0.1", 8050, "mineru.net")
    monkeypatch.setattr(mineru, "_connection", lambda host: conn)
    def timeout():
        raise TimeoutError
    monkeypatch.setattr(conn, "connect", timeout)
    monkeypatch.setattr(conn, "request", lambda *a, **kw: pytest.fail("unexpected send"))
    with pytest.raises(KnowledgeError) as error:
        mineru.MinerUParser("test").reserve("file.pdf", "job", lambda: None)
    assert error.value.code == "MINERU_CONNECT_FAILED"


def test_protocol_correlation_and_policy_at_each_network_operation(monkeypatch):
    events = []
    _mock_connection(monkeypatch, [
        (200, _envelope({"batch_id": "batch-one", "file_urls": [UPLOAD_URL]})),
        (200, b""),
        (200, _envelope({"batch_id": "batch-one", "extract_result": [
            {"data_id": "another", "state": "failed"},
            {"data_id": "job-one", "state": "done", "full_zip_url": RESULT_URL},
        ]})),
        (200, _archive()),
        (200, _archive()),
    ], events)
    parser = mineru.MinerUParser("test-secret")

    def policy():
        events.append("allowed")

    batch, upload = parser.reserve("local-name.pdf", "job-one", policy)
    parser.upload(upload, b"fixed-snapshot", policy)
    status = parser.poll(batch, "job-one", policy)
    assert status["state"] == "done"
    artifact = parser.download(status["result_url"], 4, policy)
    assert artifact["blocks"][0]["page"] == 3
    assert events[::2] == ["allowed"] * 5
    reserve, upload, poll, probe, download = events[1::2]
    assert reserve[:3] == ("POST", "mineru.net", "/api/v4/file-urls/batch")
    assert json.loads(reserve[3])["files"] == [{"name": "document.pdf", "data_id": "job-one", "is_ocr": False}]
    assert upload[0] == "PUT" and upload[3] == b"fixed-snapshot"
    assert poll[:3] == ("GET", "mineru.net", "/api/v4/extract-results/batch/batch-one")
    assert download[0] == "GET"
    assert probe[4]["Range"] == "bytes=-65536" and "Range" not in download[4]
    assert reserve[4]["Authorization"] == poll[4]["Authorization"] == "Bearer test-secret"
    assert "Authorization" not in upload[4] and "Authorization" not in download[4]


def test_policy_rejection_and_redirect_do_not_send_followup_requests(monkeypatch):
    events = []
    _mock_connection(monkeypatch, [(302, b"")], events)
    parser = mineru.MinerUParser("test-secret")

    def deny():
        raise KnowledgeError("OUTBOUND_DENIED", "Denied", 403)

    for action, args in (
        (parser.reserve, ("example.pdf", "job-one")),
        (parser.upload, (UPLOAD_URL, b"snapshot")),
        (parser.poll, ("batch-one", "job-one")),
        (parser.download, (RESULT_URL, 4)),
    ):
        with pytest.raises(KnowledgeError) as denied:
            action(*args, deny)
        assert denied.value.code == "OUTBOUND_DENIED"
    assert events == []

    with pytest.raises(KnowledgeError) as invalid:
        parser.upload("https://elsewhere.invalid/path?secret=value", b"snapshot", lambda: None)
    assert invalid.value.code == "MINERU_PROTOCOL"
    assert events == []

    with pytest.raises(KnowledgeError) as redirect:
        parser.download(RESULT_URL, 4, lambda: None)
    assert redirect.value.code == "MINERU_PROTOCOL"
    assert len(events) == 1
    assert "signature" not in str(redirect.value)


@pytest.mark.parametrize(("member", "code"), [
    ("../content_list.json", "MINERU_ARCHIVE_INVALID"),
    ("result/report_content_list.json", "MINERU_RESULT_LIMIT"),
])
def test_archive_safety(monkeypatch, member, code):
    events = []
    _mock_connection(monkeypatch, [(200, b""), (200, _archive(member))], events)
    if code == "MINERU_RESULT_LIMIT":
        monkeypatch.setattr(mineru, "MAX_CONTENT_LIST_BYTES", 8)
    with pytest.raises(KnowledgeError) as invalid:
        mineru.MinerUParser("test-secret").download(RESULT_URL, 4, lambda: None)
    assert invalid.value.code == code


def test_range_reads_manifest_without_reading_unrelated_members(monkeypatch):
    monkeypatch.setattr(mineru, "MAX_ARCHIVE_BYTES", 100_000)
    buffer = BytesIO()
    raw = b'[{"type":"text","text":"Indexed","page_idx":0}]'
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("report_content_list.json", raw)
        archive.writestr("images/unused.png", b"x" * 200_000)
    data, events, sizes = buffer.getvalue(), [], []
    assert len(data) > mineru.MAX_ARCHIVE_BYTES

    def ranged(headers):
        limit = re.fullmatch(r"bytes=(\d*)-(\d+)", headers["Range"])
        start = int(limit[1]) if limit[1] else max(0, len(data) - int(limit[2]))
        end = int(limit[2]) if limit[1] else len(data) - 1
        sizes.append(end + 1 - start)
        assert "Authorization" not in headers
        assert headers.get("If-Match") == (None if len(sizes) == 1 else '"fixed"')
        return 206, data[start:end + 1], {"Content-Range": f"bytes {start}-{end}/{len(data)}", "ETag": '"fixed"'}

    _mock_connection(monkeypatch, [ranged] * 8, events)
    artifact = mineru.MinerUParser("test").download(RESULT_URL, 1, lambda: None)
    assert artifact["provider_manifest"] == {"raw_json": raw.decode(), "sha256": hashlib.sha256(raw).hexdigest()}
    assert len(sizes) > 1 and sum(sizes) < len(data) // 2


def test_short_range_is_retryable_without_falling_back(monkeypatch):
    events = []
    _mock_connection(monkeypatch, [
        (206, b"", {"Content-Range": "bytes 134464-199999/200000", "ETag": '"new"'}),
    ], events)
    with pytest.raises(KnowledgeError) as error:
        mineru.MinerUParser("test").download(RESULT_URL, 4, lambda: None)
    assert error.value.code == "MINERU_NETWORK" and len(events) == 1


def test_truncated_full_fallback_is_a_retryable_transport_error(monkeypatch):
    events = []
    _mock_connection(monkeypatch, [(200, b""), (200, b"partial", {"Content-Length": 100})], events)
    with pytest.raises(KnowledgeError) as error:
        mineru.MinerUParser("test").download(RESULT_URL, 4, lambda: None)
    assert error.value.code == "MINERU_NETWORK" and len(events) == 2


def test_batch_crops_do_not_spend_range_budget_on_small_zip_headers(monkeypatch):
    raw = b'[{"type":"text","text":"Indexed","page_idx":0}]'
    expected = {f"images/{i:02d}.png": bytes([i]) * 10_000 for i in range(11)}
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("report_content_list.json", raw)
        for name, crop in expected.items():
            archive.writestr(name, crop)
        archive.writestr("padding", b"x" * 70_000)
    data, events = buffer.getvalue(), []

    def ranged(headers):
        match = re.fullmatch(r"bytes=(\d*)-(\d+)", headers["Range"])
        start = int(match[1]) if match[1] else max(0, len(data) - int(match[2]))
        end = int(match[2]) if match[1] else len(data) - 1
        assert headers.get("If-Match") == ('"pinned"' if match[1] else None)
        return 206, data[start:end + 1], {
            "Content-Range": f"bytes {start}-{end}/{len(data)}", "ETag": '"pinned"'
        }

    _mock_connection(monkeypatch, [ranged] * 2, events)
    actual = mineru.MinerUParser("test").download_images(
        RESULT_URL, expected, hashlib.sha256(raw).hexdigest(), lambda: None
    )
    assert actual == expected
    assert len(events) == 2
