"""An ambiguous move must leave both the operation ledger and the test library untouched."""
from sqlalchemy import select

from noodlekb.models import OrganizationOperation
from test_workbench_chat import authorized_turn as body
from test_workbench_agent import move_library  # noqa: F401
from test_workbench_chat_generation import ask
from test_workbench_organization import library, windows  # noqa: F401


@windows
def test_constraints_block_real_filesystem_changes_until_an_explicit_request(move_library, database):
    client, root, write = move_library
    original = write("课程-待确认.md")
    path = root / "00_inbox/课程-待确认.md"
    content = path.read_bytes()
    entries = set(root.rglob("*"))
    thread = None
    for i, text in enumerate((
        "按规则整理收件箱，给我看看分类方案，等我确认后再动手",
        "按主题整理收件箱，给我看看方案，等我确认",
        "按规则整理收件箱，给我看看分类效果再决定",
        "按规则整理收件箱，然后总结每篇的主要内容，最后给第一份 PDF 生成笔记",
    )):
        turn = ask(client, body(f"wait-{i}", question=text, thread=thread))
        thread = turn["thread_id"]
        assert turn["status"] == "needs_clarification", turn
        assert turn["result"]["trace"]["model_sends"] == 0
        assert set(root.rglob("*")) == entries and path.read_bytes() == content
        with database.connect() as db:
            assert db.scalar(select(OrganizationOperation.operation_id)) is None

    explicit = ask(client, body("now", question="按规则整理收件箱", thread=thread))
    item, = explicit["result"]["organization"]["plan"]["items"]
    assert item["file_id"] == original["file_id"] and item["operation"]["state"] == "COMPLETED"
    assert not path.exists() and (root / "sources/courses/课程-待确认.md").read_bytes() == content


@windows
def test_stated_folder_size_is_checked_against_the_frozen_plan(move_library, database):
    client, root, write = move_library
    for i in range(3):
        write(f"课程-{i}.md")
    for index, command in enumerate(("按规则把收件箱里的两个文件直接归位", "请立即按规则整理收件箱里的四份资料")):
        refused = ask(client, body(f"count-{index}", question=command))
        assert refused["result"]["organization"]["action"] == "preview"
        assert len(list((root / "00_inbox").iterdir())) == 3
        with database.connect() as db:
            assert db.scalar(select(OrganizationOperation.operation_id)) is None
    explicit = body("all", question="按已有规则把收件箱里的三个文件都整理好")
    completed = ask(client, explicit)
    assert ask(client, explicit)["turn_id"] == completed["turn_id"]
    assert completed["result"]["organization"]["action"] == "execute"
    assert len(list((root / "sources/courses").iterdir())) == 3
    with database.connect() as db:
        assert len(db.scalars(select(OrganizationOperation.operation_id)).all()) == 3


@windows
def test_folder_demonstrative_does_not_expand_a_fixed_selection(move_library, database):
    client, root, write = move_library
    files = [write(f"课程-{i}.md") for i in range(3)]
    before = set(root.rglob("*"))
    cases = (
        (files[:2], "按规则把收件箱里的这些资料归档"),
        (files[:2], "按规则整理收件箱里的这批文件"),
        (files[:2], "按规则整理收件箱里的这三份文件"),
        (files[:2], "按规则整理收件箱里的这三份文件，再总结已归位的资料"),
        ([], "按规则整理收件箱里的这文件"),
    )
    for i, (selected, question) in enumerate(cases):
        turn = ask(client, body(f"subset-{i}", selected, question))
        assert turn["status"] == "needs_clarification" or turn["result"]["organization"]["action"] == "preview"
        assert set(root.rglob("*")) == before
    with database.connect() as db:
        assert db.scalar(select(OrganizationOperation.operation_id)) is None
