"""Side-effect-free output preview over the current fixed PDF evidence view."""
import re

from .generation_contracts import canonical_hash
from .generation_pdfium import open_pdf_document

_CHAPTER = re.compile(r"^(?:chapter\s+(\d+)\b|第\s*(\d+)\s*章)", re.I)
_NUMBERED = re.compile(r"^(\d+)(?:[.、]\s*|\s+)(?!\d)\S")
_TOC = re.compile(r"^(?:table of contents|contents|目录|目次)$", re.I)
_TOC_ENTRY = re.compile(r"(?:\.{2,}|…{2,})\s*\d+\s*$")
_TAIL = re.compile(r"^(?:appendix|appendices|bibliography|references|index|附录|参考文献|索引)\b", re.I)
_PAPER = (
    re.compile(r"^(?:abstract|摘要)\s*[:：]?$", re.I),
    re.compile(r"^(?:[1-9]\d*\.?\s+)?(?:methods?|methodology|experiments?|experimental setup|results?|方法|实验|实验结果)\s*[:：]?$", re.I),
    re.compile(r"^(?:[1-9]\d*\.?\s+)?(?:references|bibliography|参考文献)\s*[:：]?$", re.I),
)
_LECTURE = re.compile(r"\b(?:lecture|slides|course notes|lectures)\b|课件|讲义|第\s*\d+\s*讲", re.I)
_AGENDA = re.compile(r"^(?:outline|recap|learning objectives|课程大纲|本讲提纲|上节回顾)(?:\s*[:：].*)?$", re.I)
_EXERCISE = re.compile(r"\b(?:problem sets?|exercises?|homework|assignments?|quiz|exam(?:ination)?|solutions)\b"
                       r"|习题|作业|试题|答案|试卷", re.I)


def _structure(material):
    pages = material["page_count"]
    headings = []
    for h in material.get("headings") or []:
        page, title = h.get("page"), h.get("title")
        if type(page) is int and 1 <= page <= pages and isinstance(title, str) and title.strip():
            headings.append((page, " ".join(title.split()), h.get("level")))
    return sorted(headings, key=lambda h: h[0])


def _slide_structure(material, headings):
    """Require an early teaching cue and repeated slide layout across physical pages."""
    pages = material["page_count"]
    if pages < 6 or not any(page <= 5 and _AGENDA.fullmatch(title) for page, title, _ in headings):
        return False
    if (_EXERCISE.search(material["title"])
            or any(page <= 3 and _EXERCISE.search(title) for page, title, _ in headings)
            or any(_CHAPTER.match(title) or _TOC_ENTRY.search(title) for _, title, _ in headings)):
        return False
    starts, numbered = {}, set()
    for unit in material.get("units", ()):
        page, kind = unit["page"], unit.get("kind")
        if kind == "page_number":
            if unit["text"].strip() == str(page):
                numbered.add(page)
        elif kind not in ("header", "footer", "page_footnote"):
            starts.setdefault(page, unit)
    cover = starts.get(1)
    if cover and _EXERCISE.search(cover["text"]):
        return False
    # Deduplicate by physical page. Repeated headers and printed TOC page
    # numbers cannot establish a sequence of separately titled slides.
    titled = {p for p, u in starts.items() if u.get("kind") == "heading"}
    return len(titled) * 5 >= pages * 4 and len(numbered) * 3 >= pages * 2


def _chapters(headings, toc, page_count):
    anchors = []
    for page, title, level in headings:
        # Neither dot-leader TOC entries nor headings printed on the TOC page
        # constitute a body chapter start.
        if page in toc or _TOC_ENTRY.search(title):
            continue
        explicit = _CHAPTER.match(title)
        numbered = _NUMBERED.match(title) if toc and level == 1 else None
        if explicit or numbered:
            anchors.append((int(next(x for x in (explicit or numbered).groups() if x)), page, title))
    if len(anchors) < 2:
        return anchors, "not_enough_chapter_anchors"
    index = [n for n, _, _ in anchors]
    starts = [p for _, p, _ in anchors]
    if index != list(range(1, len(index) + 1)) or starts != sorted(set(starts)):
        return anchors, "ambiguous_chapter_anchors"
    boundary = next((page for page, title, level in headings
                     if page > starts[-1] and level == 1 and _TAIL.match(title)), page_count + 1)
    outputs = []
    for i, (number, start, title) in enumerate(anchors):
        stop = (starts[i + 1] if i + 1 < len(starts) else boundary) - 1
        outputs.append({"output_id": f"chapter-{number:03d}", "title": title,
                        "start_page": start, "end_page": stop})
    return outputs, None


def document_output_preview(material, requested_kind="auto", *, bookmark_headings=()):
    """Suggest note ranges; never create jobs or approve a chapter plan."""
    headings = _structure(material)
    toc = {page for page, title, _ in headings if _TOC.fullmatch(title)}
    candidates, chapter_error = _chapters(headings, toc, material["page_count"])
    if chapter_error and bookmark_headings:
        corroborated = sorted([*bookmark_headings, *(h for h in headings if _TAIL.match(h[1]))], key=lambda row: row[0])
        suggested, bookmark_error = _chapters(corroborated, toc, material["page_count"])
        if bookmark_error is None:
            candidates, chapter_error = suggested, None
        else:
            bookmark_headings = ()
    titles = [title for _, title, _ in headings]
    literature = [any(rx.fullmatch(title) for title in titles) for rx in _PAPER]
    if not literature[0]:
        literature[0] = any(
            u["page"] <= 2 and re.match(r"^(?:abstract|摘要)(?:\s|[:：]|$)", u["text"].strip(), re.I)
            for u in material.get("units", [])
        )
    looks = []
    signals = []
    if chapter_error is None or (toc and candidates):
        looks.append("book")
        signals.append("verified_pdf_bookmarks" if bookmark_headings else "chapter_structure")
    if all(literature):
        looks.append("paper")
        signals.append("abstract_methods_or_results_references")
    if _LECTURE.search(material["title"]) or any(_LECTURE.match(title) for title in titles):
        looks.append("lecture")
        signals.append("explicit_lecture_label")
    elif (requested_kind == "auto" and not toc and chapter_error and not candidates
          and (not any(literature) or all(literature)) and _slide_structure(material, headings)):
        looks.append("lecture")
        signals.append("teaching_agenda_and_numbered_slides")
    kind = requested_kind if requested_kind != "auto" else (looks[0] if len(looks) == 1 else None)
    outputs, pending = [], []
    reason = None if kind else ("conflicting_type_signals" if looks else "insufficient_type_signals")
    if kind == "book":
        if chapter_error:
            reason = chapter_error
        else:
            outputs = candidates
            first, last = outputs[0]["start_page"], outputs[-1]["end_page"]
            if first > 1:
                pending.append({"start_page": 1, "end_page": first - 1, "reason": "front_matter"})
            if last < material["page_count"]:
                pending.append({"start_page": last + 1, "end_page": material["page_count"],
                                "reason": "back_matter"})
            # Do not silently omit non-numbered material. A book outline is
            # only a candidate until its chapter/appendix decisions are bound.
            reason = "confirm_book_outline"
    elif kind:
        outputs = [{"output_id": "whole-document", "title": material["title"],
                    "start_page": 1, "end_page": material["page_count"]}]
    out = {
        "version": "pdf-output-preview-v1", "page_count": material["page_count"],
        "source": {k: material[k] for k in ("file_id", "revision_id", "view_id", "material_hash")},
        "requested_kind": requested_kind, "document_kind": kind, "candidate_types": looks,
        "signals": signals, "state": "NEEDS_CONFIRMATION" if reason else "PLANNED",
        "reason": reason, "chapter_candidates": (
            [{"chapter_number": n, "page": p, "title": t} for n, p, t in candidates]
            if kind == "book" and chapter_error else []
        ),
        "outputs": outputs, "pending_ranges": pending,
    }
    return out | {"preview_hash": canonical_hash(out)}

def bookmark_chapter_headings(pdf_bytes, expected_pages):
    """Accept only physical destinations whose page starts with the same numbered chapter."""
    from contextlib import closing
    import pypdfium2

    matches = []
    try:
        with open_pdf_document(pdf_bytes) as pdf:
            if len(pdf) != expected_pages:
                return []
            for index, bookmark in enumerate(pdf.get_toc()):
                if index >= 1000:
                    return []
                dest = bookmark.get_dest()
                if dest is None:
                    continue
                page = dest.get_index() + 1
                if not 1 <= page <= len(pdf):
                    return []
                title = " ".join(bookmark.get_title().split())
                if not title:
                    continue
                with closing(pdf[page - 1]) as source_page:
                    with closing(source_page.get_textpage()) as text_page:
                        text = text_page.get_text_range(0, min(300, text_page.count_chars()))
                # Compare headings, including titles that wrap, without trusting
                # bookmark destinations alone or renumbering a broken sequence.
                lines = [line.strip() for line in text.splitlines() if line.strip()]
                if not lines:
                    continue
                head = _CHAPTER.match(lines[0])
                if not head:
                    continue
                name = " ".join(" ".join([lines[0][head.end():].lstrip(" :.-"), *lines[1:4]]).split())
                book_name = title
                title_head = _CHAPTER.match(title)
                if title_head:
                    if title_head.group(1) != head.group(1):
                        return []
                    book_name = title[title_head.end():].lstrip(" :.-")
                if not book_name or re.match(re.escape(book_name) + r"(?:\W|$)", name, re.I) is None:
                    continue
                matches.append((bookmark.level, int(head.group(1)), page, f"Chapter {head.group(1)}: {book_name}"))
    except (pypdfium2.PdfiumError, RuntimeError, ValueError, TypeError):
        return []
    if len(matches) < 2 or len({row[0] for row in matches}) != 1:
        return []
    if [r[1] for r in matches] != list(range(1, len(matches) + 1)) \
            or [r[2] for r in matches] != sorted({r[2] for r in matches}):
        return []
    return [(page, title, 1) for _, _, page, title in matches]


def service_document_output_preview(service, material, requested_kind="auto"):
    """Augment previews only from the same authorized, frozen PDF revision."""
    baseline = document_output_preview(material, requested_kind)
    if requested_kind not in {"auto", "book"} or baseline["outputs"] and baseline["document_kind"] == "book":
        return baseline
    from sqlalchemy.orm import Session
    from .models import FileRevision

    engine = getattr(service, "engine", None)
    if engine is None:
        return baseline
    with Session(engine) as session:
        revision = session.get(FileRevision, material["revision_id"])
        if revision is None:
            return baseline
        data = service._snapshot_bytes(revision)
    bookmarks = bookmark_chapter_headings(data, material["page_count"])
    if not bookmarks:
        return baseline
    return document_output_preview(material, requested_kind, bookmark_headings=bookmarks)


