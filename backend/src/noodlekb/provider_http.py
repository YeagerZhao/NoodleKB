"""Two-send HTTP boundary; permission and one timeout budget apply to both sends."""
from collections.abc import Callable
from concurrent.futures import CancelledError
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import math
import re
import ssl
from threading import Condition
from time import monotonic, sleep, time

import httpx

from .errors import KnowledgeError


_LABELS = {
    "balance": "余额不足或计费阻断", "quota": "额度限制", "authentication": "鉴权或访问权限失败",
    "invalid_request": "请求参数无效", "not_found": "地址或模型不存在", "rate_limited": "临时限流",
    "unavailable": "提供方暂时不可用", "timeout": "请求超时", "connection": "连接故障",
    "tls": "TLS证书或配置错误", "transport": "传输或客户端配置错误",
    "invalid_response": "响应格式无效", "http_error": "提供方HTTP错误",
    "not_authorized": "本次发送未获许可", "unknown": "调用失败",
}


def _identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", value) else "unknown"


class ProviderFailure(RuntimeError):
    """Safe metadata only: never retain provider messages, responses or requests."""
    def __init__(self, category, *, provider_id, model, status=None, attempts=0, request_id=None):
        self.category = category if category in _LABELS else "unknown"
        self.provider_id, self.model = _identifier(provider_id), _identifier(model)
        self.status, self.attempts = status, attempts
        self.request_id = (request_id if isinstance(request_id, str) and
                           re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", request_id) else None)
        super().__init__(self.category)

    @property
    def code_suffix(self):
        if self.category in {"timeout", "not_authorized"}:
            return self.category
        return "provider_http_error" if self.status is not None else "transport_error"


def response_failure(response, *, provider_id, model, attempts, category="invalid_response"):
    return ProviderFailure(category, provider_id=provider_id, model=model,
                           status=response.status_code, attempts=attempts,
                           request_id=response.headers.get("x-request-id"))


def public_error_message(error, stage):
    """Format only trusted stage text and allowlisted provider metadata."""
    failure = getattr(error, "failure", None)
    if not isinstance(failure, ProviderFailure):
        code = getattr(error, "code", "")
        category = next((key for key in ("not_authorized", "timeout", "invalid_response")
                         if isinstance(code, str) and code.endswith("_" + key)), "unknown")
        failure = ProviderFailure(category, provider_id="unknown", model="unknown")
    status = str(failure.status) if failure.status is not None else "无"
    return (f"{stage}失败（提供方={failure.provider_id}；模型={failure.model}；"
            f"分类={_LABELS[failure.category]}；HTTP={status}；尝试={failure.attempts}）。")


@dataclass(frozen=True)
class ProviderResponse:
    response: httpx.Response
    attempts: int
    elapsed_seconds: float

    def usage(self, actual):
        # The first send might have been billed even if it never returned usage.
        return actual if self.attempts == 1 else "unknown"


def _http_category(response, provider_id):
    status = response.status_code
    code = None
    # Inspect exact documented codes, never free-form message/body substrings.
    if len(response.content) <= 64 * 1024:
        try:
            data = response.json()
            if isinstance(data, dict):
                error = data.get("error", data)
                if isinstance(error, dict):
                    code = error.get("code")
        except (ValueError, UnicodeError):
            pass
    if status == 402 or (provider_id in {"dashscope", "aliyun", "model-studio"}
                         and code in ("Arrearage", "isv.OUT_OF_SERVICE")):
        return "balance"
    # Alibaba uses these for both TPM limits and exhausted allocations. Neither
    # establishes overdue billing; do not retry an ambiguous allocation failure.
    if provider_id in {"dashscope", "aliyun", "model-studio"} and code in ("Throttling.AllocationQuota", "insufficient_quota"):
        return "quota"
    if (status == 429 and provider_id in {"openai", "openai-compatible"}
            and code == "insufficient_quota"):
        return "quota"
    if status in (401, 403):
        return "authentication"
    if status == 400:
        return "invalid_request"
    if status == 404:
        return "not_found"
    if status == 429:
        return "rate_limited"
    return "unavailable" if status in (502, 503, 504) else "http_error"


def _transport_category(error):
    cause = error
    for _ in range(8):
        if isinstance(cause, ssl.SSLError):
            return "tls"
        cause = cause.__cause__ or cause.__context__
        if cause is None:
            break
    if isinstance(error, httpx.TimeoutException):
        return "timeout"
    if isinstance(error, httpx.NetworkError):
        return "connection"
    if isinstance(error, httpx.RemoteProtocolError):
        return "invalid_response"
    return "transport"


def _retry_delay(response):
    if response is None:
        return 0.2
    raw = response.headers.get("Retry-After")
    if raw is None:
        return 0.2
    try:
        delay = float(raw)
    except ValueError:
        try:
            delay = parsedate_to_datetime(raw).timestamp() - time()
        except (ValueError, TypeError, OverflowError):
            return 0.2
    # Never shorten a valid long provider instruction just to send a retry.
    if not math.isfinite(delay) or delay < 0:
        return 0.2
    return delay if delay <= 1.0 else None


class ProviderHTTPClient:
    """One lazily created HTTPX pool, owned by a service-scoped provider client.

    A lease covers the entire bounded call, including its retry. Closing prevents
    new leases and waits for in-flight calls before closing the pool once.
    """
    def __init__(self, *, transport=None):
        self.transport = transport
        self._condition = Condition()
        self._client = None
        self._active = 0
        self._closed = False

    @contextmanager
    def lease(self, timeout):
        with self._condition:
            if self._closed:
                raise RuntimeError("provider client is closed")
            if self._client is None:
                # Preserve system certificates/proxies and never follow redirects.
                self._client = httpx.Client(transport=self.transport, timeout=timeout,
                    follow_redirects=False, trust_env=True, verify=True)
            client = self._client
            self._active += 1
        try:
            yield client
        finally:
            with self._condition:
                self._active -= 1
                self._condition.notify_all()

    def close(self):
        with self._condition:
            self._closed = True
            while self._active:
                self._condition.wait()
            if self._client is not None:
                try:
                    self._client.close()
                finally:
                    self._client = None


def post_json(url, *, headers, json, timeout_seconds, before_send: Callable,
              provider_id, model, transport=None, http_client=None, permission_errors=()):
    """At most two sends, a <=1s wait, fresh permission before every actual send.

    httpx timeouts are phase limits; each phase receives only the remaining
    overall budget. No second send starts after the shared deadline.
    """
    started = monotonic()
    pool = http_client if http_client is not None else ProviderHTTPClient(transport=transport)
    with ExitStack() as stack:
        if http_client is None:
            # Direct callers own a temporary pool; retries still share it.
            stack.callback(pool.close)
        return _post_json(url, headers=headers, json=json, timeout_seconds=timeout_seconds,
            before_send=before_send, provider_id=provider_id, model=model,
            permission_errors=permission_errors, pool=pool, stack=stack, started=started)


def _post_json(url, *, headers, json, timeout_seconds, before_send, provider_id, model,
               permission_errors, pool, stack, started):
    deadline = started + timeout_seconds
    client = None
    attempts = 0
    last = None
    for _ in range(2):
        if monotonic() >= deadline:
            raise last or ProviderFailure("timeout", provider_id=provider_id, model=model, attempts=attempts)
        try:
            allowed = before_send()
        except (KnowledgeError, CancelledError, *permission_errors):
            raise
        except Exception:
            raise ProviderFailure("not_authorized", provider_id=provider_id, model=model, attempts=attempts) from None
        if allowed is False:
            raise ProviderFailure("not_authorized", provider_id=provider_id, model=model, attempts=attempts) from None
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise last or ProviderFailure("timeout", provider_id=provider_id, model=model, attempts=attempts)
        response = None
        try:
            if client is None:
                client = stack.enter_context(pool.lease(remaining))
            # Lazy initialization is part of the same timeout budget.
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise httpx.TimeoutException("request budget exhausted")
            reserve = getattr(before_send, "reserve_physical_send", None)
            if reserve is not None:
                reserve()
            attempts += 1
            response = client.post(url, headers=headers, json=json, timeout=remaining)
        except (CancelledError, KnowledgeError):
            raise
        except Exception as error:
            category = _transport_category(error)
            last = ProviderFailure(category, provider_id=provider_id, model=model, attempts=attempts)
            retry = category in {"timeout", "connection"} and attempts > 0
        else:
            if 200 <= response.status_code < 300:
                finished = monotonic()
                if finished >= deadline:
                    # A phase timeout cannot hard-interrupt synchronous IO; reject
                    # a late result once control returns, without another send.
                    raise response_failure(response, provider_id=provider_id, model=model,
                                           attempts=attempts, category="timeout") from None
                return ProviderResponse(response, attempts, finished - started)
            category = _http_category(response, provider_id)
            last = response_failure(response, provider_id=provider_id, model=model, attempts=attempts, category=category)
            retry = category in {"rate_limited", "unavailable"}
        if not retry or attempts >= 2:
            raise last from None
        delay = _retry_delay(response)
        if delay is None or deadline - monotonic() <= delay:
            raise last from None
        sleep(delay)
    raise last from None
