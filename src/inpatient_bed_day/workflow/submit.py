"""费用更正单真实 HTTP 写客户端（本轮真实外发路径，task47 / spec.md §2）。

* ``POST {HIS_API_BASE_URL}/api/v1/fee-day-corrections``；
* ``Authorization: Bearer $HIS_API_TOKEN``（``config.get_credential`` 只读环境变量，
  源码与投递文件内均无硬编码凭据）；
* ``Idempotency-Key: sha256(encounter_no|fee_item_code|period_start)``，同一行恒等；
* 请求体严格 11 字段：encounter_no / fee_item_code / fee_item_name / period_start /
  period_end / billed_days / restored_days / diff_days / basis_refs[] / adjudication{} / batch_id；
  ``basis_refs`` 每项是 ``source_file / row_no / field`` 的行级出处。

客户端本身是真实 httpx HTTP 实现；``transport`` 注入点只供 tests/ 数据层放
``httpx.MockTransport`` 替身，不是最终对接方式。退避重试仅对超时与 5xx 生效，
4xx 与业务 rejected 一律不重试。
"""

from __future__ import annotations

import hashlib
import random
import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable, Mapping

import httpx

from ..config import get_credential
from ..models import Adjudication

__all__ = [
    "BODY_FIELDS",
    "CORRECTION_PATH",
    "DEFAULT_TIMEOUT_SECONDS",
    "SubmitClient",
    "SubmitError",
    "backoff_delay",
    "build_request_body",
    "idempotency_key",
    "is_retryable_status",
    "submit_correction",
]

CORRECTION_PATH = "/api/v1/fee-day-corrections"
DEFAULT_TIMEOUT_SECONDS = 10.0

#: 请求体 11 字段（固定顺序，便于逐字段契约断言）
BODY_FIELDS: tuple[str, ...] = (
    "encounter_no",
    "fee_item_code",
    "fee_item_name",
    "period_start",
    "period_end",
    "billed_days",
    "restored_days",
    "diff_days",
    "basis_refs",
    "adjudication",
    "batch_id",
)

#: 裁定信息随单提交的子字段
ADJUDICATION_FIELDS: tuple[str, ...] = ("row_id", "adjudicator", "conclusion", "note", "signer")


class SubmitError(RuntimeError):
    """提交层错误，``code`` 供 CLI 层转退出码。"""

    def __init__(self, code: str, message: str, *, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint

    def __str__(self) -> str:
        base = f"[{self.code}] {super().__str__()}"
        return f"{base}｜排查：{self.hint}" if self.hint else base


def idempotency_key(row: Mapping[str, object]) -> str:
    """幂等键：``sha256(encounter_no|fee_item_code|period_start)``。"""
    material = "|".join(
        str(row.get(name) or "") for name in ("encounter_no", "fee_item_code", "period_start")
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _iso(value: object) -> object:
    return value.isoformat() if isinstance(value, (date, datetime)) else value


def _basis_refs(row: Mapping[str, object]) -> list[dict]:
    """出处随单提交：逐条只保留 source_file / row_no / field 三个字段。"""
    refs: list[dict] = []
    for ref in list(row.get("basis_refs") or []):
        if isinstance(ref, Mapping):
            refs.append(
                {
                    "source_file": str(ref.get("source_file") or ""),
                    "row_no": int(ref.get("row_no") or 0),
                    "field": str(ref.get("field") or ""),
                }
            )
        else:
            text = str(ref)
            name, _, tail = text.partition("#")
            row_no, _, field = tail.partition("(")
            refs.append(
                {
                    "source_file": name,
                    "row_no": int(row_no) if row_no.isdigit() else 0,
                    "field": field.rstrip(")"),
                }
            )
    return refs


def _adjudication_body(row: Mapping[str, object]) -> dict:
    value = row.get("adjudication") or {}
    if isinstance(value, Adjudication):
        source = {
            "row_id": value.row_id,
            "adjudicator": value.adjudicator,
            "conclusion": value.conclusion,
            "note": value.note,
            "signer": value.signer,
        }
    elif isinstance(value, Mapping):
        source = dict(value)
    else:
        source = {}
    return {name: _iso(source[name]) for name in ADJUDICATION_FIELDS if name in source}


def build_request_body(row: Mapping[str, object]) -> dict:
    """按 spec §2 生成 11 字段请求体，日期序列化为 ISO8601 字符串。"""
    body: dict = {
        "encounter_no": str(row.get("encounter_no") or ""),
        "fee_item_code": str(row.get("fee_item_code") or ""),
        "fee_item_name": str(row.get("fee_item_name") or ""),
        "period_start": _iso(row.get("period_start")),
        "period_end": _iso(row.get("period_end")),
        "billed_days": float(row.get("billed_days") or 0),
        "restored_days": float(row.get("restored_days") or 0),
        "diff_days": float(row.get("diff_days") or 0),
        "basis_refs": _basis_refs(row),
        "adjudication": _adjudication_body(row),
        "batch_id": str(row.get("batch_id") or ""),
    }
    return {name: body[name] for name in BODY_FIELDS}


class SubmitClient:
    """HIS 费用更正单写客户端。默认真实 HTTP；测试可在 tests/ 层注入传输替身。"""

    def __init__(
        self,
        *,
        environ: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        # 凭据只经 config.get_credential 读环境变量，缺失即抛 ConfigError
        self.base_url = get_credential("HIS_API_BASE_URL", environ).rstrip("/")
        self.token = get_credential("HIS_API_TOKEN", environ)
        options: dict = {"timeout": timeout}
        if transport is not None:
            options["transport"] = transport
        self.http = httpx.Client(**options)

    @property
    def url(self) -> str:
        return f"{self.base_url}{CORRECTION_PATH}"

    def close(self) -> None:
        self.http.close()

    def post(self, body: Mapping[str, object], key: str) -> httpx.Response:
        """发一次 POST；鉴权头与幂等头由客户端统一注入。"""
        return self.http.post(
            self.url,
            json=dict(body),
            headers={
                "Authorization": f"Bearer {self.token}",
                "Idempotency-Key": key,
            },
        )


@dataclass
class RetryPolicy:
    """指数退避参数；sleep / random 可注入，测试无需真实等待。"""

    max_retries: int = 3
    base_delay: float = 0.05
    jitter: float = 0.2
    sleep: Callable[[float], None] = time.sleep
    random: Callable[[], float] = random.random


def backoff_delay(attempt: int, policy: RetryPolicy) -> float:
    """第 attempt 次重试的退避时长：base * 2^attempt * (1 + jitter * rand)。"""
    return policy.base_delay * (2 ** attempt) * (1 + policy.jitter * policy.random())


def is_retryable_status(status_code: int) -> bool:
    """只有 5xx 是瞬时故障；4xx 是业务拒绝，不重试。"""
    return 500 <= status_code <= 599


def submit_correction(
    client: SubmitClient,
    row: Mapping[str, object],
    *,
    policy: RetryPolicy | None = None,
) -> httpx.Response:
    """提交一行；仅超时与 5xx 退避重试，最多 policy.max_retries 次。"""
    policy = policy or RetryPolicy()
    body = build_request_body(row)
    key = idempotency_key(row)

    for attempt in range(policy.max_retries + 1):
        try:
            response = client.post(body, key)
        except httpx.TimeoutException as exc:
            if attempt >= policy.max_retries:
                raise SubmitError(
                    "SUBMIT_TIMEOUT",
                    f"提交超时，重试 {policy.max_retries} 次后仍不可达",
                    hint="检查 HIS 接口连通性与网络超时设置",
                ) from exc
            policy.sleep(backoff_delay(attempt, policy))
            continue

        if is_retryable_status(response.status_code):
            if attempt >= policy.max_retries:
                return response  # 重试耗尽，交上层判失败并记部分成功
            policy.sleep(backoff_delay(attempt, policy))
            continue
        return response

    raise SubmitError("SUBMIT_RETRY_EXHAUSTED", "重试次数耗尽")  # 理论不可达，兜底
