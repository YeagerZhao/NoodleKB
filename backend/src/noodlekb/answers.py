"""One bounded chat/completions request; credentials and provider errors stay private."""
from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import json
import math
from time import perf_counter
from urllib.parse import urlsplit

import httpx


class AnswerError(RuntimeError):
    def __init__(self, code):
        self.code = code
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
            or type(self.timeout_seconds) not in (int, float)
            or not math.isfinite(self.timeout_seconds) or not 0 < self.timeout_seconds <= 120):
            raise AnswerError("answer_invalid_configuration")

    @property
    def profile_hash(self):
        public = {"model": self.model, "provider": self.provider_id,
                  "endpoint_hash": hashlib.sha256(self.base_url.rstrip("/").encode()).hexdigest(),
                  "input_limit": self.input_token_limit, "max_output": self.max_output_tokens,
                  "temperature": 0, "thinking": "disabled" if self.provider_id == "deepseek" else "provider_default"}
        return hashlib.sha256(json.dumps(public, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class AnswerResult:
    payload: dict
    usage: dict | str
    elapsed_seconds: float
    model: str


class AnswerClient:
    def __init__(self, config: AnswerConfig, *, transport: httpx.BaseTransport | None = None):
        self.config = config
        self._transport = transport

    def generate(self, messages: list[dict], *, before_send: Callable[[], object]) -> AnswerResult:
        if (not isinstance(messages, list) or not messages or len(messages) > 4
            or any(not isinstance(m, dict) or set(m) != {"role", "content"}
                   or m["role"] not in {"system", "user"} or not isinstance(m["content"], str)
                   or not m["content"].strip() for m in messages)
            or sum(len(m["content"].encode("utf-8")) for m in messages) > 1024 * 1024):
            raise AnswerError("answer_invalid_input")
        try:
            if before_send() is False:
                raise PermissionError
        except Exception:
            raise AnswerError("answer_not_authorized") from None
        body = {"model": self.config.model, "messages": messages, "temperature": 0,
                "max_tokens": self.config.max_output_tokens, "stream": False,
                "response_format": {"type": "json_object"}}
        if self.config.provider_id == "deepseek":
            body["thinking"] = {"type": "disabled"}
        started = perf_counter()
        try:
            with httpx.Client(transport=self._transport, timeout=self.config.timeout_seconds,
                              follow_redirects=False, trust_env=True, verify=True) as client:
                response = client.post(self.config.base_url.rstrip("/") + "/chat/completions",
                                       headers={"Authorization": "Bearer " + self.config.api_key}, json=body)
        except httpx.TimeoutException:
            raise AnswerError("answer_timeout") from None
        except Exception:
            raise AnswerError("answer_transport_error") from None
        elapsed = perf_counter() - started
        if not 200 <= response.status_code < 300:
            raise AnswerError("answer_provider_http_error")
        try:
            if len(response.content) > 1024 * 1024:
                raise ValueError
            data = response.json()
            choices = data["choices"]
            if not isinstance(choices, list) or len(choices) != 1:
                raise ValueError
            choice = choices[0]
            if choice.get("finish_reason") not in (None, "stop"):
                raise ValueError
            if choice["message"].get("tool_calls") or choice["message"].get("refusal"):
                raise ValueError
            payload = json.loads(choice["message"]["content"])
            model = data.get("model", self.config.model)
            if not isinstance(payload, dict) or not isinstance(model, str) or not model.strip():
                raise ValueError
            usage = data.get("usage")
            if usage is None:
                usage = "unknown"
            if usage != "unknown" and not isinstance(usage, dict):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError, UnicodeError):
            raise AnswerError("answer_invalid_response") from None
        return AnswerResult(payload, usage, elapsed, model)
