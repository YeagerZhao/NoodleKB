"""Explicit-endpoint adapters for bounded experiments; never infer an endpoint or retry."""
from dataclasses import dataclass, field
import math
from time import perf_counter
from urllib.parse import urlsplit

import httpx

from noodlekb.embeddings import EmbeddingClient, EmbeddingConfig, EmbeddingError, EmbeddingResult
if __package__:
    from .rag_experiment_state import digest
else:
    from rag_experiment_state import digest


def upper_tokens(text):
    """Conservative UTF-8 byte bound, not the provider's tokenizer or billed usage."""
    return len(text.encode("utf-8")) + 1


def known_price(value):
    try:
        price = float(value)
    except (TypeError, ValueError):
        raise ValueError("experiment_price_required") from None
    if not math.isfinite(price) or price <= 0:
        raise ValueError("experiment_price_required")
    return price


def endpoint_hash(endpoint):
    target = urlsplit(endpoint)
    if (target.scheme != "https" or not target.hostname or target.username or target.password
            or target.query or target.fragment or "\\" in endpoint or any(c.isspace() for c in endpoint)):
        raise ValueError("experiment_invalid_endpoint")
    return digest({"scheme": "https", "host": target.hostname, "port": target.port or 443,
                   "path": target.path.rstrip("/")})


class NativeEmbeddingClient(EmbeddingClient):
    """config.base_url is the complete, independently authorized DashScope native endpoint."""
    def embed(self, texts, *, before_send, purpose="document"):
        if (purpose not in {"query", "document"} or not isinstance(texts, (list, tuple))
                or not 1 <= len(texts) <= 10
                or any(not isinstance(t, str) or not t.strip() or len(t) > self.config.max_input_chars for t in texts)):
            raise EmbeddingError("embedding_invalid_input")
        try:
            if before_send() is False:
                raise PermissionError
        except Exception:
            raise EmbeddingError("embedding_not_authorized") from None
        started = perf_counter()
        try:
            with httpx.Client(transport=self._transport, timeout=30.0, follow_redirects=False, trust_env=True) as client:
                response = client.post(self.config.base_url, headers={"Authorization": "Bearer " + self.config.api_key},
                    json={"model": self.config.model, "input": {"texts": list(texts)},
                          "parameters": {"dimension": self.config.dimensions, "text_type": purpose, "output_type": "dense"}})
        except httpx.TimeoutException:
            raise EmbeddingError("embedding_timeout") from None
        except Exception:
            raise EmbeddingError("embedding_transport_error") from None
        if not 200 <= response.status_code < 300:
            raise EmbeddingError("embedding_provider_http_error")
        try:
            payload = response.json()
            data = payload["output"]["embeddings"]
            converted = {"data": [{"index": item["text_index"], "embedding": item["embedding"]} for item in data],
                         "usage": payload.get("usage", "unknown")}
            vectors, usage = self._validate_response(converted, len(texts))
        except (ValueError, KeyError, TypeError):
            raise EmbeddingError("embedding_invalid_response") from None
        return EmbeddingResult(vectors, usage, perf_counter() - started, self.config.model)


class ExperimentEmbedding:
    def __init__(self, config, *, protocol, budget, price, transport=None):
        if protocol not in {"compatible", "dashscope-native"}:
            raise ValueError("experiment_invalid_protocol")
        self.config, self.protocol, self.budget = config, protocol, budget
        self.price = known_price(price)
        self.client = (EmbeddingClient if protocol == "compatible" else NativeEmbeddingClient)(config, transport=transport)

    def profile(self, purpose):
        endpoint = self.config.base_url.rstrip("/") + "/embeddings" if self.protocol == "compatible" else self.config.base_url
        return {"production_profile_hash": self.config.profile_hash, "endpoint_hash": endpoint_hash(endpoint),
                "provider": self.config.provider_id, "model": self.config.model, "dimensions": self.config.dimensions,
                "distance": "true-cosine", "protocol": self.protocol,
                "input_role": purpose if self.protocol == "dashscope-native" else "unspecified",
                "template": "plain-v1" if purpose == "query" else "title-section-body-v1",
                "chunk_profile": self.config.chunk_profile}

    def estimate(self, texts):
        if any(upper_tokens(text) > 8192 for text in texts):
            raise ValueError("experiment_embedding_input_token_guard")
        return sum(map(upper_tokens, texts)) * self.price / 1_000_000

    def embed(self, texts, *, purpose, authorize):
        cost = self.estimate(texts)
        event, started = None, None
        profile = self.profile(purpose)
        def before_send():
            nonlocal event, started
            authorize()
            event = self.budget.reserve("embedding", document_inputs=len(texts) if purpose == "document" else 0,
                estimated_yuan=cost, fingerprint=digest({"profile": profile, "input": texts}),
                profile_id=self.config.profile_hash, new_profile=self.protocol != "compatible")
            started = perf_counter()
            authorize()
            return True
        try:
            result = self.client.embed(texts, purpose=purpose, before_send=before_send)
        except Exception as error:
            if event:
                self.budget.finish(event, seconds=perf_counter() - started,
                                   error=error.code if isinstance(error, EmbeddingError) else "experiment_request_failed")
            raise
        self.budget.finish(event, seconds=perf_counter() - started, usage=result.usage)
        authorize()
        return result


@dataclass(frozen=True)
class RerankConfig:
    endpoint: str = field(repr=False)
    api_key: str = field(repr=False)
    model: str = "qwen3-rerank"
    max_input_tokens: int = 4000

    def __post_init__(self):
        endpoint_hash(self.endpoint)
        if not self.api_key or any(c in self.api_key for c in "\r\n") or not self.model or self.max_input_tokens != 4000:
            raise ValueError("experiment_rerank_configuration_invalid")

    @property
    def fingerprint(self):
        return {"endpoint_hash": endpoint_hash(self.endpoint), "model": self.model,
                "protocol": "dashscope-native", "input_template": "title-section-body-v1",
                "max_input_tokens": self.max_input_tokens, "truncation": "reject"}


class ExperimentRerank:
    def __init__(self, config, *, budget, price, transport=None, final_reserve=20,
                 token_counter=None, token_counter_identity="utf8-byte-upper-bound"):
        self.token_counter = token_counter or upper_tokens
        self.guard_profile = {"guard_counter": token_counter_identity, "counter_is_provider_exact": False}
        self.config, self.budget, self.price = config, budget, known_price(price)
        self.transport, self.final_reserve = transport, final_reserve

    def rerank(self, query, candidates, *, authorize):
        if not 1 <= len(candidates) <= 40 or len({c["chunk_id"] for c in candidates}) != len(candidates):
            raise ValueError("experiment_rerank_pool_invalid")
        texts = [c["input"] for c in candidates]
        if any(self.token_counter(query) + self.token_counter(text) > self.config.max_input_tokens for text in texts):
            raise ValueError("experiment_rerank_input_token_guard")
        authorize()
        cost = sum(upper_tokens(query) + upper_tokens(t) for t in texts) * self.price / 1_000_000
        profile = self.config.fingerprint | self.guard_profile
        fingerprint = digest({"profile": profile, "query": query,
                              "pool": [(c["chunk_id"], c["input"]) for c in candidates]})
        event = self.budget.reserve("rerank", pairs=len(texts), estimated_yuan=cost, fingerprint=fingerprint,
            reserve_attempts=self.final_reserve, reserve_pairs=self.final_reserve * 40,
            profile_id=digest(self.config.fingerprint))
        started = perf_counter()
        try:
            authorize()
            with httpx.Client(transport=self.transport, timeout=30.0, follow_redirects=False, trust_env=True) as client:
                response = client.post(self.config.endpoint, headers={"Authorization": "Bearer " + self.config.api_key},
                    json={"model": self.config.model, "input": {"query": query, "documents": texts},
                          "parameters": {"top_n": len(texts), "return_documents": False}})
            if not 200 <= response.status_code < 300:
                raise ValueError("experiment_rerank_provider_http_error")
            payload = response.json()
            results = payload["output"]["results"]
            if not isinstance(results, list) or len(results) != len(candidates):
                raise ValueError("experiment_rerank_invalid_response")
            scores = {}
            for item in results:
                index, score = item["index"], item["relevance_score"]
                if (type(index) is not int or index not in range(len(candidates)) or index in scores
                        or type(score) not in (int, float) or not math.isfinite(score)):
                    raise ValueError("experiment_rerank_invalid_response")
                scores[index] = float(score)
            ranking = [{**candidates[i], "rerank_score": scores[i]} for i in sorted(scores,
                key=lambda i: (-scores[i], candidates[i]["chunk_id"]))]
        except Exception as error:
            code = str(error) if isinstance(error, ValueError) and str(error).startswith("experiment_") else "experiment_rerank_failed"
            self.budget.finish(event, seconds=perf_counter()-started, error=code)
            raise ValueError(code) from None
        self.budget.finish(event, seconds=perf_counter()-started, usage=payload.get("usage", "unknown"))
        authorize()  # Permission/version errors are fatal, never a usable fallback.
        return {"ranking": ranking, "fingerprint": fingerprint, "profile": profile,
                "elapsed_seconds": perf_counter()-started, "usage": payload.get("usage", "unknown")}
