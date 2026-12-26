"""PDF navigation for an already authorized note, never a citation for a new claim."""
from collections import Counter, defaultdict
import re

from sqlalchemy import select

from .generation_atomic_parallel import reader_blocks
from .generation_models import AtomResult, GenerationJob
from .markdown import parse_markdown
from .note_models import NoteRevision


def source_manifest(session, revision):
    # A prose edit drops the manifest. Reuse only the exact same note, PDF
    # revision, parse and range. Never borrow by filename or from another note.
    manifest = revision.assembly_manifest
    if not manifest and revision.version > 1:
        manifest = session.scalar(select(NoteRevision.assembly_manifest).where(
            NoteRevision.note_id == revision.note_id, NoteRevision.version < revision.version,
            NoteRevision.body_origin == "INTERNAL_GENERATED",
            NoteRevision.source_revision_id == revision.source_revision_id,
            NoteRevision.source_view_id == revision.source_view_id,
            NoteRevision.source_scope == revision.source_scope,
        ).order_by(NoteRevision.version.desc()).limit(1))
    return manifest


def pdf_outline(session, revision, markdown):
    manifest = source_manifest(session, revision)
    if not manifest or not manifest.get("sections"):
        return {}

    atoms = {a["atom_key"]: a for a in manifest["atoms"]}
    paths = defaultdict(set)
    scope = revision.source_scope

    def add(path, ids):
        for uid in ids:
            match = re.fullmatch(r"p([1-9]\d*)-(?:[bv]\d+|page-verification|formula-check|text-check)", uid)
            if match and scope["page_start"] <= int(match[1]) <= scope["page_end"]:
                paths[path].add(int(match[1]))

    for section in manifest["sections"]:
        for key in section["atom_keys"]:
            add((section["title"],), atoms.get(key, {}).get("evidence_ids", []))

    # Reading editions deliberately omit inline references. Use the exact
    # adopted block and its frozen title, not nearby captions or page order.
    ids = [a["result_id"] for a in atoms.values() if a.get("result_id")]
    if ids:
        rows = session.execute(select(AtomResult.result_id, AtomResult.atom_key, AtomResult.content_sha256,
                                      AtomResult.body["blocks"], AtomResult.job_id)
                               .where(AtomResult.result_id.in_(ids))).all()
        jobs = {job for _, _, _, _, job in rows}
        plans = {(job, a["atomic_key"]): a for job, outline in session.execute(select(
            GenerationJob.job_id, GenerationJob.progress["atomic_outline"]["atomics"]
        ).where(GenerationJob.job_id.in_(jobs))) for a in outline or []}
        for result_id, key, digest, blocks, job in rows:
            atom = atoms.get(key)
            plan = plans.get((job, key))
            if not plan or not atom or (atom.get("result_id"), atom["result_sha256"]) != (result_id, digest):
                continue
            labels = reader_blocks(plan["sections"])
            for block in blocks or []:
                label = labels.get(block["block_key"])
                if label:
                    add((plan["title"], label["title"]), block["evidence_ids"])

    headings = [(h["line_start"], tuple(h["section_path"][1:]))
                for h in parse_markdown(markdown.removeprefix("\ufeff"), "")[1]
                if h["level"] in (2, 3) and len(h["section_path"]) == h["level"]]
    counts = Counter(path for _, path in headings)
    return {line: sorted(paths[path]) for line, path in headings if counts[path] == 1 and paths.get(path)}


def figure_paragraph(markdown, delivery, pages):
    """Locate a paragraph in the current note. The figure, not its prose, belongs to the PDF page."""
    from .workbench_reading import ASSET, ASSET_LINE, _asset_links

    by_image = defaultdict(set)
    for item in delivery.get("figures", ()):
        asset = item.get("asset") or {}
        key = (delivery.get("delivery_id"), asset.get("sha256"), asset.get("ext"))
        by_image[key].add(item.get("page"))
    links = set(_asset_links(markdown))
    lines = markdown.splitlines()
    matches = []
    for i, line in enumerate(lines):
        image = ASSET_LINE.fullmatch(line)
        if not image or image[1] not in links:
            continue
        origins = by_image.get(ASSET.fullmatch(image[1]).groups())
        if origins and len(origins) == 1 and origins <= pages:
            matches.append((i, next(iter(origins))))
    if len(matches) != 1:
        return
    i, page = matches[0]
    # The delivery renderer places each image after its paragraph. Never cross
    # another image or send an entire section containing other pages' graphs.
    end = i
    while end and not lines[end - 1].strip():
        end -= 1
    start = end
    while start and lines[start - 1].strip():
        start -= 1
    text = "\n".join(lines[start:end]).strip()
    if not text or len(text) > 1200 or text.startswith("#") or "![" in text or ".noodle-assets/" in text:
        return
    headings = parse_markdown(markdown.removeprefix("\ufeff"), "")[1]
    head = next((h for h in reversed(headings) if h["line_start"] <= start and h["line_end"] > i), None)
    if head:
        return dict(quote=text, heading=head["title"], locator={"note_line": head["line_start"]}, figure_page=page)
