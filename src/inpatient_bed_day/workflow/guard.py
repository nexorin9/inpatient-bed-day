"""submit 前置校验、退避重试编排与部分成功续提（task49 / spec.md §3）。

* 五类前置校验：MODEL_DEGRADED / 口径待定 / 未签署 / 未裁定 / 数据不可得；
  任一命中即打印可读拒绝清单（行号、原因、处理人）并抛带 code 的异常，
  CLI 层转非 0 退出码；**此时不发出任何 HTTP 请求**；
* 重试只交给 submit.submit_correction：超时与 5xx 最多 3 次指数退避带抖动，
  4xx 与 rejected 不重试（业务拒绝不是瞬时故障）；
* 部分成功后按幂等键跳过已落 submissions 的行续提；
* 二次冲正（IDEMPOTENCY_VIOLATION）立即阻断本批后续提交，不静默继续。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Iterable, Mapping, TextIO

import httpx

from .receipt import (
    IdempotencyViolation,
    ReceiptError,
    ReceiptOutcome,
    apply_receipt,
    parse_receipt,
)
from .state_machine import STATE_ADJUDICATED, STATE_SUBMITTED, StateMachine, WorkflowError
from .submit import RetryPolicy, SubmitClient, SubmitError, idempotency_key, submit_correction

__all__ = [
    "BatchSubmitResult",
    "Rejection",
    "SubmitBlockedError",
    "SubmitRejectedError",
    "ensure_submittable",
    "format_rejections",
    "preflight_check",
    "submit_batch",
    "submit_one",
]


@dataclass(frozen=True)
class Rejection:
    """一条拒绝原因：哪一行、为什么、谁来处理。"""

    row_id: str
    code: str
    reason: str
    owner: str


class SubmitRejectedError(WorkflowError):
    """前置校验拒绝执行；``code`` 供 CLI 转退出码，``rejections`` 为完整清单。"""

    def __init__(self, rejections: list[Rejection]) -> None:
        super().__init__(
            "SUBMIT_PREFLIGHT_REJECTED",
            f"提交前置校验拒绝：{len(rejections)} 项，未发出任何请求",
            hint="按拒绝清单处理后重跑 submit",
        )
        self.rejections = rejections


class SubmitBlockedError(WorkflowError):
    """幂等冲突阻断整批；后续行不得继续提交。"""

    def __init__(self, row_id: str, detail: str) -> None:
        super().__init__(
            "IDEMPOTENCY_VIOLATION",
            f"差异行 {row_id} 触发二次冲正防护，本批后续提交已阻断：{detail}",
            hint="人工核对 HIS 是否已生成更正单，勿重复冲正",
            row_id=row_id,
        )


@dataclass
class BatchSubmitResult:
    """一批量提交汇总。"""

    succeeded: list[dict] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)
    blocked: bool = False


def _state(row: Mapping[str, object]) -> str:
    return str(row.get("state") or row.get("状态") or "")


def _status(row: Mapping[str, object]) -> str:
    return str(row.get("data_status") or row.get("数据状态") or "")


def preflight_check(
    rows: Iterable[Mapping[str, object]],
    *,
    model_degraded: bool = False,
) -> list[Rejection]:
    """逐行检查五类前置条件，返回全部拒绝项（不抛错、不请求）。"""
    rejections: list[Rejection] = []
    if model_degraded:
        rejections.append(
            Rejection(
                "*",
                "MODEL_DEGRADED",
                "批次头标 MODEL_DEGRADED：文本段未解析，先逐条看过 unparsed 表",
                "收费处主管 / 信息科",
            )
        )

    for row in rows:
        row_id = str(row.get("row_id") or row.get("行号") or "<未知行>")
        conclusion = str(row.get("conclusion") or row.get("结论") or "")
        signer = str(row.get("signer") or row.get("签署") or "")
        signed = row.get("signed")
        if signed is None:
            signed = bool(signer)
        state = _state(row)

        if _status(row) == "data_unavailable" or row.get("data_unavailable"):
            rejections.append(
                Rejection(row_id, "DATA_UNAVAILABLE", "数据源不可得，本行未判差异", "信息科 / HIS 取数岗")
            )
        if _status(row) == "口径待定" or row.get("convention_pending"):
            rejections.append(
                Rejection(row_id, "CONVENTION_PENDING", "口径待定，院内书面口径确认前不得写回", "口径归属科室")
            )
        if not signed:
            rejections.append(
                Rejection(row_id, "NOT_SIGNED", "未签署，不得提交费用更正单", "收费处主管")
            )
        if not conclusion or (conclusion != "认可差异"):
            reason = (
                "未裁定，请护士长回填结论" if not conclusion
                else f"结论「{conclusion}」不是「认可差异」，不可写回 HIS"
            )
            rejections.append(
                Rejection(row_id, "NOT_ADJUDICATED", reason, "病区护士长")
            )
        if state and state != STATE_ADJUDICATED:
            rejections.append(
                Rejection(row_id, "WORKFLOW_STATE_INVALID", f"当前状态 {state}，非 adjudicated", "病区护士长 / 主管")
            )
    return rejections


def format_rejections(rejections: Iterable[Rejection]) -> str:
    """可读拒绝清单：逐行写明行号、原因、处理人。"""
    lines = ["提交前置校验未通过，未发出任何请求："]
    for item in rejections:
        lines.append(f"  行 {item.row_id}｜[{item.code}] {item.reason}｜处理人：{item.owner}")
    return "\n".join(lines)


def ensure_submittable(
    rows: Iterable[Mapping[str, object]],
    *,
    model_degraded: bool = False,
    stream: TextIO | None = None,
) -> None:
    """任一前置校验命中即打印清单并抛 :class:`SubmitRejectedError`。"""
    rejections = preflight_check(rows, model_degraded=model_degraded)
    if rejections:
        print(format_rejections(rejections), file=stream or sys.stdout)
        raise SubmitRejectedError(rejections)


def _submission(store, key: str):
    return store.conn.execute(
        "SELECT correction_no, status FROM submissions WHERE idempotency_key=?", (key,)
    ).fetchone()


def submit_one(
    client: SubmitClient,
    store,
    state_machine: StateMachine,
    row: Mapping[str, object],
    batch_id: str,
    *,
    policy: RetryPolicy | None = None,
    clock: Callable[[], datetime] | None = None,
) -> dict:
    """提交单行并完成回执回写；4xx / 5xx 不解析为业务回执。"""
    key = idempotency_key(row)
    row_id = str(row.get("row_id") or row.get("行号") or "")
    response = submit_correction(client, row, policy=policy)

    if response.status_code >= 400:
        code = "SUBMIT_HTTP_5XX" if response.status_code >= 500 else "SUBMIT_HTTP_4XX"
        return {"row_id": row_id, "status": "failed", "code": code,
                "detail": f"HTTP {response.status_code}", "idempotency_key": key}

    try:
        receipt = parse_receipt(response)
    except ReceiptError as exc:
        store.log_audit(
            batch_id, "回执原文留档",
            {"差异行": row_id, "错误码": exc.code, "原文": exc.raw},
        )
        return {"row_id": row_id, "status": "failed", "code": exc.code,
                "detail": str(exc), "idempotency_key": key}

    # 回执有效 → 先推进 submitted，再交给 receipt 层按 accepted / rejected 回写
    if state_machine.current(row_id, batch_id) == STATE_ADJUDICATED:
        state_machine.transition(
            row_id, batch_id, STATE_SUBMITTED, operator=str(row.get("signer") or "supervisor")
        )
    outcome: ReceiptOutcome = apply_receipt(
        store, state_machine,
        row_id=row_id, batch_id=batch_id, idempotency_key=key,
        receipt=receipt, submitted_diff_days=float(row.get("diff_days") or 0),
        clock=clock,
    )
    return {
        "row_id": row_id,
        "status": outcome.status,
        "correction_no": outcome.correction_no,
        "idempotency_key": key,
    }


def submit_batch(
    client: SubmitClient,
    store,
    state_machine: StateMachine,
    rows: Iterable[Mapping[str, object]],
    batch_id: str,
    *,
    model_degraded: bool = False,
    policy: RetryPolicy | None = None,
    clock: Callable[[], datetime] | None = None,
    stream: TextIO | None = None,
    force_resubmit: bool = False,
) -> BatchSubmitResult:
    """前置校验通过后逐行提交：已成功行凭幂等键跳过，失败行可续提。

    ``force_resubmit=True`` 用于显式重投校验（不跳过已落库行）；此时若返回
    不同 correction_no 即触发二次冲正防护。幂等冲突立即阻断：抛
    :class:`SubmitBlockedError`，本批后续行不再发出请求。
    """
    rows = list(rows)
    ensure_submittable(rows, model_degraded=model_degraded, stream=stream)
    result = BatchSubmitResult()

    for row in rows:
        key = idempotency_key(row)
        row_id = str(row.get("row_id") or row.get("行号") or "")
        if not force_resubmit and _submission(store, key) is not None:
            result.skipped.append(
                {"row_id": row_id, "status": "skipped", "idempotency_key": key}
            )
            continue
        try:
            outcome = submit_one(
                client, store, state_machine, row, batch_id, policy=policy, clock=clock
            )
        except IdempotencyViolation as exc:
            store.log_audit(
                batch_id, "本批提交阻断",
                {"差异行": row_id, "原因": str(exc), "原始回执": exc.raw},
            )
            result.blocked = True
            raise SubmitBlockedError(row_id, str(exc)) from exc
        except (SubmitError, httpx.HTTPError, WorkflowError, ReceiptError) as exc:
            code = getattr(exc, "code", "SUBMIT_TRANSPORT_ERROR")
            result.failed.append(
                {"row_id": row_id, "status": "failed", "code": code, "detail": str(exc)}
            )
            continue
        if outcome["status"] == "failed":
            result.failed.append(outcome)
        else:
            result.succeeded.append(outcome)
    return result
