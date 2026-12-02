"""Verify G0 sample bytes; this is not a RAG or application test."""

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "evals/fixtures/g0"


def verify(path, record):
    data = path.read_bytes()
    if len(data) != record["bytes"]:
        raise ValueError(f'{record["id"]}: size changed')
    if hashlib.sha256(data).hexdigest() != record["sha256"]:
        raise ValueError(f'{record["id"]}: content changed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-manifest", type=Path)
    args = parser.parse_args()
    catalog = json.loads((FIXTURES / "catalog.json").read_text(encoding="utf-8"))
    for record in catalog["public_samples"]:
        path = (FIXTURES / record["path"]).resolve()
        if not path.is_relative_to(FIXTURES.resolve()):
            raise ValueError("Public sample path leaves fixture directory")
        verify(path, record)
    print(f'PASS: {len(catalog["public_samples"])} public sample fingerprints')
    if args.local_manifest:
        local = json.loads(args.local_manifest.read_text(encoding="utf-8"))
        expected = {entry["id"] for entry in catalog["local_samples"]}
        if {entry["id"] for entry in local["samples"]} != expected:
            raise ValueError("Local sample IDs differ from the catalog")
        for record in local["samples"]:
            path = (ROOT / record["snapshot_path"]).resolve()
            if not path.is_relative_to((ROOT / ".local/g0/corpus").resolve()):
                raise ValueError("Local snapshot path leaves its private corpus")
            verify(path, record)
        print(f'PASS: {len(local["samples"])} private snapshot fingerprints')
    print("Byte checks only; parsing quality, permissions, retrieval and Agent behavior remain untested.")


if __name__ == "__main__":
    main()
