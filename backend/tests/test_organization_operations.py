"""Real temporary PostgreSQL library; no external models or application library."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from threading import Event

import pytest

from noodlekb import organization_operations as operations
from noodlekb.access import AccessService, Actor, OWNER
from noodlekb.errors import KnowledgeError
from noodlekb.folder_sync import sync_folder
from noodlekb.indexing import index_documents
from noodlekb.notes import NoteService
from noodlekb.organization_plan import current_rule_digest
from noodlekb.service import FileService
from test_lexical_search import search
from test_notes import note_request

PDF = Path(__file__).resolve().parents[2] / "evals/fixtures/g0/source/reading-guide.pdf"
windows = pytest.mark.skipif(os.name != "nt", reason="Handle-based, no-replace rename requires Windows.")


@pytest.fixture
def library(database, roots):
    root, data = roots
    for folder in ("00_inbox", "sources/courses", "sources/papers"):
        (root / folder).mkdir(parents=True)
    service = FileService(database, root, data)
    service.start()
    try:
        yield service
    finally:
        service.close()


def prepare(service, name="课程-03.md", client=None):
    old = f"00_inbox/{name}"
    new = f"sources/courses/{name}"
    source = service.knowledge_root / old
    if name.endswith(".pdf"):
        source.write_bytes(PDF.read_bytes())
        doc = service.sync_pdf(old)
    else:
        source.write_bytes(b"# SVM\nRetained identity\nThird line\n")
        doc = service.sync_markdown(old)
    ref = {k: doc[k] for k in ("file_id", "revision_id", "view_id")}
    identity = operations.check_move(service, doc["file_id"], doc["revision_id"], old, new)
    return dict(**ref, from_path=old, to_path=new, fs_identity=identity, rule_digest=current_rule_digest(service),
                share_client_id=client, **operations.share_impact(service, **ref, share_client_id=client))


def move(service, plan, key="archive", confirmed=False):
    return operations.execute_move(service, OWNER, plan, idempotency_key=key, confirm_share=confirmed)


def destination(service, plan, folder, *, create=False):
    identity = operations.category_identity(service, folder, create_folder=create)
    target = folder + "/" + Path(plan["from_path"]).name
    assert operations.check_move(service, plan["file_id"], plan["revision_id"], plan["from_path"], target,
                                 create_folder=create, target_identity=identity) == plan["fs_identity"]
    return dict(plan, to_path=target, create_folder=create, target_identity=identity)


@windows
def test_dynamic_category_creation_is_only_on_execution_and_reusable(library):
    folder = "sources/courses/机器学习"
    one = destination(library, prepare(library, "week 1.md"), folder, create=True)
    two = destination(library, prepare(library, "week 2.md"), folder, create=True)
    assert not (library.knowledge_root / folder).exists()
    result = move(library, one)
    assert result["state"] == "COMPLETED"
    assert move(library, two, "second")["state"] == "COMPLETED"
    assert move(library, one) == result
    assert {item["relative_path"] for item in library.list_files()} == {one["to_path"], two["to_path"]}
    nested = folder + "/深度学习"
    (library.knowledge_root / nested).mkdir()
    last = destination(library, prepare(library, "week 3.md"), nested)
    assert move(library, last, "third")["state"] == "COMPLETED"
    assert (library.knowledge_root / last["to_path"]).is_file()


def test_only_a_safe_direct_child_can_be_proposed(library):
    plan = prepare(library)
    for folder in ("", "sources", "00_inbox/保留", "sources/Notes", "sources/a/notes/b", "sources/注释/.secret",
                   "sources/build/node_modules", "sources/a//b", "sources/../outside", "sources/a/b/c/d",
                   "sources/AUX.txt", "sources/自动.", "sources/自动 ", "sources/a:b", r"sources/课程\下级",
                   "sources/missing/unplanned"):
        with pytest.raises(KnowledgeError):
            destination(library, plan, folder, create=True)
    with pytest.raises(KnowledgeError):
        destination(library, plan, "sources/absent")
    unbound = dict(plan, to_path="sources/absent/课程-03.md", create_folder=True)
    assert move(library, unbound)["error_code"] == "ORGANIZATION_PATH_UNSAFE"
    assert not (library.knowledge_root / "sources/absent").exists()
    assert not (library.knowledge_root / "sources/missing").exists()
    assert (library.knowledge_root / plan["from_path"]).is_file()


@windows
@pytest.mark.parametrize("existing", [False, True])
def test_category_or_parent_replaced_after_preview(library, existing):
    parent = library.knowledge_root / "sources/courses"
    folder = "sources/courses" if existing else "sources/courses/计算机视觉"
    plan = destination(library, prepare(library), folder, create=not existing)
    parent.rename(parent.with_name("saved"))
    parent.mkdir()
    assert move(library, plan)["error_code"] == "ORGANIZATION_DIRECTORY_CHANGED"
    assert (library.knowledge_root / plan["from_path"]).exists()
    assert not list(parent.iterdir())


@windows
def test_planned_child_replaced_with_junction_or_mismatched_case(library, tmp_path):
    from test_folder_sync import _junction
    folder = "sources/courses/NLP"
    plan = destination(library, prepare(library), folder, create=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    target = library.knowledge_root / folder
    _junction(target, outside)
    try:
        assert move(library, plan)["error_code"] == "ORGANIZATION_PATH_UNSAFE"
        assert not list(outside.iterdir())
    finally:
        target.rmdir()
    target.with_name("nlp").mkdir()
    assert move(library, plan, "different-case")["state"] == "CONFLICT"
    assert (library.knowledge_root / plan["from_path"]).exists()


@windows
def test_new_category_not_created_on_content_change_or_failed_permission(library):
    folder = "sources/科学计算"
    one = destination(library, prepare(library), folder, create=True)
    source = library.knowledge_root / one["from_path"]
    original = source.read_bytes()
    source.write_bytes(original.replace(b"SVM", b"XYZ"))
    assert move(library, one)["state"] == "CONFLICT"
    assert not (library.knowledge_root / folder).exists()
    source.write_bytes(original)
    access = AccessService(library, "test-owner")
    access.create_client("other")
    access.set_grant("other", one["file_id"], one["revision_id"], one["view_id"], True)
    assert move(library, one, "after-grant")["error_code"] == "ORGANIZATION_PERMISSIONS_CHANGED"
    assert not (library.knowledge_root / folder).exists()


@windows
@pytest.mark.parametrize("checkpoint", ["_apply", "_rename", "_publish"])
def test_recover_one_planned_directory_around_mkdir(library, monkeypatch, checkpoint):
    plan = destination(library, prepare(library), "sources/数据结构", create=True)

    def stop(*args):
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(operations, checkpoint, stop)
        with pytest.raises(RuntimeError, match="interrupted"):
            move(library, plan)
    library.stop()
    library.start()
    target = library.knowledge_root / plan["to_path"]
    assert target.parent.is_dir() == (checkpoint != "_apply")
    assert target.exists() == (checkpoint == "_publish")
    receipt = move(library, plan)
    assert receipt["state"] == "COMPLETED"
    assert target.exists() and not (library.knowledge_root / plan["from_path"]).exists()


@windows
def test_pinned_history_index_identity_and_replay(library):
    plan = prepare(library)
    index_documents(library)
    before = search(library, "SVM")["matches"]
    original = library.knowledge_root / plan["from_path"]
    target = library.knowledge_root / plan["to_path"]
    data = original.read_bytes()
    receipt = move(library, plan)
    assert receipt["state"] == "COMPLETED", receipt
    assert not original.exists() and target.read_bytes() == data
    assert move(library, plan) == receipt
    assert operations.get_operations(library, OWNER, ["other", "archive"]) == {"archive": receipt}
    other = {**plan, "to_path": "sources/papers/" + original.name}
    with pytest.raises(KnowledgeError) as exc:
        move(library, other)
    assert exc.value.code == "IDEMPOTENCY_CONFLICT"
    assert not search(library, "SVM", prefix="00_inbox")["matches"]
    after = search(library, "SVM", prefix="sources/courses")["matches"]
    assert [m["chunk_id"] for m in after] == [m["chunk_id"] for m in before] != []
    assert library.read_revision(plan["file_id"], plan["revision_id"], view_id=plan["view_id"])["text"].encode() == data
    result = sync_folder(library)
    assert not result["moves"] and not result["withdrawn"]
    assert result["files"][0]["file_id"] == plan["file_id"]


@windows
def test_unparsed_pdf_stays_unparsed(library):
    plan = prepare(library, "课程-03.pdf")
    assert plan["view_id"] is None
    assert move(library, plan)["state"] == "COMPLETED"
    assert (library.knowledge_root / plan["to_path"]).read_bytes() == PDF.read_bytes()
    result = sync_folder(library)
    assert result["files"][0]["view_id"] is None
    assert result["files"][0]["revision_id"] == plan["revision_id"]


@windows
def test_share_impact_and_revocation(library):
    access = AccessService(library, "test-owner")
    for client in ("approved", "outside"):
        access.create_client(client)
    plan = prepare(library, client="approved")
    with pytest.raises(KnowledgeError) as missing:
        move(library, plan)
    assert missing.value.code == "ORGANIZATION_CONFIRMATION_REQUIRED"
    for call in (lambda: operations.get_operation(library, Actor("approved"), "archive"),
                 lambda: operations.execute_move(library, Actor("approved"), plan, idempotency_key="archive",
                                                 confirm_share=True)):
        with pytest.raises(KnowledgeError) as exc:
            call()
        assert exc.value.status == 403
    notes = NoteService(library)
    first = notes.create_note(**note_request(plan))
    assert move(library, plan, confirmed=True)["error_code"] == "ORGANIZATION_PERMISSIONS_CHANGED"
    assert (library.knowledge_root / plan["from_path"]).exists()
    ref = tuple(plan[k] for k in ("file_id", "revision_id", "view_id"))
    plan.update(operations.share_impact(library, *ref, "approved"))
    assert plan["affected_notes"] == [{"note_id": first["note_id"], "revision_id": first["revision_id"],
                                       "title": "Soft margin"}]
    access.set_enabled("approved", False)
    access.set_enabled("approved", True)
    assert move(library, plan, "revoked", True)["error_code"] == "ORGANIZATION_PERMISSIONS_CHANGED"
    plan.update(operations.share_impact(library, *ref, "approved"))
    receipt = move(library, plan, "confirmed", True)
    assert receipt["state"] == "COMPLETED"
    assert notes.read_note(first["note_id"], actor=Actor("approved"))["version"] == 1
    assert not library.list_files(actor=Actor("outside"))
    access.set_grant("approved", *ref, False)
    assert move(library, plan, "confirmed", True) == receipt
    with pytest.raises(KnowledgeError) as exc:
        notes.read_note(first["note_id"], actor=Actor("approved"))
    assert exc.value.status == 404


def test_manual_move_to_shared_directory_does_not_grant_access(library):
    plan = prepare(library)
    AccessService(library, "test-owner").create_client("outside")
    reader = Actor("outside")
    index_documents(library)
    source = library.knowledge_root / plan["from_path"]
    destination = library.knowledge_root / "shared" / source.name
    destination.parent.mkdir()
    source.rename(destination)  # Manual filesystem change, not an allowed agent destination.
    report = sync_folder(library)
    assert [move["file_id"] for move in report["moves"]] == [plan["file_id"]]
    row, = library.list_files()
    assert row["relative_path"] == "shared/" + source.name
    assert row["visibility"] == "PRIVATE"
    assert search(library, "SVM", prefix="shared")["matches"]
    assert not library.list_files(actor=reader)
    assert not search(library, "SVM", prefix="shared", actor=reader)["matches"]
    with pytest.raises(KnowledgeError) as denied:
        library.read_revision(plan["file_id"], plan["revision_id"], view_id=plan["view_id"], actor=reader)
    assert denied.value.status == 404


@windows
def test_private_move_preserves_only_existing_grants(library):
    access = AccessService(library, "test-owner")
    access.create_client("before")
    access.create_client("outside")
    plan = prepare(library)
    ref = tuple(plan[k] for k in ("file_id", "revision_id", "view_id"))
    access.set_grant("before", *ref, True)
    assert move(library, plan)["error_code"] == "ORGANIZATION_PERMISSIONS_CHANGED"
    plan.update(operations.share_impact(library, *ref))
    assert move(library, plan, "fresh")["state"] == "COMPLETED"
    assert library.list_files(actor=Actor("before"))[0]["relative_path"] == plan["to_path"]
    assert not library.list_files(actor=Actor("outside"))


@windows
@pytest.mark.parametrize("event", ["edited", "replaced", "hardlink", "collision", "race"])
def test_post_preview_changes_fail_closed(library, monkeypatch, event):
    plan = prepare(library)
    source = library.knowledge_root / plan["from_path"]
    target = library.knowledge_root / plan["to_path"]
    if event == "edited":
        source.write_bytes(source.read_bytes().replace(b"SVM", b"XXX"))
    if event == "replaced":
        replacement = source.with_suffix(".temp")
        replacement.write_bytes(source.read_bytes())
        os.replace(replacement, source)
    if event == "hardlink":
        source.with_suffix(".extra").hardlink_to(source)
    if event == "collision":
        target.with_suffix(".MD").write_bytes(b"keep me")
    if event == "race":
        actual = operations._rename

        def claim_target(*args):
            target.write_bytes(b"keep me")
            actual(*args)

        monkeypatch.setattr(operations, "_rename", claim_target)
    before = source.read_bytes()
    receipt = move(library, plan)
    assert receipt["state"] == "CONFLICT"
    assert source.read_bytes() == before
    if event in {"collision", "race"}:
        assert target.read_bytes() == b"keep me"
    else:
        assert not target.exists()


def test_unsafe_destinations_and_simulated_cross_volume(library, monkeypatch):
    plan = prepare(library)
    for folder in ("../sources", "notes", ".local", "D:/sources", "sources/../papers", "sources/CON"):
        with pytest.raises(KnowledgeError) as exc:
            operations.check_move(library, plan["file_id"], plan["revision_id"], plan["from_path"],
                                  folder + "/" + Path(plan["from_path"]).name)
        assert exc.value.code == "ORGANIZATION_PATH_UNSAFE"
    real = operations._directory

    def different_volume(service, path):
        if path == plan["to_path"]:
            from types import SimpleNamespace
            return SimpleNamespace(st_dev=-1)
        return real(service, path)

    monkeypatch.setattr(operations, "_directory", different_volume)
    assert move(library, plan)["error_code"] == "ORGANIZATION_CROSS_VOLUME"
    assert (library.knowledge_root / plan["from_path"]).exists()


def test_new_rules_and_scoped_reader_cannot_reuse_preview(library):
    plan = prepare(library)
    with pytest.raises(KnowledgeError) as exc:
        operations.execute_move(library, Actor(folder_retrieval="00_inbox"), plan, idempotency_key="archive")
    assert exc.value.code == "OWNER_REQUIRED"
    library.organization_rules = ()
    assert move(library, plan)["error_code"] == "ORGANIZATION_RULE_CHANGED"
    assert (library.knowledge_root / plan["from_path"]).exists()


@windows
def test_destination_replaced_with_junction_after_preview(library, tmp_path):
    from test_folder_sync import _junction
    plan = prepare(library)
    target = library.knowledge_root / plan["to_path"]
    outside = tmp_path / "unmanaged"
    outside.mkdir()
    target.parent.rmdir()
    _junction(target.parent, outside)
    try:
        assert move(library, plan)["error_code"] == "ORGANIZATION_PATH_UNSAFE"
        assert (library.knowledge_root / plan["from_path"]).exists()
        assert not list(outside.iterdir())
    finally:
        target.parent.rmdir()


@windows
@pytest.mark.parametrize("checkpoint", ["_apply", "_publish"])
def test_recover_before_or_after_rename_without_repeat(library, monkeypatch, checkpoint):
    plan = prepare(library)
    source = library.knowledge_root / plan["from_path"]
    target = library.knowledge_root / plan["to_path"]
    renames = []
    rename = operations._rename

    def count(*args):
        renames.append(args[1])
        rename(*args)

    def stop(*args):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(operations, "_rename", count)
    with monkeypatch.context() as patch:
        patch.setattr(operations, checkpoint, stop)
        with pytest.raises(RuntimeError, match="interrupted"):
            move(library, plan)
    library.stop()
    library.start()
    pending = operations.get_operation(library, OWNER, "archive")
    assert pending["state"] == "PREPARED"
    (library.knowledge_root / "other.md").write_text("# Independent", encoding="utf8")
    result = sync_folder(library)
    assert not result["withdrawn"] and not result["moves"]
    assert [row["relative_path"] for row in result["files"]] == ["other.md"]
    current = plan["from_path"] if source.exists() else plan["to_path"]
    assert result["pending_paths"] == [current]
    with pytest.raises(KnowledgeError) as exc:
        library.sync_markdown(current)
    assert exc.value.code == "ORGANIZATION_PENDING"
    receipt = move(library, plan)
    assert receipt["state"] == "COMPLETED" and receipt["operation_id"] == pending["operation_id"]
    assert not source.exists() and target.exists() and renames == [target]
    assert len(library.list_files()) == 2


@windows
@pytest.mark.parametrize("change", ["source_reused", "client_revoked"])
def test_ambiguous_recovery_keeps_both_paths_and_does_not_share(library, monkeypatch, change):
    access = AccessService(library, "test-owner")
    access.create_client("recipient")
    plan = prepare(library, client="recipient")

    def stop(*args):
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(operations, "_publish", stop)
        with pytest.raises(RuntimeError):
            move(library, plan, confirmed=True)
    source = library.knowledge_root / plan["from_path"]
    target = library.knowledge_root / plan["to_path"]
    before = target.read_bytes()
    if change == "source_reused":
        source.write_bytes(b"keep")
    else:
        access.set_grant("recipient", plan["file_id"], plan["revision_id"], plan["view_id"], False)
    assert move(library, plan, confirmed=True)["state"] == "NEEDS_REVIEW"
    report = sync_folder(library)
    assert not report["moves"] and not report["withdrawn"] and not report["files"]
    assert target.read_bytes() == before
    if change == "source_reused":
        assert source.read_bytes() == b"keep"
    assert not library.list_files(actor=Actor("recipient"))


@windows
def test_full_scan_and_two_clicks_serialize(library, monkeypatch):
    from noodlekb import folder_sync
    plan = prepare(library)
    entered, release = Event(), Event()
    discover = folder_sync._discover

    def paused(*args):
        inventory = discover(*args)
        entered.set()
        assert release.wait(5)
        return inventory

    monkeypatch.setattr(folder_sync, "_discover", paused)
    with ThreadPoolExecutor(max_workers=3) as pool:
        scan = pool.submit(sync_folder, library)
        assert entered.wait(5)
        requests = [pool.submit(move, library, plan) for _ in range(2)]
        release.set()
        assert scan.result(timeout=5)["files"][0]["relative_path"] == plan["from_path"]
        first, second = [job.result(timeout=5) for job in requests]
    assert first == second and first["state"] == "COMPLETED"
    assert len(library.list_files()) == 1
