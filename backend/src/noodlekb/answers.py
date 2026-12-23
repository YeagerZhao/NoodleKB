"""Bounded chat/completions with one transient retry; credentials and provider errors stay private."""
from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import json
import math
from urllib.parse import urlsplit

import httpx

from .provider_http import ProviderFailure, ProviderHTTPClient, post_json, response_failure


def token_counts(value):
    # Never copy arbitrary provider fields from an otherwise malformed reply.
    if not isinstance(value, dict):
        return "unknown"
    fields = ("prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens",
              "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
    counts = {k: value[k] for k in fields if type(value.get(k)) is int and value[k] >= 0}
    for group in ("prompt_tokens_details", "completion_tokens_details"):
        details = value.get(group)
        if isinstance(details, dict):
            safe = {k: details[k] for k in ("cached_tokens", "reasoning_tokens", "image_tokens", "text_tokens")
                    if type(details.get(k)) is int and details[k] >= 0}
            if safe:
                counts[group] = safe
    return counts or "unknown"


class AnswerError(RuntimeError):
    def __init__(self, code, failure: ProviderFailure | None = None, *, response_issue=None, usage="unknown"):
        self.code, self.failure = code, failure
        self.response_issue = response_issue
        self.usage = usage
        super().__init__(code)


@dataclass(frozen=True)
class AnswerConfig:
    api_key: str = field(repr=False)
    base_url: str = field(repr=False)
    model: str = ""
    provider_id: str = "openai-compatible"
    input_token_limit: int = 16000
    max_output_tokens: int = 1200
    timeout_seconds: float = 45.0
    review_max_output_tokens: int | None = None
    draft_max_output_tokens: int | None = field(default=None, kw_only=True)

    def __post_init__(self):
        try:
            url = urlsplit(self.base_url)
            valid = (url.scheme == "https" and url.hostname and url.username is None
                     and url.password is None and not url.query and not url.fragment
                     and url.port != 0 and not any(c.isspace() for c in self.base_url)
                     and "\\" not in self.base_url)
        except (ValueError, TypeError, AttributeError):
            valid = False
        if (not valid or not isinstance(self.api_key, str) or not self.api_key.strip()
            or any(c in self.api_key for c in "\r\n")
            or any(not isinstance(v, str) or not v.strip() for v in (self.model, self.provider_id))
            or type(self.input_token_limit) is not int or self.input_token_limit < 1024
            or type(self.max_output_tokens) is not int or not 1 <= self.max_output_tokens < self.input_token_limit
            or any(limit is not None and (type(limit) is not int or not 1 <= limit < self.input_token_limit)
                   for limit in (self.review_max_output_tokens, self.draft_max_output_tokens))
            or type(self.timeout_seconds) not in (int, float)
            or not math.isfinite(self.timeout_seconds) or not 0 < self.timeout_seconds <= 120):
            raise AnswerError("answer_invalid_configuration")

    @property
    def profile_hash(self):
        public = {"model": self.model, "provider": self.provider_id,
                  "endpoint_hash": hashlib.sha256(self.base_url.rstrip("/").encode()).hexdigest(),
                  "input_limit": self.input_token_limit, "max_output": self.max_output_tokens,
                  "temperature": 0, "thinking": "disabled" if self.provider_id == "deepseek" else "provider_default"}
        if self.review_max_output_tokens is not None and self.provider_id == "deepseek" and self.model == "deepseek-flash":
            public["review_max_output"] = self.review_max_output_tokens
        if self.draft_max_output_tokens is not None and self.draft_max_output_tokens != self.max_output_tokens:
            public["draft_max_output"] = self.draft_max_output_tokens
        return hashlib.sha256(json.dumps(public, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class AnswerResult:
    payload: dict
    usage: dict | str
    elapsed_seconds: float
    model: str


class AnswerClient:
    supports_physical_send_budget = True

    def __init__(self, config: AnswerConfig, *, transport: httpx.BaseTransport | None = None,
                 http_client: ProviderHTTPClient | None = None):
        if transport is not None and http_client is not None:
            raise AnswerError("answer_invalid_configuration")
        self.config = config
        self._http_client = http_client if http_client is not None else ProviderHTTPClient(transport=transport)
        self._owns_http_client = http_client is None
        self._transport = self._http_client.transport

    @property
    def parallel_safe(self):
        """Default HTTP pool is safe; injected transports must explicitly opt in."""
        return self._transport is None or getattr(self._transport, "parallel_safe", False) is True

    @property
    def supports_review_reasoning(self):
        return self.config.provider_id == "deepseek" and self.config.model == "deepseek-flash"

    @property
    def review_output_limit(self):
        return self.config.review_max_output_tokens or self.config.max_output_tokens

    def close(self):
        if self._owns_http_client:
            self._http_client.close()

    def generate(self, messages: list[dict], *, before_send: Callable[[], object],
                 review_reasoning: bool = False, output_limit: int | None = None) -> AnswerResult:
        if (not isinstance(messages, list) or not messages or len(messages) > 4
            or any(not isinstance(m, dict) or set(m) != {"role", "content"}
                   or m["role"] not in {"system", "user"} or not isinstance(m["content"], str)
                   or not m["content"].strip() for m in messages)
            or sum(len(m["content"].encode("utf-8")) for m in messages) > 1024 * 1024):
            raise AnswerError("answer_invalid_input")
        config = self.config
        body = {"model": config.model, "messages": messages, "temperature": 0,
                "max_tokens": config.max_output_tokens, "stream": False,
                "response_format": {"type": "json_object"}}
        if review_reasoning and self.supports_review_reasoning:
            body.pop("temperature")
            body.update(thinking={"type": "enabled"}, reasoning_effort="low", max_tokens=self.review_output_limit)
        elif config.provider_id == "deepseek":
            body["thinking"] = {"type": "disabled"}
        if output_limit is not None:
            ceiling = body["max_tokens"] if review_reasoning else config.draft_max_output_tokens or config.max_output_tokens
            if type(output_limit) is not int or not 1 <= output_limit <= ceiling:
                raise AnswerError("answer_invalid_input")
            body["max_tokens"] = output_limit
        try:
            sent = post_json(config.base_url.rstrip("/") + "/chat/completions",
                headers={"Authorization": "Bearer " + config.api_key}, json=body,
                timeout_seconds=config.timeout_seconds, before_send=before_send,
                provider_id=config.provider_id, model=config.model, http_client=self._http_client)
        except ProviderFailure as failure:
            raise AnswerError("answer_" + failure.code_suffix, failure) from None
        response = sent.response
        # Keep only a fixed reason, never the response or provider-supplied text.
        issue = "envelope"
        failure_usage = "unknown"
        try:
            if len(response.content) > 1024 * 1024:
                raise ValueError
            data = response.json()
            if isinstance(data, dict):
                failure_usage = sent.usage(token_counts(data.get("usage")))
            choices = data["choices"]
            if not isinstance(choices, list) or len(choices) != 1:
                raise ValueError
            choice = choices[0]
            if choice.get("finish_reason") not in (None, "stop"):
                issue = "length" if choice.get("finish_reason") == "length" else "stop_reason"
                raise ValueError
            if choice["message"].get("tool_calls") or choice["message"].get("refusal"):
                issue = "refusal" if choice["message"].get("refusal") else "tool_calls"
                raise ValueError
            content = choice["message"]["content"]
            if not isinstance(content, str):
                raise ValueError
            issue = "content_json"
            payload = json.loads(content)
            if not isinstance(payload, dict):
                raise ValueError
            issue = "envelope"
            model = data.get("model", config.model)
            if not isinstance(model, str) or not model.strip():
                raise ValueError
            usage = data.get("usage")
            if usage is None:
                usage = "unknown"
            if usage != "unknown" and not isinstance(usage, dict):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError, UnicodeError):
            raise AnswerError("answer_invalid_response", response_failure(response,
                provider_id=config.provider_id, model=config.model, attempts=sent.attempts),
                response_issue=issue, usage=failure_usage) from None
        return AnswerResult(payload, sent.usage(usage), sent.elapsed_seconds, model)
