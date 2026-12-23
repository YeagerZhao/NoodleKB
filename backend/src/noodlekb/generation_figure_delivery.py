"""Phase C: portable and managed image assets; no inline encode/decode path."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from math import ceil, floor, isfinite
from pathlib import Path
import os
import stat
from tempfile import NamedTemporaryFile
import re
from types import SimpleNamespace

from PIL import Image

from .errors import KnowledgeError
from .generation_contracts import canonical_hash
from .generation_pdfium import open_pdf_document
from .generation_reading_export import FENCE, strip_dangling_figure_refs

POLICY = "relative-figure-delivery-v1"
DIRECTORY = ".noodle-assets"
DISPLAY_POLICY = "logical-figure-displays-v1"
FORMATS = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}
SHA = re.compile(r"[a-f0-9]{64}")
ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
BROKEN_IMAGE = re.compile(r" {0,3}!\[[^\]\n]*\](?:[ \t]*|\((?:[A-Za-z0-9_-]{1,64}|data:image/[^\n]*)\)[ \t]*)")


def blocked(code, message):
    raise KnowledgeError(code, message, 409)


def image_identity(data):
    """Verify actual decoded bytes before admitting them into a delivery."""
    if not isinstance(data, bytes) or not 0 < len(data) <= 8_000_000:
        blocked("FIGURE_ASSET_INVALID", "配图字节缺失或超过交付限制。")
    try:
        with Image.open(BytesIO(data), formats=list(FORMATS)) as image:
            if not 0 < image.width * image.height <= 16_000_000:
                blocked("FIGURE_ASSET_INVALID", "配图尺寸超过交付限制。")
            image.load()
            return {"sha256": sha256(data).hexdigest(), "size": len(data), "ext": FORMATS[image.format],
                    "width": image.width, "height": image.height}
    except (OSError, ValueError, Image.DecompressionBombError):
        blocked("FIGURE_ASSET_INVALID", "配图无法解码。")


def crop_original(pdf_bytes, page_number, box=None, *, scale=2.4):
    """Use a reviewed fractional rectangle on the visible, already rotated page.

    Coordinates are not MinerU/PDF user-space points: (left, top, right,
    bottom) refer to the raster of the displayed CropBox, with origin top-left.
    When no reliable rectangle is available, return a full-page PNG.
    """
    if type(page_number) is not int or page_number < 1:
        blocked("FIGURE_SOURCE_INVALID", "配图来源页无效。")
    if box is not None:
        if (not isinstance(box, (tuple, list)) or len(box) != 4
                or any(type(v) not in (float, int) or not isfinite(v) for v in box)):
            blocked("FIGURE_SOURCE_INVALID", "裁图坐标无效。")
        x0,y0,x1,y1 = box
        if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
            blocked("FIGURE_SOURCE_INVALID", "裁图不能越过原页。")
    with open_pdf_document(pdf_bytes) as pdf:
        if page_number > len(pdf):
            blocked("FIGURE_SOURCE_INVALID", "配图来源页无效。")
        with closing(pdf[page_number - 1]) as page:
            w,h = page.get_size()
            safe_scale = min(scale, 3000 / max(w, h))
            with closing(page.render(scale=safe_scale)) as bitmap, closing(bitmap.to_pil()) as raster:
                # The PIL view may borrow the native bitmap's memory.
                image = raster.copy() if box is None else raster.crop(
                    (floor(x0*raster.width), floor(y0*raster.height),
                     ceil(x1*raster.width), ceil(y1*raster.height)))
    with closing(image), BytesIO() as out:
        image.save(out, format="PNG")
        return out.getvalue()


def relative_image(asset, *, delivery_id=None):
    sha, ext = asset.get("sha256"), asset.get("ext")
    if not isinstance(sha,str) or not SHA.fullmatch(sha) or ext not in FORMATS.values():
        blocked("FIGURE_ASSET_INVALID", "配图摘要或类型无效。")
    directory = "assets"
    if delivery_id is not None:
        if not isinstance(delivery_id,str) or not ID.fullmatch(delivery_id):
            blocked("FIGURE_ASSET_INVALID", "交付标识无效。")
        directory = f"{DIRECTORY}/{delivery_id}"
    return f"{directory}/{sha}.{ext}"


def image_line(asset, alt, *, delivery_id=None):
    safe = " ".join(alt.split()).replace("[", "(").replace("]", ")").replace("\\", "")
    return f"![{safe or '配图'}]({relative_image(asset, delivery_id=delivery_id)})"


def clean_image_markup(markdown):
    """Strip malformed program/model artifacts outside fenced code."""
    fence = None
    result = []
    for line in markdown.split("\n"):
        marker = FENCE.match(line)
        if marker:
            run = marker[1]
            if fence is None:
                fence = run
            elif fence[0] == run[0] and len(run) >= len(fence) and not line[marker.end():].strip():
                fence = None
        elif fence is None and (BROKEN_IMAGE.fullmatch(line) or line.startswith("<!-- noodlekb-figure:")):
            continue
        result.append(line)
    return "\n".join(result)


def freeze_asset(service, data):
    entry = image_identity(data)
    entry["snapshot_ref"] = service._save_snapshot(data, entry["sha256"], ".figure-delivery."+entry["ext"])
    return entry


def frozen_asset_bytes(service, entry):
    ref = f"snapshots/{entry.get('sha256')}.figure-delivery.{entry.get('ext')}"
    relative_image(entry)
    if entry.get("snapshot_ref") != ref:
        blocked("FIGURE_ASSET_INVALID", "配图快照不属于这次交付。")
    data = service._snapshot_bytes(SimpleNamespace(snapshot_ref=ref, byte_size=entry["size"],
                                                     content_sha256=entry["sha256"]))
    if image_identity(data) != {k: entry.get(k) for k in ("sha256","size","ext","width","height")}:
        blocked("FIGURE_ASSET_INVALID", "配图校验失败。")
    return data


def _display_rows(figures):
    """Map distinct reviewed objects to displays without collapsing their identities."""
    rows, pages = [], {}
    for figure in figures:
        asset = figure.get("asset")
        if not asset:
            continue
        origin = figure.get("origin")
        # Only explicitly paired panels share a cropped display. Older deliveries
        # with equal pixels or coincident rectangles keep their frozen layout.
        paired = origin == "original_region" and figure.get("paired_panel") and figure.get("box")
        share = origin == "original_page" or paired
        identity = (figure["page"], asset["sha256"], asset["ext"], tuple(paired) if paired else None)
        existing = pages.get(identity) if share else None
        if existing is not None:
            existing["figure_ids"].append(figure["id"])
        else:
            entry = {"figure_ids": [figure["id"]], "asset_sha256": asset["sha256"],
                     "anchor_sha256": figure.get("anchor_sha256")}
            rows.append(entry)
            if share:
                pages[identity] = entry
    return rows


def logical_objects(figures):
    """Preserve each reviewed fragment and its physical page in note delivery."""
    objects = {}
    for figure in figures:
        group = figure.get("logical_table_id")
        identity = ("table", group) if group else ("figure", figure["id"])
        obj = objects.setdefault(identity, {"kind": identity[0], "id": identity[1], "source_fragments": []})
        obj["source_fragments"].append({"id":figure["id"],"page":figure["page"]})
    for obj in objects.values():
        fragments = obj["source_fragments"]
        fragments.sort(key=lambda part:part["page"])
        if obj["kind"] == "table":
            pages = [part["page"] for part in fragments]
            if len(pages) < 2 or pages != list(range(pages[0],pages[0]+len(pages))):
                blocked("FIGURE_SOURCE_INVALID", "跨页表须包含完整连续的物理页，每页只接纳一个已审片段。")
    return list(objects.values())


def freeze_delivery(source, target, delivery_id, markdown, figures, *, display_policy=None, strip_dangling=False):
    # Scope/asset positions are inputs to the digest, not optional preview details.
    if "data:image/" in markdown.casefold():
        blocked("FIGURE_INLINE_FORBIDDEN", "新版成稿不支持内联配图。")
    if display_policy not in (None, DISPLAY_POLICY):
        blocked("FIGURE_DELIVERY_CHANGED", "配图展示契约不受支持。")
    displays = _display_rows(figures) if display_policy else None
    representatives = {row["figure_ids"][0] for row in displays} if displays is not None else None
    expected = [relative_image(entry["asset"], delivery_id=delivery_id)
                for entry in figures if entry.get("asset") and (representatives is None or entry["id"] in representatives)]
    if any(f"]({link})" not in markdown for link in expected):
        blocked("FIGURE_LINK_INVALID", "冻结配图未对应到成稿。")
    actual = []
    fence = None
    for line in markdown.splitlines():
        marker = FENCE.match(line)
        if marker:
            run = marker[1]
            if fence is None:
                fence = run
            elif fence[0] == run[0] and len(run) >= len(fence) and not line[marker.end():].strip():
                fence = None
        elif fence is None:
            if re.search(r"<\s*(?:img|picture|iframe|source|object|embed|svg)\b|!\[[^\]\n]*\]\[",line,re.I):
                blocked("FIGURE_LINK_INVALID", "成稿不能包含非受管内嵌图像。")
            actual.extend(re.findall(r"!\[[^\]\r\n]*\]\(([^)\r\n]+)\)", line))
    if sorted(actual) != sorted(expected):
        blocked("FIGURE_LINK_INVALID", "成稿图链与清单不符。")
    value = {"policy": POLICY, "source": source, "target": target, "delivery_id": delivery_id,
             "markdown_sha256": sha256(markdown.encode("utf-8")).hexdigest(), "figures": figures}
    if display_policy:
        value.update(display_policy=display_policy, displays=displays)
        if any(row.get("logical_table_id") for row in figures):
            value["logical_objects"] = logical_objects(figures)
    if strip_dangling:
        value["strip_dangling"] = True
    return value | {"delivery_sha256": canonical_hash(value)}


def prepare_figures(service, pdf_bytes, source, items, *, mineru_crop=None):
    """Prepare assets outside the save transaction. No readiness claim here."""
    pdf_sha = sha256(pdf_bytes).hexdigest()
    if source.get("pdf_sha256") != pdf_sha:
        blocked("FIGURE_SOURCE_INVALID", "备图的 PDF 不是固定版本。")
    prepared = []
    seen = set()
    for row in items:
        item = row.copy()
        fallback_box = item.pop("fallback_box", None)
        figure_id, page = item.get("id"), item.get("page")
        if (not isinstance(figure_id, str) or not figure_id or figure_id in seen
                or type(page) is not int or page < 1):
            blocked("FIGURE_SOURCE_INVALID", "图表清单身份或页码不合法。")
        seen.add(figure_id)
        raw = None
        if mineru_crop is not None and item.get("visual_id"):
            try:
                supplied = mineru_crop(item)
                if supplied is not None:
                    image_identity(supplied)
                    raw = supplied
            except KnowledgeError as e:
                if e.code not in {"PDF_IMAGE_UNAVAILABLE", "PDF_IMAGE_DOWNLOAD_FAILED", "PDF_IMAGE_INVALID",
                                  "FIGURE_ASSET_INVALID", "MINERU_DOWNLOAD_RETRY", "MINERU_ARCHIVE_INVALID",
                                  "MINERU_NETWORK", "MINERU_NOT_CONFIGURED", "MINERU_RESULT_LIMIT"}:
                    raise
        if raw is None:
            box = item.get("box")
            if box is None and fallback_box is not None:
                box = item["box"] = fallback_box
                item.pop("visual_id", None)
            asset = freeze_asset(service, crop_original(pdf_bytes, page, box))
            item.update(origin="original_region" if box else "original_page", render_scale=2.4)
        else:
            asset = freeze_asset(service, raw)
            item.update(origin="mineru_crop")
        prepared.append(item | {"asset": asset})
    return {"source": source.copy(), "figures": prepared,
            "prepared_sha256": canonical_hash({"source": source, "figures": prepared})}


def adopt_figure_review(prepared, reviewed, *, repair=None):
    """One figure-only audit and at most one scoped replacement per item.

    Reviewer input should include original pixels, actual assets and paragraphs.
    A repaired entry is trusted only when repair can establish its source and placement.
    """
    figures, source = prepared["figures"], prepared["source"]
    if (prepared["prepared_sha256"] != canonical_hash({"source": source, "figures": figures})
            or reviewed.get("prepared_sha256") != prepared["prepared_sha256"]):
        blocked("FIGURE_REVIEW_STALE", "配图审阅和实际候选不一致。")
    verdicts = reviewed.get("verdicts", [])
    mapping = {row["id"]: row for row in verdicts}
    if len(mapping) != len(verdicts) or set(mapping) != {row["id"] for row in figures}:
        blocked("FIGURE_REVIEW_INCOMPLETE", "配图审阅未覆盖完整清单。")
    final, unresolved = [], []
    for item in figures:
        verdict = mapping[item["id"]]
        if verdict.get("accepted") is True:
            final.append(item)
            continue
        now = repair(item, verdict) if repair is not None else None
        if now is not None:
            if any(now.get(k) != item.get(k) for k in ("id","page","required")) or not now.get("asset"):
                blocked("FIGURE_REPAIR_INVALID", "图层修正超出固定清单。")
            final.append(now)
        else:
            unresolved.append({"id": item["id"], "required": bool(item.get("required")),
                               "reason": verdict.get("reason", "FIGURE_REVIEW_UNRESOLVED")})
    return {"figures": final, "unresolved": unresolved,
            "ready": not any(row["required"] for row in unresolved)}


def _managed_path(service, target, delivery_id, asset, *, mkdir=False):
    from .note_files import normalize_note_path
    from .service import check_unlinked_path

    canonical = Path(normalize_note_path(service, target))
    root = Path(service.knowledge_root)
    relative = canonical.parent / relative_image(asset, delivery_id=delivery_id)
    check_unlinked_path(root, relative)
    if mkdir:
        at = root
        for part in relative.parts[:-1]:
            at /= part
            at.mkdir(exist_ok=True)
            check_unlinked_path(root, at.relative_to(root))
    return root / relative


def _read_managed_file(path, expected):
    try:
        status = path.lstat()
        if (not stat.S_ISREG(status.st_mode) or status.st_nlink != 1
                or getattr(status, "st_file_attributes", 0) & 0x400
                or status.st_size != expected["size"]):
            blocked("FIGURE_ASSET_CHANGED", "正式配图不是已冻结的普通文件。")
        with path.open("rb") as stream:
            data = stream.read(expected["size"] + 1)
        if sha256(data).hexdigest() != expected["sha256"]:
            blocked("FIGURE_ASSET_CHANGED", "正式配图与冻结摘要不符。")
    except FileNotFoundError:
        blocked("FIGURE_ASSET_MISSING", "正式配图未就绪。")


def stage_managed_assets(service, delivery):
    """Idempotent writes before Markdown. Never overwrite a same-path variant."""
    for item in delivery["figures"]:
        asset = item["asset"]
        valid = frozen_asset_bytes(service, asset)
        path = _managed_path(service, delivery["target"], delivery["delivery_id"], asset, mkdir=True)
        if not path.exists():
            temporary = None
            try:
                with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                    temporary = Path(stream.name)
                    stream.write(valid)
                    stream.flush()
                    os.fsync(stream.fileno())
                # Exclusive create-by-link where available. Windows rename is also
                # no-replace and leaves the final name absent on an interrupted write.
                try:
                    if os.name == "nt":
                        temporary.rename(path)
                    else:
                        os.link(temporary, path)
                except FileExistsError:
                    pass
                finally:
                    temporary.unlink(missing_ok=True)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        _read_managed_file(path, asset)


def verify_managed_delivery(service, delivery, markdown):
    """Read-only publish validation: no provider, renderer, or new asset writes."""
    expected = freeze_delivery(delivery["source"], delivery["target"], delivery["delivery_id"],
                               markdown, delivery["figures"], display_policy=delivery.get("display_policy"),
                               strip_dangling=bool(delivery.get("strip_dangling")))
    if expected != delivery:
        blocked("FIGURE_DELIVERY_CHANGED", "发布内容不再是同一份冻结图文。")
    for item in delivery["figures"]:
        asset = item["asset"]
        path = _managed_path(service, delivery["target"], delivery["delivery_id"], asset)
        _read_managed_file(path, asset)


def assemble_figure_layout(text, figures, *, delivery_id=None, display_policy=None):
    """Attach reviewed assets at exact, unique paragraph anchors, in plan order."""
    plain = clean_image_markup(text)
    paragraphs = plain.split("\n\n")
    anchors = {}
    for index, paragraph in enumerate(paragraphs):
        h = sha256(paragraph.strip().encode("utf-8")).hexdigest()
        anchors.setdefault(h, []).append(index)
    placements = {}
    displays = _display_rows(figures) if display_policy else ()
    primary = {figure_id: group["figure_ids"][0] for group in displays for figure_id in group["figure_ids"]}
    by_id = {row["id"]:row for row in figures}
    for item in figures:
        indexes = anchors.get(item.get("anchor_sha256"), ())
        if display_policy and item.get("anchor_index") is not None:
            index = item["anchor_index"]
            if type(index) is not int or index not in indexes:
                blocked("FIGURE_ANCHOR_INVALID", "已确认图位的段落序号或内容摘要发生变化。")
            indexes = (index,)
        if len(indexes) != 1:
            blocked("FIGURE_ANCHOR_INVALID", "图表没有唯一对应的说明段落。")
        representative = primary.get(item["id"], item["id"])
        if representative != item["id"]:
            if (item["anchor_sha256"],item.get("anchor_index")) != (by_id[representative]["anchor_sha256"],
                                                                   by_id[representative].get("anchor_index")):
                href = relative_image(item["asset"], delivery_id=delivery_id)
                placements.setdefault(indexes[0], []).append(f"[查看同页原图]({href})")
            continue
        placements.setdefault(indexes[0], []).append(
            image_line(item["asset"], item["alt"], delivery_id=delivery_id))
    return "\n\n".join(chunk for i, paragraph in enumerate(paragraphs)
                       for chunk in [paragraph.rstrip("\n") if i in placements else paragraph,
                                     *placements.get(i, ())])


def delivery_states(*, text_ready, issues, frozen=None, saved=None, error=None):
    """Independent user-facing generation and saving states."""
    known = [x for x in issues if x.get("required")]
    result = {"generation_state": "complete" if text_ready and not known and frozen else
              "draft" if text_ready else "incomplete",
              "save_state": "saved" if saved else "failed" if error else
              "ready" if text_ready and not known and frozen else
              "blocked" if known else "not_requested"}
    if known:
        result["unresolved"] = [{"id": x["id"], "reason": x["reason"]} for x in known]
    if error:
        result["reason_code"] = error
    if saved:
        result["saved_ref"] = saved
    return result


def prepare_delivery(service, pdf_bytes, source, target, delivery_id, text, figure_items, *, mineru_crop=None,
                     display_policy=None, strip_dangling=False):
    """Shared figure-review request. Neither this nor H2 submit grants save rights."""
    from .note_files import normalize_note_path

    clean = clean_image_markup(text.replace("\r\n", "\n"))
    target = normalize_note_path(service, target)
    assets = prepare_figures(service, pdf_bytes, source, figure_items, mineru_crop=mineru_crop)
    preview = assemble_figure_layout(clean, assets["figures"], delivery_id=delivery_id, display_policy=display_policy)
    if strip_dangling:
        preview = strip_dangling_figure_refs(preview)
    record = {"prepared": assets, "text": clean, "preview": preview, "target": target,
              "delivery_id": delivery_id}
    if display_policy:
        record["display_policy"] = display_policy
    if strip_dangling:
        record["strip_dangling"] = True
    return record | {"review_sha256": canonical_hash(record)}


def finish_delivery(preparation, review, *, repair=None):
    """Apply the one trusted visual audit and produce a frozen ready or draft result."""
    record = {k: v for k, v in preparation.items() if k != "review_sha256"}
    token = preparation.get("review_sha256")
    if token != canonical_hash(record) or token != review.get("review_sha256"):
        blocked("FIGURE_REVIEW_STALE", "审阅未对应这份目标笔记、正文以及已准备配图。")
    order = adopt_figure_review(preparation["prepared"], review, repair=repair)
    strip = bool(record.get("strip_dangling"))
    body = assemble_figure_layout(preparation["text"], order["figures"],
                                  delivery_id=preparation["delivery_id"], display_policy=record.get("display_policy"))
    if strip:
        body = strip_dangling_figure_refs(body)
    frozen = None
    if order["ready"]:
        frozen = freeze_delivery(preparation["prepared"]["source"], preparation["target"],
                                 preparation["delivery_id"], body, order["figures"],
                                 display_policy=record.get("display_policy"), strip_dangling=strip)
    return {"markdown": body, "delivery": frozen,
            **delivery_states(text_ready=True, issues=order["unresolved"], frozen=frozen)}
