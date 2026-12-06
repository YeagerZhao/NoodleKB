"""One explicit native qwen rerank request, with full-pool strict response validation."""
from dataclasses import dataclass, field
import hashlib
import json
import math
from urllib.parse import urlsplit

import httpx

from .provider_http import ProviderFailure, ProviderHTTPClient, post_json, response_failure


class RerankError(RuntimeError):
    def __init__(self, code, failure: ProviderFailure | None = None):
        self.code, self.failure = code, failure
        super().__init__(code)


@dataclass(frozen=True)
class RerankConfig:
    api_key: str = field(repr=False)
    endpoint: str = field(repr=False)
    model: str = "qwen3-rerank"
    max_input_tokens: int = 4000

    def __post_init__(self):
        try:
            url = urlsplit(self.endpoint)
            valid = (url.scheme == "https" and url.hostname and url.username is None and url.password is None
                     and not url.query and not url.fragment and url.port != 0
                     and not any(c.isspace() for c in self.endpoint) and "\\" not in self.endpoint)
        except (TypeError, ValueError, AttributeError):
            valid = False
        if (not valid or not isinstance(self.api_key, str) or not self.api_key.strip()
                or any(c in self.api_key for c in "\r\n") or not isinstance(self.model, str) or not self.model.strip()
                or type(self.max_input_tokens) is not int or self.max_input_tokens != 4000):
            raise RerankError("rerank_invalid_configuration")

    @property
    def profile_hash(self):
        profile = {"endpoint_hash": hashlib.sha256(self.endpoint.rstrip("/").encode()).hexdigest(),
                   "model": self.model, "protocol": "dashscope-native", "max_input_tokens": self.max_input_tokens,
                   "input_template": "title-section-body-v1", "truncation": "reject"}
        return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class RerankResult:
    order: list[int]
    scores: list[float]  # Document input order; response order is not trusted.
    usage: dict | str
    elapsed_seconds: float
    profile_hash: str


class RerankClient:
    def __init__(self, config, *, transport=None):
        self.config, self._transport = config, transport
        self._http_client = ProviderHTTPClient(transport=transport)

    @property
    def parallel_safe(self):
        """Default HTTP pool is safe; injected transports must explicitly opt in."""
        return self._transport is None or getattr(self._transport, "parallel_safe", False) is True

    def close(self):
        self._http_client.close()

    def rank(self, query, documents, *, before_send, token_counter=None):
        if (not isinstance(query, str) or not query.strip() or len(query) > 512
                or not isinstance(documents, list) or not 1 <= len(documents) <= 40
                or any(not isinstance(text, str) or not text.strip() for text in documents)):
            raise RerankError("rerank_invalid_input")
        counter = token_counter or (lambda text: len(text.encode("utf-8")))
        counts = [counter(text) for text in [query, *documents]]
        if any(type(count) is not int or count < 0 for count in counts):
            raise RerankError("rerank_invalid_counter")
        if any(counts[0] + value > self.config.max_input_tokens for value in counts[1:]):
            raise RerankError("rerank_input_too_long")
        config = self.config
        try:
            sent = post_json(config.endpoint, headers={"Authorization": "Bearer " + config.api_key},
                json={"model": config.model, "input": {"query": query, "documents": documents},
                      "parameters": {"top_n": len(documents), "return_documents": False}},
                timeout_seconds=30.0, before_send=before_send, provider_id="dashscope",
                model=config.model, http_client=self._http_client, permission_errors=(RerankError,))
        except ProviderFailure as failure:
            raise RerankError("rerank_" + failure.code_suffix, failure) from None
        response = sent.response
        try:
            payload = response.json()
            results = payload["output"]["results"]
            if not isinstance(results, list) or len(results) != len(documents):
                raise ValueError
            scores = {}
            for item in results:
                index, score = item["index"], item["relevance_score"]
                if (type(index) is not int or index not in range(len(documents)) or index in scores
                        or type(score) not in (int, float) or not math.isfinite(score)):
                    raise ValueError
                scores[index] = float(score)
            usage = payload.get("usage", "unknown")
            if not isinstance(usage, dict) and usage != "unknown":
                raise ValueError
        except (ValueError, KeyError, TypeError, OverflowError):
            raise RerankError("rerank_invalid_response", response_failure(response,
                provider_id="dashscope", model=config.model, attempts=sent.attempts)) from None
        return RerankResult(sorted(scores, key=lambda i: (-scores[i], i)), [scores[i] for i in range(len(documents))],
                            sent.usage(usage), sent.elapsed_seconds, config.profile_hash)
