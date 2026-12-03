"""Reproduce the frozen lexical baseline in a disposable local test schema.

No model or network parser is used. The PDF fixture is extracted locally with
pypdf, so this evaluates indexing/retrieval, not MinerU parsing quality.
"""

import argparse
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend/src"))

from alembic import command
from alembic.config import Config
from pypdf import PdfReader
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from noodlekb.jobs import PdfWorker
from noodlekb.parsing.pdf import normalize_blocks
from noodlekb.service import FileService

FIXTURES = ROOT / "evals/fixtures/g2-lexical"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def frozen_inputs():
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
    question_bytes = (FIXTURES / "questions.json").read_bytes()
    if sha256(question_bytes) != manifest["questions_sha256"]:
        raise ValueError("Frozen question fingerprint changed")
    sources = {}
    for name, fingerprint in manifest["corpus_sha256"].items():
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or ":" in name or "\\" in name:
            raise ValueError("Fixture paths must be library-relative")
        path = (ROOT / "evals/fixtures/g0/source/reading-guide.pdf" if name == "pdf/reading-guide.pdf"
                else FIXTURES / "corpus" / name)
        if sha256(path.read_bytes()) != fingerprint:
            raise ValueError("Frozen source fingerprint changed")
        sources[name] = path
    return manifest, json.loads(question_bytes), sources


class FixtureParser:
    """Only local fixture bytes: every provider-shaped method still checks policy."""

    def reserve(self, filename, job_id, policy):
        policy()
        return "fixture-" + job_id, "fixture://upload"

    def upload(self, url, content, policy):
        policy()
        self.pages = [page.extract_text() or "" for page in PdfReader(BytesIO(content)).pages]

    def poll(self, batch_id, job_id, policy):
        policy()
        return {"state": "done", "result_url": "fixture://result"}

    def download(self, url, page_count, policy):
        policy()
        if page_count != len(self.pages):
            raise ValueError("PDF page count changed")
        return normalize_blocks([
            {"type": "text", "page_idx": index, "text": line.strip()}
            for index, page in enumerate(self.pages) for line in page.splitlines() if line.strip()
        ], page_count)


@contextmanager
def evaluation_service():
    url = make_url(os.environ.get("NOODLE_TEST_DATABASE_URL", ""))
    # Driver query parameters can override the apparent host, database or search_path.
    # This runner needs none, so reject all of them before constructing an engine.
    if (url.query or url.drivername != "postgresql+psycopg" or url.host not in {"localhost", "127.0.0.1", "::1"}
            or not url.database or "test" not in url.database.lower() or url.database.lower() == "noodlekb_dev"):
        raise ValueError("Use an explicitly named local test database, never the development database")
    schema = "g2eval_" + uuid4().hex
    admin = create_engine(url, connect_args={"options": "-csearch_path=public"})
    saved = {key: os.environ.get(key) for key in ("PGOPTIONS", "NOODLE_DATABASE_URL")}
    engine, service, created = None, None, False
    temp_root = ROOT / ".local/g2-r2/eval-tmp"
    temp_root.mkdir(parents=True, exist_ok=True)
    try:
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        created = True
        os.environ["PGOPTIONS"] = "-csearch_path=" + schema
        os.environ["NOODLE_DATABASE_URL"] = url.render_as_string(hide_password=False)
        config = Config(str(ROOT / "backend/alembic.ini"))
        config.set_main_option("script_location", str(ROOT / "backend/alembic"))
        command.upgrade(config, "head")
        engine = create_engine(url, connect_args={"options": "-csearch_path=" + schema})
        with TemporaryDirectory(prefix="g2eval_", dir=temp_root) as temporary:
            knowledge, data = Path(temporary) / "knowledge", Path(temporary) / "data"
            knowledge.mkdir()
            service = FileService(engine, knowledge, data)
            service.start()
            try:
                yield service, knowledge
            finally:
                service.stop()
    finally:
        try:
            if engine is not None:
                engine.dispose()
            if created:
                if not re.fullmatch(r"g2eval_[0-9a-f]{32}", schema):
                    raise ValueError("Refusing unexpected cleanup target")
                with admin.begin() as connection:
                    connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        finally:
            admin.dispose()
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def readback(service, hit):
    document = service.read_revision(**hit["read_args"])
    locator = hit["locator"]
    if "page" in locator:
        block = next((row for row in document["blocks"] if row["block_id"] == locator["block_id"]), None)
        original = block["text"] if block is not None and block["page"] == locator["page"] else None
    else:
        original = document["text"]
    if original is not None and "char_start" in locator:
        original = original[locator["char_start"]:locator["char_end"]]
    return original == hit["text"], document["content_sha256"]


def supports(hit, reference, source_hash, manifest):
    locator = hit["locator"]
    expected_hash = reference.get("source_sha256", manifest["corpus_sha256"].get(reference["source"]))
    if (hit["relative_path"] != reference["source"] or source_hash != expected_hash
            or reference["quote"] not in hit["text"]):
        return False
    if "page" in reference:
        return locator.get("page") == reference["page"]
    return ("line_start" in locator and locator["line_start"] <= reference["line_start"]
            and locator["line_end"] >= reference["line_end"])


def evaluate(service, questions, manifest):
    results = []
    for question in questions:
        started = perf_counter()
        hits = service.search(question["query"], prefix=question.get("prefix"), top_k=5)["matches"]
        checked = [readback(service, hit) for hit in hits]
        group_ranks = [next((rank for rank, (hit, (valid, digest)) in enumerate(zip(hits, checked), 1)
                            if valid and any(supports(hit, reference, digest, manifest) for reference in group)), None)
                       for group in question["evidence_groups"]]
        covered = sum(rank is not None for rank in group_ranks)
        first_rank = min((rank for rank in group_ranks if rank is not None), default=None)
        results.append({
            "id": question["id"], "query": question["query"], "prefix": question.get("prefix"),
            "split": question["split"], "core": question["core"], "answerable": question["answerable"],
            "returned_count": len(hits), "group_ranks": group_ranks, "covered_groups": covered,
            "recall_at_5": covered / len(group_ranks) if group_ranks else None,
            "hit_at_5": int(first_rank is not None) if group_ranks else None,
            "mrr_at_5": (1 / first_rank if first_rank else 0) if group_ranks else None,
            "readback_ok": all(valid for valid, _ in checked),
            "elapsed_ms": round((perf_counter() - started) * 1000, 3),
            "hits": [{"rank": rank, **{key: hit[key] for key in (
                "chunk_id", "file_id", "revision_id", "view_id", "relative_path", "locator", "score", "text")},
                "source_sha256": digest, "readback_ok": valid}
                for rank, (hit, (valid, digest)) in enumerate(zip(hits, checked), 1)],
        })
    return results


def metrics(rows):
    answerable = [row for row in rows if row["answerable"]]
    return {"answerable_count": len(answerable), **{
        key: sum(row[key] for row in answerable) / len(answerable) if answerable else None
        for key in ("recall_at_5", "hit_at_5", "mrr_at_5")}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / ".local/g2-r2/lexical-results.json")
    arguments = parser.parse_args()
    manifest, dataset, sources = frozen_inputs()
    with evaluation_service() as (service, knowledge):
        for name, source in sources.items():
            target = knowledge / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            if target.suffix == ".md":
                service.sync_markdown(name)
            else:
                job = service.sync_pdf(name, allow_cloud=True)
                worker = PdfWorker(service, FixtureParser(), poll_seconds=0)
                for _ in range(4):
                    if service.get_pdf_job(job["job_id"])["status"] == "READY":
                        break
                    worker.run_once()
                if service.get_pdf_job(job["job_id"])["status"] != "READY":
                    raise RuntimeError("Local PDF fixture did not become readable")
        indexed = service.index_documents()
        if indexed["errors"] or indexed["indexed_count"] != len(sources):
            raise RuntimeError("Frozen corpus did not index completely")
        rows = evaluate(service, dataset["questions"], manifest)
    core = [row for row in rows if row["core"]]
    summary = metrics(rows) | {"core_count": len(core), "core_hits": sum(row["hit_at_5"] for row in core),
                              "readback_ok": all(row["readback_ok"] for row in rows)}
    result = {"dataset_version": dataset["version"], "corpus_sha256": manifest["corpus_sha256"],
              "questions_sha256": manifest["questions_sha256"], "index_profile_hash": indexed["index_profile_hash"],
              "corpus_count": len(sources), "chunk_count": sum(row["chunk_count"] for row in indexed["files"]),
              "pdf_parse": "local-pypdf-lines; not a MinerU quality evaluation", "top_k": 5,
              "timing_scope": "search plus fixed readback verification", "summary": summary,
              "by_split": {split: metrics([row for row in rows if row["split"] == split]) for split in ("dev", "heldout")},
              "no_answer": [{"id": row["id"], "returned_count": row["returned_count"]} for row in rows if not row["answerable"]],
              "questions": rows}
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["readback_ok"] and summary["core_hits"] == summary["core_count"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        # Connection errors can contain private URLs; the public runner emits only the class.
        print(json.dumps({"status": "failed", "error_type": type(error).__name__}), file=sys.stderr)
        raise SystemExit(1) from None
