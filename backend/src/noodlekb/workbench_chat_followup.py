"""Bind a direct follow-up to saved receipts, never to text supplied by the model."""
import re

from sqlalchemy import case, func, select

from .generation_models import GenerationJob
from .workbench_chat_store import CHAT_GENERATION_PREFIX, authorized, last_focus, owner, turns

DIGITS = "零一二三四五六七八九"


def _number(value):
    value = value.replace("两", "二")
    if value.isdigit():
        return int(value)
    if value in DIGITS and len(value) == 1:
        return DIGITS.index(value)
    match = re.fullmatch(r"([一二三四五六七八九]?)十([一二三四五六七八九]?)", value)
    if match:
        return (DIGITS.index(match[1]) or 1) * 10 + DIGITS.index(match[2])
    return 0


def source_pages(task, note, head):
    """Read all uniquely mapped pages only if they fit the four-action edit budget."""
    if head["line_start"] == task["previous_line"]:
        return (task["prior_page"],) if task.get("prior_page") else ()
    manifest = note.get("assembly_manifest") or {}
    # Match the actual title, not an assumed section index == page number.
    sections = [s for s in manifest.get("sections", []) if s["title"] == head["title"]]
    if len(sections) != 1:
        return ()
    keys = set(sections[0]["atom_keys"])
    atoms = [a for a in manifest["atoms"] if a["atom_key"] in keys]
    if len(atoms) != len(keys):
        return ()
    pages = set()
    for atom in atoms:
        for unit in atom["evidence_ids"]:
            match = re.fullmatch(r"p([1-9][0-9]*)-b[0-9]+", unit)
            if not match:
                return ()
            pages.add(int(match[1]))
    return tuple(sorted(pages)) if len(pages) <= 2 else ()


def bind_edit(session, actor, thread_id, scope, number, *, browse, permitted, by_heading=False):
    """Called under the thread lock, after checking the request's idempotency key."""
    def stop(reason):
        return scope, {"reason": reason}

    if not actor.is_owner or not permitted:
        return stop("CHAT_CONTINUE_PERMISSION")
    if browse or len(scope) > 1:
        return stop("CHAT_CONTINUE_SCOPE")
    if number == 0:
        return stop("CHAT_EDIT_SECTION")
    # The history window is a display limit. Collapse repeated saves of one note
    # before limiting, so neither conversation nor edits can hide another target.
    generation = turns.c.status == "generation_ready"
    proposal = turns.c.result["proposal"]
    state = proposal["state"].astext
    note_id = case(
        (generation & (GenerationJob.state == "COMPLETED"), GenerationJob.result["note_id"].astext),
        (state == "saved", proposal["receipt"]["note_id"].astext),
    )
    receipts = (select(turns.c.created_at, turns.c.turn_id, turns.c.scope, turns.c.status, turns.c.result,
                       GenerationJob.job_id, GenerationJob.state, GenerationJob.result.label("saved_note"))
        .outerjoin(GenerationJob, GenerationJob.idempotency_key == CHAT_GENERATION_PREFIX + turns.c.turn_id)
        .where(turns.c.owner_id == owner(actor), turns.c.thread_id == thread_id,
               generation | ((turns.c.status == "edit_preview") & state.in_(("pending", "saved"))),
               turns.c.scope == [list(scope[0])] if scope else func.jsonb_array_length(turns.c.scope) == 1))
    latest = receipts.distinct(note_id).order_by(note_id, turns.c.created_at.desc(), turns.c.turn_id.desc()).subquery()
    # At most two different notes establish ambiguity. The NULL group retains
    # the newest pending edit or unsaved generation, which may block continuation.
    rows = session.execute(select(latest).order_by(
        latest.c.created_at.desc(), latest.c.turn_id.desc()).limit(3)).mappings()
    candidates = {}
    for row in rows:
        refs = tuple(map(tuple, row["scope"]))
        result = row["result"] or {}
        origin = row["turn_id"]
        job_id = None
        previous_line = None
        if row["status"] == "generation_ready":
            if row["state"] != "COMPLETED" or not row["saved_note"]:
                if not candidates:
                    return stop("CHAT_CONTINUE_UNSAVED")
                continue
            saved, job_id = row["saved_note"], row["job_id"]
        else:
            proposal = result["proposal"]
            if proposal["state"] == "pending" and not candidates:
                return stop("CHAT_CONTINUE_PENDING")
            if proposal["state"] != "saved":
                continue
            saved = proposal["receipt"]
            previous_line = proposal["section"]
            job_id = result.get("task", {}).get("job_id")
        if not saved.get("note_id") or not saved.get("revision_id"):
            return stop("CHAT_CONTINUE_UNSAVED")
        # Several confirmed edits of one note are one candidate. Never silently
        # choose the newest of two distinct notes, even for the same PDF.
        task = dict(from_turn_id=origin, job_id=job_id, note_id=saved["note_id"],
                    revision_id=saved["revision_id"], number=number, previous_line=previous_line)
        if previous_line:
            pages = {e["locator"].get("page") for e in result["evidence"]}
            if len(pages) == 1 and None not in pages:
                task["prior_page"] = next(iter(pages))
        candidates.setdefault(saved["note_id"], (refs, task))
        if len(candidates) > 1:
            return stop("CHAT_CONTINUE_AMBIGUOUS")
    if not candidates:
        return stop("CHAT_CONTINUE_MISSING")
    refs, task = next(iter(candidates.values()))
    if not scope and last_focus(session, actor, thread_id) != refs:
        return stop("CHAT_CONTINUE_SCOPE")
    authorized(session, actor, refs)
    if number < 0 and not task["previous_line"] and not by_heading:
        return stop("CHAT_EDIT_SECTION")
    return refs, task
