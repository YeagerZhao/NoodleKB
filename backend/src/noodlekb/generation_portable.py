"""Export user-readable Markdown with relative image files for local Markdown viewers."""
import base64
import hashlib
from io import BytesIO
from pathlib import Path
import re

from PIL import Image

from .generation_illustrations import MAX_ILLUSTRATIONS
from .generation_figure_assets import MAX_BYTES, MAX_SIDE
from .generation_reading_export import FENCE

GENERATED_IMAGE = re.compile(r"^(!\[(?:配图|原文图示：PDF 第 \d+ 页)\])\(data:image/(jpeg|png|webp);base64,([A-Za-z0-9+/=]+)\)$")


def portable_markdown(markdown):
    """Externalize only generated full-line image directives, never code or other URLs."""
    lines, assets, fence, count = [], {}, None, 0
    for line in markdown.splitlines():
        marker = FENCE.match(line)
        if marker:
            run = marker.group(1)
            if fence is None:
                fence = run
            elif fence[0] == run[0] and len(run) >= len(fence) and not line[marker.end():].strip():
                fence = None
            lines.append(line)
            continue
        match = GENERATED_IMAGE.fullmatch(line) if fence is None else None
        if match:
            count += 1
            if count > MAX_ILLUSTRATIONS or len(match[3]) > 4 * ((MAX_BYTES + 2) // 3):
                raise ValueError("Generated image exceeds export limits")
            data = base64.b64decode(match[3], validate=True)
            if len(data) > MAX_BYTES:
                raise ValueError("Generated image exceeds export limits")
            kind = match[2]
            with Image.open(BytesIO(data), formats=[kind.upper()]) as image:
                if max(image.size) > MAX_SIDE:
                    raise ValueError("Generated image exceeds permitted dimensions")
                image.verify()
            key = hashlib.sha256(data).hexdigest() + (".jpg" if kind == "jpeg" else "." + kind)
            assets[key] = data
            line = f"{match[1]}(assets/{key})"
        lines.append(line)
    return "\n".join(lines) + ("\n" if markdown.endswith("\n") else ""), assets


def export_portable(markdown, directory, *, filename="note.md", paper_pdf=None, paper_sha256=None):
    """Create a new folder; never overwrite the original or an earlier export."""
    if Path(filename).name != filename or not filename.endswith(".md"):
        raise ValueError("Expected a simple Markdown filename")
    content, assets = portable_markdown(markdown)
    report = None
    if paper_pdf is not None:
        from .generation_paper_figures import append_pdf_figures
        content, assets, report = append_pdf_figures(content, assets, paper_pdf, paper_sha256)
    folder = Path(directory)
    folder.mkdir(exist_ok=False)
    if assets:
        (folder / "assets").mkdir()
        for key, data in assets.items():
            (folder / "assets" / key).write_bytes(data)
    path = folder / filename
    path.write_bytes(content.encode("utf-8"))
    if report is not None:
        import json
        (folder / "Paper-Figure-Coverage.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Markdown containing inline NoodleKB images")
    parser.add_argument("directory", type=Path, help="New output folder (must not exist)")
    args = parser.parse_args()
    source = args.source
    path = export_portable(source.read_text(encoding="utf-8"), args.directory, filename=source.name)
    print(path)


if __name__ == "__main__":
    main()

