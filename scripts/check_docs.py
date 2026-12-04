"""Small, dependency-free documentation check. Does not run application tests."""

import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[1]
PRIVATE_ROOTS = {"knowledge", "00_inbox", "sources", "notes", "data", "uploads", "exports", "output", ".runtime", ".local", ".local-only"}


def fail(message, errors):
    errors.append(message)


def repository_files():
    """Check tracked and visible new files, while respecting Git ignore rules."""
    prefix = ["git", "-C", str(ROOT)]
    top = subprocess.check_output(
        prefix + ["rev-parse", "--show-toplevel"], text=True, encoding="utf-8"
    ).strip()
    if Path(top).resolve() != ROOT:
        raise ValueError("Run the check from its own Git checkout")
    output = subprocess.check_output(
        prefix + ["ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        text=True, encoding="utf-8",
    )
    return [ROOT / name for name in sorted(set(output.split("\0"))) if name and (ROOT / name).is_file()]


def check():
    errors = []
    link_count = 0
    documents = []
    try:
        paths = repository_files()
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        print(f"Cannot enumerate repository files: {error}", file=sys.stderr)
        return 1
    publish_paths = {path.resolve() for path in paths}
    for path in paths:
        relative = path.relative_to(ROOT)
        if relative.parts[0] in PRIVATE_ROOTS or ".noodle" in relative.parts:
            fail(f"Private/runtime path present: {relative}", errors)
        if path.name.startswith(".env") and path.name != ".env.example":
            fail(f"Local environment file present: {relative}", errors)
        if path.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".pem", ".key", ".p12", ".pfx"}:
            fail(f"Database or credential-shaped file present: {relative}", errors)
        if path.suffix.lower() == ".json":
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except (UnicodeError, json.JSONDecodeError) as error:
                fail(f"{relative}: invalid JSON: {error}", errors)
        if path.suffix.lower() != ".md":
            continue
        documents.append(path)
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeError as error:
            fail(f"{relative}: invalid UTF-8: {error}", errors)
            continue
        if "\ufffd" in text:
            fail(f"{relative}: replacement character", errors)
        if re.search(r"(?m)(?:[A-Za-z]:[\\/](?:Users|Study)[\\/]|/Users/|/home/)", text):
            fail(f"{relative}: machine-specific absolute path", errors)
        fence = None
        table_width = None
        for number, line in enumerate(text.splitlines(), 1):
            stripped = line.lstrip()
            if stripped.startswith(chr(96) * 3) or stripped.startswith("~~~"):
                marker = stripped[0]
                count = len(stripped) - len(stripped.lstrip(marker))
                if fence is None:
                    fence = (marker, count)
                elif fence[0] == marker and count >= fence[1]:
                    fence = None
                table_width = None
                continue
            if fence:
                continue
            if line.startswith("|"):
                width = len(re.split(r"(?<!\\)\|", line)) - 2
                if table_width is None:
                    table_width = width
                elif table_width != width:
                    fail(f"{relative}:{number}: inconsistent table width", errors)
            else:
                table_width = None
            for raw in re.findall(r"\]\((<[^>]+>|[^)]+)\)", line):
                target = raw.strip("<>")
                if re.match(r"^[A-Za-z][\w+.-]*://", target):
                    continue
                target, _, fragment = target.partition("#")
                target = re.sub(r":\d+$", "", unquote(target))
                destination = (path.parent / target).resolve() if target else path
                if not destination.is_relative_to(ROOT):
                    fail(f"{relative}:{number}: link leaves repository: {target}", errors)
                elif not destination.exists():
                    fail(f"{relative}:{number}: missing local link: {target}", errors)
                elif destination.is_file() and destination not in publish_paths:
                    fail(f"{relative}:{number}: link target is local-only, not in repository files: {target}", errors)
                elif destination.is_dir() and not any(candidate.is_relative_to(destination) for candidate in publish_paths):
                    fail(f"{relative}:{number}: linked directory has no repository files: {target}", errors)
                else:
                    link_count += 1
        if fence:
            fail(f"{relative}: unclosed code fence", errors)
    required = ["README.md", "AGENTS.md", "LICENSE", ".gitignore", ".env.example",
                "CHANGELOG.md", "CONTRIBUTING.md", "SECURITY.md",
                "docs/OPEN_SOURCE_AND_RELEASE.md", "docs/blueprint/README.md"]
    for name in required:
        if (ROOT / name).resolve() not in publish_paths:
            fail(f"Missing repository entry: {name}", errors)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"PASS: {len(documents)} Markdown files; {link_count} local links; JSON and repository boundary checks.")
    print("External URLs, cloud CI, application behavior and secret contents are not validated.")
    return 0


if __name__ == "__main__":
    sys.exit(check())
