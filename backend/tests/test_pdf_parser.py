import json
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
    ]
    result = normalize_blocks(rows, 4)
    assert result["page_count"] == 4  # The source has a blank final page.
    assert [(block["page"], block["text"]) for block in result["blocks"]] == [
        (1, "First chapter"), (2, "$x^2$"), (3, "Measurements\n<table>1</table>"), (3, "Diagram")
    ]
    assert result["headings"] == [{"block_id": "p1-b1", "page": 1, "title": "First chapter", "level": 1}]
    assert "bbox" not in result["blocks"][1]  # Cloud coordinate basis is unverified.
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
    responses = iter(responses)

    class Response(BytesIO):
        def __init__(self, status, body):
            super().__init__(body)
            self.status = status

    class Connection:
        def __init__(self, host, *, timeout):
            self.host = host

        def request(self, method, path, *, body, headers):
            events.append((method, self.host, path, body, headers))

        def getresponse(self):
            return Response(*next(responses))

        def close(self):
            pass

    monkeypatch.setattr(mineru.http.client, "HTTPSConnection", Connection)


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
    assert events[::2] == ["allowed"] * 4
    reserve, upload, poll, download = events[1::2]
    assert reserve[:3] == ("POST", "mineru.net", "/api/v4/file-urls/batch")
    assert json.loads(reserve[3])["files"] == [{"name": "document.pdf", "data_id": "job-one", "is_ocr": False}]
    assert upload[0] == "PUT" and upload[3] == b"fixed-snapshot"
    assert poll[:3] == ("GET", "mineru.net", "/api/v4/extract-results/batch/batch-one")
    assert download[0] == "GET"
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
    _mock_connection(monkeypatch, [(200, _archive(member))], events)
    if code == "MINERU_RESULT_LIMIT":
        monkeypatch.setattr(mineru, "MAX_CONTENT_LIST_BYTES", 8)
    with pytest.raises(KnowledgeError) as invalid:
        mineru.MinerUParser("test-secret").download(RESULT_URL, 4, lambda: None)
    assert invalid.value.code == code
