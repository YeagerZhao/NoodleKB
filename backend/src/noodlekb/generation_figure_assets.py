"""Paragraph anchors and frozen original-source assets for new generated notes."""
import base64
import hashlib
from io import BytesIO
import re
from types import SimpleNamespace

from PIL import Image

from .errors import KnowledgeError
from .generation_reading_export import FENCE, MATH_MARKUP
from .note_contracts import MAX_NOTE_BYTES
from .parsing.pdf_assets import save_image

LEGACY_POLICY = "paragraph-mineru-v2"
GROUP_POLICY = "paragraph-mineru-v3"
POLICY = "paragraph-mineru-v4"
SUPPORTED_POLICIES = (LEGACY_POLICY, GROUP_POLICY, POLICY)
MAX_BYTES = 256_000
MAX_SIDE = 2400
MAX_LOOKUPS = 16
FORMATS = {"PNG": "png", "JPEG": "jpeg", "WEBP": "webp"}
BLOCK = re.compile(r"<!-- noodlekb-block:[^/\n]+/([^/\n]+)/([^>\n]+) -->")
ANCHOR = re.compile(r"<!-- noodlekb-figure:(single|page):([A-Za-z0-9_-]{1,64}) -->")
LITERAL_IMAGE = re.compile(r" {0,3}!\[[^\[\]\n]*\]\(([^\n]*)\)[ \t]*")
LITERAL_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
PROMPT = (
    "For optional useful figures, use one standalone comment after the paragraph that explains the visual, "
    "with a blank line on both sides: <!-- noodlekb-figure:single:VISUAL_ID -->. "
    "Replace VISUAL_ID with a real visual_evidence ID, also cited in this block's evidence_ids. "
    "For a comparison, place the required single markers consecutively, separated only by blank lines. "
    "Use page instead of single ONLY when the whole original page is essential to compare panels or explain layout. "
    "Skip decorative images. Never add a URL, or refer to an image as 'below' or 'above': "
    "the prose must make sense even if no crop is available. In a repair preserve valid anchors in unchanged blocks."
)


def _markdown_table_before(lines, last):
    start = last
    while start >= 0 and lines[start].lstrip().startswith("|"):
        start -= 1
    rows = lines[start+1:last+1]
    if len(rows) < 3:
        return False
    # A genuine Markdown table has a separator row, not just a pipe at the
    # beginning of prose. The rest of the anchor checks still apply.
    separators = [part.strip() for part in rows[1].strip().strip("|").split("|")]
    return len(separators) >= 2 and all(re.fullmatch(r":?-{3,}:?", cell) for cell in separators)


def _anchors(markdown, material, atoms, *, grouped=False, accept_literal_ids=False, allow_table_anchor=False):
    visuals = {v["visual_id"]: v for v in material.get("visuals", [])}
    blocks = {(a["atom_key"], b["block_key"]): set(b["evidence_ids"])
              for a in atoms for b in a["blocks"]}
    lines = markdown.split("\n")
    block = None
    fence = None
    math = False
    last = None
    for i, line in enumerate(lines):
        fenced = FENCE.match(line) if not math else None
        if fenced:
            run = fenced[1]
            if fence is None:
                fence = run
            elif fence[0] == run[0] and len(run) >= len(fence) and not line[fenced.end():].strip():
                fence = None
            continue
        if fence:
            continue
        if len(MATH_MARKUP.findall(line)) % 2:
            math = not math
        if math:
            continue
        if match := BLOCK.fullmatch(line):
            block = match.groups()
        elif re.match(r"^ {0,3}#{1,3} ", line) or line.startswith("[原文 PDF 第 "):
            block = None
        literal = LITERAL_IMAGE.fullmatch(line) if accept_literal_ids else None
        if not literal and not line.lstrip().startswith("<!-- noodlekb-figure:"):
            continue
        marker = ANCHOR.fullmatch(line)
        if marker:
            mode, vid = marker.groups()
        elif literal and LITERAL_ID.fullmatch(literal[1]):
            mode, vid = "single", literal[1]
        else:
            yield i, None
            continue
        if block not in blocks or i < 2 or i + 1 >= len(lines):
            yield i, None
            continue
        visual = visuals.get(vid)
        previous = lines[i-2].strip()
        continuation = (grouped and last is not None and last == (i-2, block, "single")
                        and mode == "single")
        table_anchor = allow_table_anchor and previous.startswith("|") and _markdown_table_before(lines,i-2)
        if (vid not in blocks[block] or not visual or lines[i-1].strip() or lines[i+1].strip()
                or (not continuation and not table_anchor and
                    (not previous or previous.startswith(("#", "<!--", "|", "```", "~~~", "$$", "\\]"))))):
            yield i, None
            continue
        if mode == "single" and visual.get("type") == "page_verification":
            yield i, None
            continue
        last = (i, block, mode)
        yield i, (mode, visual, block)


def _bounded_asset(raw):
    try:
        with Image.open(BytesIO(raw), formats=list(FORMATS)) as image:
            if image.width < 1 or image.height < 1 or image.width * image.height > 16_000_000:
                return None
            media = FORMATS[image.format]
            image.load()
            if len(raw) <= MAX_BYTES and max(image.size) <= MAX_SIDE:
                return media, raw
            with image.convert("RGB") as resized:
                for side in (MAX_SIDE, 1800, 1400):
                    resized.thumbnail((side, side), Image.Resampling.LANCZOS)
                    for quality in (92, 84, 76):
                        out = BytesIO()
                        resized.save(out, format="JPEG", quality=quality)
                        if out.tell() <= MAX_BYTES:
                            return "jpeg", out.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    return None


class _PinnedBatch:
    """Batch fills only archive misses; existing save_image handles local cache and permission."""
    def __init__(self, parser, visual_ids):
        self.parser, self.visual_ids = parser, set(visual_ids)
        self.members = []
        self.polls, self.downloads = {}, {}

    def select_members(self, visuals):
        self.members = [v["archive_member"] for v in visuals
                        if v["visual_id"] in self.visual_ids and v.get("archive_member")]

    def poll(self, batch_id, job_id, permit):
        key = (batch_id, job_id)
        permit()
        if key not in self.polls:
            self.polls[key] = {"state": "failed"}
            self.polls[key] = self.parser.poll(batch_id, job_id, permit)
        return self.polls[key]

    def download_image(self, url, name, manifest_hash, permit):
        key = (url, manifest_hash)
        permit()
        if key not in self.downloads:
            self.downloads[key] = {}
            self.downloads[key] = self.parser.download_images(url, self.members, manifest_hash, permit)
        if name not in self.downloads[key]:
            raise KnowledgeError("PDF_IMAGE_UNAVAILABLE", "裁图未随原解析提供。", 404)
        return self.downloads[key][name]


def _has_crop(visual):
    return visual.get("has_image") is True or bool(visual.get("archive_member"))


def _anchor_groups(markdown, material, atoms, *, grouped, accept_literal_ids=False):
    group = []
    for i, item in _anchors(markdown, material, atoms, grouped=grouped,
                            accept_literal_ids=accept_literal_ids):
        if group and (not grouped or i != group[-1][0] + 2):
            yield group
            group = []
        group.append((i, item))
    if group:
        yield group


def freeze_assets(service, parser, progress, rendered, material, atoms, *, policy=POLICY):
    """Resolve selected originals once; database persistence precedes candidate freeze."""
    assets = {}
    candidates = list(_anchors(rendered["markdown"], material, atoms,
                               grouped=policy in (GROUP_POLICY, POLICY), accept_literal_ids=policy == POLICY))
    visual_ids = list(dict.fromkeys(item[1]["visual_id"] for _, item in candidates
                                    if item and item[0] == "single" and _has_crop(item[1])))
    if parser is not None and visual_ids and hasattr(parser, "download_images"):
        parser = _PinnedBatch(parser, visual_ids[:MAX_LOOKUPS])
    attempts = 0
    for _, item in candidates:
        if item is None:
            continue
        mode, visual, _ = item
        vid, page = visual["visual_id"], visual["page"]
        key = ("page:" + str(page)) if mode == "page" else vid
        if key in assets or attempts >= MAX_LOOKUPS:
            continue
        attempts += 1
        assets[key] = None
        try:
            if mode == "page":
                from .generation_visuals import _record_image
                record = progress.get("visual_pages", {}).get(str(page))
                raw = _record_image(service, record) if record else None
            elif _has_crop(visual):
                raw, _ = save_image(service, parser, material["file_id"], material["view_id"], vid)
            else:
                raw = None
        except KnowledgeError:
            # Optional display is not grounds for losing a valid note.
            continue
        if raw is None or not (result := _bounded_asset(raw)):
            continue
        media, data = result
        sha = hashlib.sha256(data).hexdigest()
        assets[key] = {"image_ref": service._save_snapshot(data, sha, ".generation-figure." + media),
                       "sha256": sha, "size": len(data), "media": media}
    return assets


def render_anchored(service, progress, rendered, material, atoms, limit, *, policy=POLICY):
    """Publication repeats the result from immutable local snapshots; no remote I/O."""
    md = rendered["markdown"]
    lines = md.split("\n")
    entries, seen = [], set()
    size = len(md.encode("utf-8"))
    assets = progress.get("illustration_assets", {})
    def picture(item, *, comparison):
        mode, visual, (atom_key, block_key) = item
        vid, page = visual["visual_id"], visual["page"]
        key = ("page:" + str(page)) if mode == "page" else vid
        if (key in seen and not comparison) or not (asset := assets.get(key)):
            return None
        sha, media, ref, length = (asset[k] for k in ("sha256", "media", "image_ref", "size"))
        if (media not in FORMATS.values() or not re.fullmatch(r"[a-f0-9]{64}", sha)
                or ref != f"snapshots/{sha}.generation-figure.{media}" or not 0 < length <= MAX_BYTES):
            raise KnowledgeError("GENERATION_INVALID_VISUAL_EVIDENCE", "笔记配图快照记录无效。", 409)
        data = service._snapshot_bytes(SimpleNamespace(snapshot_ref=ref, content_sha256=sha, byte_size=length))
        url = base64.b64encode(data).decode("ascii")
        directive = f"![配图](data:image/{media};base64,{url})"
        entry = {"page": page, "visual_id": vid, "atom_key": atom_key, "block_key": block_key,
                 "embedded_sha256": sha, "kind": "original_page" if mode == "page" else "mineru_crop"}
        return key, directive, entry

    for group in _anchor_groups(md, material, atoms, grouped=policy in (GROUP_POLICY, POLICY),
                                accept_literal_ids=policy == POLICY):
        for i, _ in group:
            lines[i] = None
        comparison = len(group) > 1
        if len(entries) + len(group) > limit or any(item is None for _, item in group):
            continue
        if comparison and (any(item[0] != "single" for _, item in group)
                           or len({item[1]["visual_id"] for _, item in group}) != len(group)):
            continue
        pictures = [picture(item, comparison=comparison) for _, item in group]
        if any(not result for result in pictures):
            continue
        added_size = sum(len(directive.encode("utf-8")) for _, directive, _ in pictures)
        if size + added_size > MAX_NOTE_BYTES:
            continue
        for (i, _), (key, directive, entry) in zip(group, pictures):
            lines[i] = directive
            entries.append(entry)
            seen.add(key)
        size += added_size
    # Strip a discarded instruction plus its redundant blank separator.
    for i in range(len(lines)-1):
        if lines[i] is None and lines[i+1] == "":
            lines[i+1] = None
    out = "\n".join(line for line in lines if line is not None)
    manifest = rendered["manifest"] | {"markdown_sha256": hashlib.sha256(out.encode("utf-8")).hexdigest()}
    if entries:
        manifest["illustrations"] = entries
    return rendered | {"markdown": out, "manifest": manifest}
