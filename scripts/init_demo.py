"""Prepare an empty Windows demo checkout with one public file, without starting services."""

import os
from pathlib import Path
import secrets
import shutil


ROOT = Path(__file__).resolve().parents[1]


def main():
    knowledge = ROOT / "knowledge"
    config = ROOT / ".env"
    if any(os.path.lexists(path) for path in (
        config, ROOT / ".env.local", knowledge, ROOT / ".local/app-data"
    )):
        raise SystemExit("Existing settings or data found. Use a fresh checkout for the demo.")
    if any(name.startswith(("NOODLE_", "COMPOSE_PROJECT_NAME")) for name in os.environ):
        raise SystemExit("Use a clean terminal without existing NoodleKB or Compose project settings.")

    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    password = secrets.token_hex(32)
    settings = template.replace("NOODLE_DB_PASSWORD=\n", f"NOODLE_DB_PASSWORD={password}\n")
    settings = settings.replace("REPLACE_WITH_DB_PASSWORD", password)
    settings = settings.replace("NOODLE_OWNER_KEY=\n", f"NOODLE_OWNER_KEY={secrets.token_hex(32)}\n")
    # Compose would otherwise share its named volume with other checkouts.
    project = "noodlekb-demo-" + secrets.token_hex(5)
    with config.open("x", encoding="utf-8", newline="\n") as output:
        output.write(f"COMPOSE_PROJECT_NAME={project}\n")
        output.write(settings)
    knowledge.mkdir()
    shutil.copyfile(ROOT / "evals/fixtures/g0/source/guide.md", knowledge / "guide.md")
    print(f"Created .env and knowledge/guide.md for {project}. See docs/QUICKSTART.md.")


if __name__ == "__main__":
    main()
