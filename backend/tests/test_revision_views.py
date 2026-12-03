import hashlib
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from noodlekb.errors import KnowledgeError
from noodlekb.models import EvidenceAnchor, ParsedView
from noodlekb.service import FileService


LEGACY_PROFILE = hashlib.sha256(b"markdown-atx-v1;utf8-sig;fenced-code;one-based-lines").hexdigest()


def _legacy_view(engine, saved):
    """Seed a previously saved parser result without overwriting its source revision."""
    with Session(engine) as session, session.begin():
        view = session.get(ParsedView, saved["view_id"])
        view.parse_profile_hash = LEGACY_PROFILE
        view.title = "Legacy title"
        view.headings = [{"level": 1, "title": "Legacy title", "line_start": 1,
                          "line_end": 4, "section_path": ["Legacy title"]}]


def test_explicit_empty_revision_does_not_fall_back_to_current(database, roots):
    knowledge, data = roots
    (knowledge / "guide.md").write_text("# Guide\n", encoding="utf-8", newline="\n")
    service = FileService(database, knowledge, data)
    service.start()
    try:
        saved = service.sync_markdown("guide.md")
        with pytest.raises(KnowledgeError) as error:
            service.read_revision(saved["file_id"], revision_id="")
        assert error.value.code == "REVISION_NOT_FOUND" and error.value.status == 404
    finally:
        service.stop()


def test_reparse_uses_current_view_without_changing_explicit_old_view(database, roots):
    knowledge, data = roots
    original = "# Guide\n\n## One\nBody.\n"
    (knowledge / "guide.md").write_text(original, encoding="utf-8", newline="\n")
    service = FileService(database, knowledge, data)
    service.start()
    try:
        old = service.sync_markdown("guide.md")
        _legacy_view(database, old)
        new = service.sync_markdown("guide.md")
        assert not new["changed"] and new["revision_id"] == old["revision_id"]
        assert new["view_id"] != old["view_id"]
        current = service.read_revision(old["file_id"], old["revision_id"])
        assert current["view_id"] == new["view_id"]
        assert [row["title"] for row in current["headings"]] == ["Guide", "One"]
        pinned = service.read_revision(old["file_id"], view_id=old["view_id"])
        assert pinned["view_id"] == old["view_id"] and pinned["text"] == original
        assert pinned["headings"][0]["title"] == "Legacy title"
        with Session(database) as session:
            anchors = list(session.scalars(select(EvidenceAnchor).where(
                EvidenceAnchor.view_id == new["view_id"])))
            assert {tuple(row.locator["section_path"]) for row in anchors} == {("Guide",), ("Guide", "One")}
            section = next(row for row in anchors if row.locator["section_path"] == ["Guide", "One"])
            assert section.revision_id == old["revision_id"]
            assert section.locator["line_start"] == 3 and section.locator["line_end"] == 4
    finally:
        service.stop()


def test_view_selects_historical_revision_and_rejects_other_scope(database, roots):
    knowledge, data = roots
    path = knowledge / "guide.md"
    path.write_text("# Before\n", encoding="utf-8", newline="\n")
    service = FileService(database, knowledge, data)
    service.start()
    try:
        old = service.sync_markdown("guide.md")
        path.write_text("# After\n", encoding="utf-8", newline="\n")
        current = service.sync_markdown("guide.md")
        (knowledge / "copy.md").write_text("# Copy\n", encoding="utf-8", newline="\n")
        copy = service.sync_markdown("copy.md")
        pinned = service.read_revision(old["file_id"], view_id=old["view_id"])
        assert pinned["revision_id"] == old["revision_id"] and pinned["text"] == "# Before\n"
        assert service.read_revision(old["file_id"])["revision_id"] == current["revision_id"]
        for options in ({"view_id": copy["view_id"]},
                        {"revision_id": current["revision_id"], "view_id": old["view_id"]},
                        {"view_id": ""}, {"view_id": str(uuid4())}):
            with pytest.raises(KnowledgeError) as error:
                service.read_revision(old["file_id"], **options)
            assert error.value.code == "VIEW_NOT_FOUND" and error.value.status == 404
        with pytest.raises(KnowledgeError) as error:
            service.read_revision(old["file_id"], revision_id=copy["revision_id"])
        assert error.value.code == "REVISION_NOT_FOUND"
    finally:
        service.stop()


def test_single_legacy_view_can_be_read_but_multiple_unknown_views_are_ambiguous(database, roots):
    knowledge, data = roots
    (knowledge / "guide.md").write_text("# Guide\n", encoding="utf-8", newline="\n")
    service = FileService(database, knowledge, data)
    service.start()
    try:
        saved = service.sync_markdown("guide.md")
        _legacy_view(database, saved)
        assert service.read_revision(saved["file_id"])["view_id"] == saved["view_id"]
        with Session(database) as session, session.begin():
            session.add(ParsedView(view_id=str(uuid4()), revision_id=saved["revision_id"],
                                   parse_profile_hash="f" * 64, title="Another legacy parser",
                                   headings=[], status="PARSED"))
        with pytest.raises(KnowledgeError) as error:
            service.read_revision(saved["file_id"])
        assert error.value.code == "VIEW_AMBIGUOUS" and error.value.status == 409
        assert service.read_revision(saved["file_id"], view_id=saved["view_id"])["view_id"] == saved["view_id"]
    finally:
        service.stop()
