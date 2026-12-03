"""Explicit, reproducible chunk/token settings; no model downloads on import."""
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path

from .chunking import CHUNK_PROFILE, chunk_markdown, chunk_pdf
from .lexical import TOKEN_PROFILE

LEGACY_PROFILE = {"version": "lexical-v1", "chunking": CHUNK_PROFILE,
                  "tokenizer": TOKEN_PROFILE, "max_chunk_chars": 1800,
                  "document_input": "title-section-body", "pg_config": "simple"}


class ReferenceTokenizer:
    """Pinned open Qwen tokenizer; counts are reference estimates for cloud v4."""
    def __init__(self, path: Path, expected_sha256: str):
        from tokenizers import Tokenizer
        path = Path(path)
        if not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError("A local pinned tokenizer asset is required")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256:
            raise ValueError("Tokenizer asset fingerprint mismatch")
        self._tokenizer = Tokenizer.from_file(str(path))
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()
        self.identity = "qwen3-embedding-reference:" + expected_sha256

    def count(self, text):
        return len(self._tokenizer.encode(text, add_special_tokens=False).ids)

    def spans(self, text):
        return self._tokenizer.encode(text, add_special_tokens=False).offsets


@dataclass(frozen=True)
class IndexProfile:
    mode: str = "v2"
    tokenizer: object | None = field(default=None, repr=False, compare=False)
    max_tokens: int = 900
    overlap_tokens: int = 135

    def __post_init__(self):
        if self.mode not in {"v2", "structured-token-v1"}:
            raise ValueError("Unknown chunk profile")
        if self.mode != "v2" and self.tokenizer is None:
            raise ValueError("Token chunking requires an explicit local tokenizer")
        if type(self.max_tokens) is not int or self.max_tokens < 1 or type(self.overlap_tokens) is not int or not 0 <= self.overlap_tokens < self.max_tokens:
            raise ValueError("Invalid token chunk limits")

    @property
    def definition(self):
        if self.mode == "v2":
            return dict(LEGACY_PROFILE)
        from .chunk_candidates import CANDIDATE_PROFILE
        return {"version": "lexical-token-v1", "chunking": CANDIDATE_PROFILE,
                "counter": self.tokenizer.identity, "counter_is_provider_exact": False,
                "tokenizer": TOKEN_PROFILE, "max_tokens": self.max_tokens,
                "overlap_tokens": self.overlap_tokens,
                "document_input": "title-section-body", "pg_config": "simple"}

    @property
    def hash(self):
        return hashlib.sha256(json.dumps(self.definition, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    @staticmethod
    def embedding_input(title, section_path, text):
        return "\n".join([title, *section_path, text])

    def chunks(self, document, kind):
        if self.mode == "v2":
            if kind == "MARKDOWN":
                return chunk_markdown(document["text"], headings=document["headings"], max_chars=1800)
            return chunk_pdf(document, max_chars=1800)
        from .chunk_candidates import chunk_markdown_candidate, chunk_pdf_candidate
        prefix = lambda path: "\n".join([document["title"], *path]) + "\n"
        options = {"max_tokens": self.max_tokens, "overlap_tokens": self.overlap_tokens, "prefix_for": prefix}
        if kind == "MARKDOWN":
            return chunk_markdown_candidate(document["text"], self.tokenizer, headings=document["headings"], **options)
        return chunk_pdf_candidate(document, self.tokenizer, **options)
