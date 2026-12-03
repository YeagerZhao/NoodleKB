"""Bounded OpenAI-compatible embeddings; callers own permission and total budget."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import hashlib
import json
import math
from time import perf_counter
from typing import Literal
from urllib.parse import urlsplit

import httpx


class EmbeddingError(RuntimeError):
    """Only a fixed code escapes; provider bodies and request details stay private."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class EmbeddingConfig:
    api_key: str = field(repr=False)
    base_url: str = field(repr=False)
    provider_id: str = "dashscope"
    model: str = "text-embedding-v4"
    dimensions: int = 1024
    input_version: str = "plain-v1"
    chunk_profile: str = "default"
    max_input_chars: int = 8192

    def __post_init__(self):
        try:
            target = urlsplit(self.base_url)
            valid_target = (
                target.scheme == "https" and bool(target.hostname)
                and target.username is None and target.password is None
                and not target.query and not target.fragment
                and target.port != 0
                and not any(char.isspace() for char in self.base_url)
                and "\\" not in self.base_url
            )
        except (TypeError, ValueError, AttributeError):
            valid_target = False
        public_fields = (self.provider_id, self.model, self.input_version, self.chunk_profile)
        if (
            not valid_target
            or not isinstance(self.api_key, str) or not self.api_key.strip()
            or any(char in self.api_key for char in "\r\n")
            or any(not isinstance(value, str) or not value.strip() for value in public_fields)
            or type(self.dimensions) is not int or self.dimensions != 1024
            or type(self.max_input_chars) is not int or self.max_input_chars <= 0
        ):
            raise EmbeddingError("embedding_invalid_configuration")

    @property
    def profile_hash(self) -> str:
        """Model/input identity, including a one-way endpoint identity, never the key."""
        target = urlsplit(self.base_url)
        endpoint = {"host": target.hostname, "port": target.port or 443, "path": target.path.rstrip("/")}
        profile = {
            "provider": self.provider_id, "model": self.model,
            "dimensions": self.dimensions, "distance": "cosine",
            "input_version": self.input_version, "chunk_profile": self.chunk_profile,
            "endpoint_hash": hashlib.sha256(json.dumps(endpoint, sort_keys=True).encode()).hexdigest(),
        }
        return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class EmbeddingResult:
    vectors: list[list[float]]
    usage: dict | Literal["unknown"]
    elapsed_seconds: float
    model: str


class EmbeddingClient:
    def __init__(self, config: EmbeddingConfig, *, transport: httpx.BaseTransport | None = None):
        self.config = config
        self._transport = transport

    def embed(
        self, texts: Sequence[str], *, before_send: Callable[[], object],
        purpose: Literal["document", "query"] = "document",
    ) -> EmbeddingResult:
        """One batch, no retries or truncation. Token limits need caller-side checking.

        The compatible protocol has no purpose parameter; document/query templates
        are caller-owned and must share the configured input-version identity.
        A callback returning False or raising prevents all network traffic.
        """
        if (
            purpose not in ("document", "query")
            or not isinstance(texts, Sequence) or isinstance(texts, (str, bytes))
            or not 1 <= len(texts) <= 10
            or any(not isinstance(text, str) or not text.strip() for text in texts)
        ):
            raise EmbeddingError("embedding_invalid_input")
        batch = list(texts)
        if any(len(text) > self.config.max_input_chars for text in batch):
            raise EmbeddingError("embedding_input_too_long")
        try:
            if before_send() is False:
                raise PermissionError
        except Exception:
            raise EmbeddingError("embedding_not_authorized") from None

        started = perf_counter()
        try:
            # Respect the user's network/certificate setup, including Windows
            # system proxies. TLS verification and redirect rejection stay on.
            with httpx.Client(
                transport=self._transport, timeout=30.0,
                follow_redirects=False, trust_env=True,
            ) as client:
                response = client.post(
                    self.config.base_url.rstrip("/") + "/embeddings",
                    headers={"Authorization": "Bearer " + self.config.api_key},
                    json={"model": self.config.model, "input": batch,
                          "dimensions": self.config.dimensions, "encoding_format": "float"},
                )
        except httpx.TimeoutException:
            raise EmbeddingError("embedding_timeout") from None
        except Exception:
            raise EmbeddingError("embedding_transport_error") from None
        elapsed = perf_counter() - started
        if not 200 <= response.status_code < 300:
            raise EmbeddingError("embedding_provider_http_error")
        try:
            payload = response.json()
        except (ValueError, UnicodeError):
            raise EmbeddingError("embedding_invalid_response") from None
        vectors, usage = self._validate_response(payload, len(batch))
        return EmbeddingResult(vectors, usage, elapsed, self.config.model)

    def _validate_response(self, payload: object, count: int) -> tuple[list[list[float]], dict | str]:
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise EmbeddingError("embedding_invalid_response")
        if "model" in payload and payload["model"] != self.config.model:
            raise EmbeddingError("embedding_model_mismatch")
        if len(payload["data"]) != count:
            raise EmbeddingError("embedding_invalid_response")
        vectors: dict[int, list[float]] = {}
        for item in payload["data"]:
            if not isinstance(item, dict):
                raise EmbeddingError("embedding_invalid_response")
            index, vector = item.get("index"), item.get("embedding")
            if type(index) is not int or index not in range(count) or index in vectors:
                raise EmbeddingError("embedding_invalid_response")
            if not isinstance(vector, list) or len(vector) != self.config.dimensions:
                raise EmbeddingError("embedding_dimension_mismatch")
            try:
                if any(type(value) not in (int, float) or not math.isfinite(value) for value in vector):
                    raise ValueError
                normalized = [float(value) for value in vector]
                if not any(normalized):
                    raise ValueError
            except (ValueError, TypeError, OverflowError):
                raise EmbeddingError("embedding_invalid_vector") from None
            vectors[index] = normalized
        usage = payload.get("usage", "unknown")
        if not isinstance(usage, dict) and usage != "unknown":
            raise EmbeddingError("embedding_invalid_response")
        return [vectors[index] for index in range(count)], usage
