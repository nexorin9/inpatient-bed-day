"""单一 OpenAI-compatible 模型网关（真实 HTTP，业务层唯一入口）。

纪律（spec.md §5、task 10/32/37/38）：

* 协议只有一种：POST ``{base_url}/chat/completions``；换 provider 只改环境变量；
* 本模块**不 import 任何厂商 SDK**，只用 httpx 打标准 HTTP；
* 凭据（base_url / api_key / model）经 :func:`config.get_credential` 读取，
  缺失即明确报错；超时与并发上限读非凭据环境变量，带默认值；
* 错误分四类码：超时 / 连接失败 / 5xx / 结构化校验失败；**仅超时与 5xx 重试**，
  最多重试 2 次（含首次共 3 次），指数退避带抖动；
* 每次调用（含失败）产出 :class:`CallAudit`，经注入的 sink 落盘。
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

import httpx
from pydantic import BaseModel, ValidationError

from .. import config
from .audit import AuditSink, CallAudit, request_digest

__all__ = [
    "GatewayError",
    "Completion",
    "ModelGateway",
    "GATEWAY_TIMEOUT",
    "GATEWAY_CONNECTION",
    "GATEWAY_5XX",
    "GATEWAY_VALIDATION",
    "GATEWAY_4XX",
    "MAX_ATTEMPTS",
    "DEFAULT_MAX_CONCURRENCY",
]


# 四类主错误码 + 一个鉴权/其他 4xx 码（不可达降级用）
GATEWAY_TIMEOUT = "MODEL_TIMEOUT"
GATEWAY_CONNECTION = "MODEL_CONNECTION"
GATEWAY_5XX = "MODEL_HTTP_5XX"
GATEWAY_VALIDATION = "MODEL_SCHEMA_INVALID"
GATEWAY_4XX = "MODEL_HTTP_4XX"

#: 首次调用 + 最多 2 次重试
MAX_ATTEMPTS = 3
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_CONCURRENCY = 4
#: 退避基数（秒）；测试可注入更小值，指数为 2**(attempt-1) 并带抖动
RETRY_BASE_DELAY = 0.05

#: 可重试的错误码：只有超时与 5xx（task 37）
RETRYABLE_CODES = frozenset({GATEWAY_TIMEOUT, GATEWAY_5XX})


class GatewayError(RuntimeError):
    """网关失败。``code`` 为现场可读错误码，``retryable`` 标识是否值得重试。"""

    def __init__(
        self,
        code: str,
        message: str,
        hint: str = "",
        *,
        retryable: bool = False,
        attempt: int = 0,
        http_status: int | None = None,
        audit: CallAudit | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint
        self.retryable = retryable
        self.attempt = attempt
        self.http_status = http_status
        self.audit = audit

    def __str__(self) -> str:
        base = f"[{self.code}] {super().__str__()}"
        return f"{base}｜排查：{self.hint}" if self.hint else base


@dataclass
class Completion:
    """一次成功的结构化输出：校验后的数据 + 调用审计。"""

    data: dict
    audit: CallAudit

    @property
    def model(self) -> str:
        return self.audit.model


class ModelGateway:
    """OpenAI-compatible 单一网关。

    ``client`` 可注入 ``httpx.AsyncClient``（测试用 ``MockTransport`` 作数据层替身）；
    不注入则创建真实客户端走 HTTP。业务代码只依赖本类接口。
    """

    def __init__(
        self,
        *,
        environ: Mapping[str, str] | None = None,
        client: httpx.AsyncClient | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        max_concurrency: int | None = None,
        audit_sink: AuditSink | None = None,
        retry_base_delay: float = RETRY_BASE_DELAY,
        sleep: Callable[[float], Any] | None = None,
    ) -> None:
        env = environ if environ is not None else os.environ
        self.base_url = (base_url or config.get_credential("MODEL_BASE_URL", env)).rstrip("/")
        self.api_key = api_key or config.get_credential("MODEL_API_KEY", env)
        self.model = model or config.get_credential("MODEL_NAME", env)
        raw_timeout = (
            timeout
            if timeout is not None
            else float(config.expand_env("${MODEL_TIMEOUT_SECONDS:30}", env))
        )
        raw_concurrency = (
            max_concurrency
            if max_concurrency is not None
            else int(config.expand_env("${MODEL_MAX_CONCURRENCY:4}", env))
        )
        self.timeout = float(raw_timeout)
        self.max_concurrency = max(1, int(raw_concurrency))
        self._client = client
        self._owns_client = client is None
        self._audit_sink = audit_sink
        self._retry_base_delay = retry_base_delay
        self._sleep = sleep or asyncio.sleep
        self._semaphore: asyncio.Semaphore | None = None

    # ------------------------------------------------------------------
    # 公开接口
    # ------------------------------------------------------------------
    @property
    def endpoint(self) -> str:
        """完整协议端点；base_url 可带或不带 /v1。"""
        return self.base_url if self.base_url.endswith("/chat/completions") else f"{self.base_url}/chat/completions"

    async def complete(
        self,
        *,
        task: str,
        messages: list[dict[str, str]],
        schema: type[BaseModel],
        schema_version: str = "",
    ) -> Completion:
        """按固定 schema 调一次模型，返回校验后的结构化输出。

        校验失败直接抛 ``GatewayError(GATEWAY_VALIDATION)``，**不重试、不补字段**。
        """
        payload: dict[str, object] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        digest = request_digest(payload)
        sem = self._get_semaphore()
        async with sem:
            attempt = 0
            while True:
                attempt += 1
                started = time.perf_counter()
                audit = CallAudit(
                    model=self.model,
                    task=task,
                    elapsed_ms=0.0,
                    prompt_tokens=0,
                    completion_tokens=0,
                    request_digest=digest,
                    validation_result="fail",
                    schema_version=schema_version,
                    attempts=attempt,
                )
                try:
                    body = await self._post(payload)
                    data = _extract_json_object(body)
                    validated = schema.model_validate(data)
                except GatewayError as exc:
                    audit.error_code = exc.code
                    audit.http_status = exc.http_status
                    audit.elapsed_ms = _elapsed_ms(started)
                    exc.audit = audit
                    self._emit(audit)
                    if exc.retryable and attempt < MAX_ATTEMPTS:
                        await self._backoff(attempt)
                        continue
                    raise
                except (ValidationError, ValueError, KeyError) as exc:
                    audit.error_code = GATEWAY_VALIDATION
                    audit.elapsed_ms = _elapsed_ms(started)
                    self._emit(audit)
                    err = GatewayError(
                        GATEWAY_VALIDATION,
                        f"结构化校验失败：{exc}",
                        "模型输出不符合固定 schema，该文本段进 unparsed，不猜不改数",
                        attempt=attempt,
                        audit=audit,
                    )
                    raise err from exc

                usage = body.get("usage") or {}
                audit.prompt_tokens = int(usage.get("prompt_tokens") or 0)
                audit.completion_tokens = int(usage.get("completion_tokens") or 0)
                audit.validation_result = "pass"
                audit.elapsed_ms = _elapsed_ms(started)
                self._emit(audit)
                return Completion(data=validated.model_dump(mode="json"), audit=audit)

    async def aclose(self) -> None:
        """关闭自建客户端；注入的客户端由调用方负责。"""
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------
    # 内部实现
    # ------------------------------------------------------------------
    def _get_semaphore(self) -> asyncio.Semaphore:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self.max_concurrency)
        return self._semaphore

    def _emit(self, audit: CallAudit) -> None:
        if self._audit_sink is not None:
            self._audit_sink(audit)

    async def _backoff(self, attempt: int) -> None:
        """指数退避 + 抖动：第 1 次重试 ~base，第 2 次 ~2*base。"""
        delay = self._retry_base_delay * (2 ** (attempt - 1))
        jitter = random.uniform(0, delay * 0.2)
        await self._sleep(delay + jitter)

    async def _post(self, payload: Mapping[str, object]) -> dict:
        client = self._client
        if client is None:
            client = httpx.AsyncClient(timeout=httpx.Timeout(self.timeout))
            self._client = client
            self._owns_client = True
        try:
            response = await client.post(
                self.endpoint,
                json=dict(payload),
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=httpx.Timeout(self.timeout),
            )
        except httpx.TimeoutException as exc:
            raise GatewayError(
                GATEWAY_TIMEOUT,
                f"模型调用超时（>{self.timeout:g}s）：{exc}",
                "检查 MODEL_TIMEOUT_SECONDS 与模型端点负载；该文本段暂进 unparsed",
                retryable=True,
            ) from exc
        except httpx.TransportError as exc:
            raise GatewayError(
                GATEWAY_CONNECTION,
                f"模型端点连接失败：{exc}",
                "检查 MODEL_BASE_URL 是否可达；整批可能标 MODEL_DEGRADED",
            ) from exc

        status = response.status_code
        if 500 <= status < 600:
            raise GatewayError(
                GATEWAY_5XX,
                f"模型端点返回 {status}",
                "5xx 可重试两次；仍失败则该文本段进 unparsed",
                retryable=True,
                http_status=status,
            )
        if status >= 400:
            raise GatewayError(
                GATEWAY_4XX,
                f"模型端点返回 {status}（鉴权或请求不被接受）",
                "检查 MODEL_API_KEY / MODEL_NAME / MODEL_BASE_URL，整批会标 MODEL_DEGRADED",
                http_status=status,
            )
        if status >= 300:
            raise GatewayError(
                GATEWAY_4XX,
                f"模型端点返回非成功状态 {status}",
                "检查端点是否 OpenAI-compatible",
                http_status=status,
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise GatewayError(
                GATEWAY_VALIDATION,
                f"模型响应不是合法 JSON：{exc}",
                "非法 JSON 不重试，该文本段进 unparsed",
            ) from exc
        if not isinstance(body, dict):
            raise GatewayError(
                GATEWAY_VALIDATION,
                "模型响应 JSON 顶层不是对象",
                "非法 JSON 不重试，该文本段进 unparsed",
            )
        return body


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)


def _extract_json_object(body: Mapping[str, Any]) -> dict:
    """从 OpenAI-compatible 响应体里取 ``choices[0].message.content`` 的 JSON 对象。"""
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("响应缺 choices")
    first = choices[0]
    if not isinstance(first, dict):
        raise ValueError("choices[0] 不是对象")
    message = first.get("message")
    if not isinstance(message, dict):
        raise ValueError("响应缺 choices[0].message")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("响应缺 choices[0].message.content")
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("模型结构化输出顶层不是对象")
    return data
