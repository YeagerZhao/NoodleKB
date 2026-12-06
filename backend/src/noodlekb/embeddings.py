"""Bounded OpenAI-compatible embeddings; callers own permission and total budget."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import hashlib
import json
import math
from typing import Literal
from urllib.parse import urlsplit

import httpx

from .provider_http import ProviderFailure, ProviderHTTPClient, post_json, response_failure


class EmbeddingError(RuntimeError):
    """Only a fixed code escapes; provider bodies and request details stay private."""

    def __init__(self, code: str, failure: ProviderFailure | None = None):
        self.code, self.failure = code, failure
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
        self._http_client = ProviderHTTPClient(transport=transport)

    @property
    def parallel_safe(self):
        """Default HTTP pool is safe; injected transports must explicitly opt in."""
        return self._transport is None or getattr(self._transport, "parallel_safe", False) is True

    def close(self):
        self._http_client.close()

    def embed(
        self, texts: Sequence[str], *, before_send: Callable[[], object],
        purpose: Literal["document", "query"] = "document",
    ) -> EmbeddingResult:
        """One batch, at most one transient retry, no truncation. Token limits need caller-side checking.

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
        config = self.config
        try:
            sent = post_json(config.base_url.rstrip("/") + "/embeddings",
                headers={"Authorization": "Bearer " + config.api_key},
                json={"model": config.model, "input": batch,
                      "dimensions": config.dimensions, "encoding_format": "float"},
                timeout_seconds=30.0, before_send=before_send, provider_id=config.provider_id,
                model=config.model, http_client=self._http_client)
        except ProviderFailure as failure:
            raise EmbeddingError("embedding_" + failure.code_suffix, failure) from None
        response = sent.response
        try:
            payload = response.json()
        except (ValueError, UnicodeError):
            raise EmbeddingError("embedding_invalid_response", response_failure(response,
                provider_id=config.provider_id, model=config.model, attempts=sent.attempts)) from None
        try:
            vectors, usage = self._validate_response(payload, len(batch), config)
        except EmbeddingError as error:
            raise EmbeddingError(error.code, response_failure(response,
                provider_id=config.provider_id, model=config.model, attempts=sent.attempts)) from None
        return EmbeddingResult(vectors, sent.usage(usage), sent.elapsed_seconds, config.model)

    def _validate_response(self, payload: object, count: int, config=None) -> tuple[list[list[float]], dict | str]:
        config = config or self.config
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise EmbeddingError("embedding_invalid_response")
        if "model" in payload and payload["model"] != config.model:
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
            if not isinstance(vector, list) or len(vector) != config.dimensions:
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
