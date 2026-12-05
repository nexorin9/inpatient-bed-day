"""HIS 回执解析与状态回写（task48 / spec.md §3「确认回写」）。

* 严格校验 ``correction_no / status / accepted_days / reason`` 四字段；
  缺字段、未知状态、类型错误一律 ``ADAPTER_RECEIPT_INVALID``，**原始回执留档**在异常 ``raw``；
* ``accepted`` → 状态机推进 accepted 并把 accepted_days 写回 submissions；
* ``rejected`` → 状态机推进 rejected，reason 回写裁定表供护士长再处理；
* 同幂等键重投必须返回同一 correction_no：相同则幂等返回、不重复落库；
  不同单号即**二次冲正**，抛 ``IDEMPOTENCY_VIOLATION`` 并写审计，调用方须阻断本批后续提交；
* accepted_days 与提交 diff_days 不一致 → 转人工确认，不改写本地天数。

本模块不发起 HTTP；HTTP 由 submit.py 负责，替身只在 tests/ 数据层。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Mapping

from .state_machine import (
    STATE_ACCEPTED,
    STATE_REJECTED,
    STATE_SUBMITTED,
    StateMachine,
)

__all__ = [
    "RECEIPT_FIELDS",
    "VALID_STATUSES",
    "IdempotencyViolation",
    "Receipt",
    "ReceiptError",
    "ReceiptOutcome",
    "apply_receipt",
    "parse_receipt",
]

RECEIPT_FIELDS: tuple[str, ...] = ("correction_no", "status", "accepted_days", "reason")
VALID_STATUSES: tuple[str, ...] = ("accepted", "rejected")


class ReceiptError(RuntimeError):
    """回执错误。``raw`` 保存原始回执，便于事后核对与审计留档。"""

    def __init__(self, code: str, message: str, *, raw: object = None, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.raw = raw
        self.hint = hint

    def __str__(self) -> str:
        base = f"[{self.code}] {super().__str__()}"
        return f"{base}｜排查：{self.hint}" if self.hint else base


class IdempotencyViolation(ReceiptError):
    """同幂等键返回不同 correction_no：二次冲正，必须阻断整批。"""

    def __init__(self, message: str, *, raw: object = None) -> None:
        super().__init__(
            "IDEMPOTENCY_VIOLATION",
            message,
            raw=raw,
            hint="停止本批后续提交，人工核对 HIS 是否重复生成费用更正单",
        )


@dataclass(frozen=True)
class Receipt:
    """通过校验的回执，``raw`` 保留原文。"""

    correction_no: str
    status: str
    accepted_days: float | None
    reason: str
    raw: dict

    @property
    def is_manual_review(self) -> bool:
        """accepted 但天数不一致，需转人工。"""
        return self.status == "accepted" and self.accepted_days is None


@dataclass(frozen=True)
class ReceiptOutcome:
    """回写结果，供提交编排层汇总。"""

    status: str  # accepted / rejected / duplicate / manual_review
    correction_no: str
    idempotency_key: str
    accepted_days: float | None
    reason: str
    row_id: str
    batch_id: str


def parse_receipt(payload: Mapping[str, object] | object) -> Receipt:
    """严格校验四字段；支持直接传 dict 或 httpx.Response。"""
    raw_text: str | None = None
    if hasattr(payload, "json") and hasattr(payload, "text"):
        response = payload
        raw_text = str(response.text)
        try:
            payload = response.json()
        except ValueError as exc:
            raise ReceiptError(
                "ADAPTER_RECEIPT_INVALID", "回执正文不是合法 JSON", raw=raw_text
            ) from exc
    if not isinstance(payload, Mapping):
        raise ReceiptError(
            "ADAPTER_RECEIPT_INVALID", "回执必须是 JSON 对象", raw=raw_text if raw_text is not None else payload
        )

    data: Mapping[str, object] = payload
    raw_for_archive: object = dict(data)
    missing = [field for field in RECEIPT_FIELDS if field not in data]
    if missing:
        raise ReceiptError(
            "ADAPTER_RECEIPT_INVALID",
            f"回执缺字段：{'、'.join(missing)}",
            raw=raw_for_archive,
        )

    status = str(data["status"] or "")
    if status not in VALID_STATUSES:
        raise ReceiptError(
            "ADAPTER_RECEIPT_INVALID",
            f"未知回执状态「{status}」；只允许 accepted / rejected",
            raw=raw_for_archive,
        )

    correction_no = str(data["correction_no"] or "").strip()
    if not correction_no:
        raise ReceiptError(
            "ADAPTER_RECEIPT_INVALID", "correction_no 不得为空", raw=raw_for_archive
        )

    raw_days = data["accepted_days"]
    accepted_days: float | None = None
    if raw_days is not None and raw_days != "":
        try:
            accepted_days = float(raw_days)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ReceiptError(
                "ADAPTER_RECEIPT_INVALID",
                f"accepted_days 不是数值：{raw_days!r}",
                raw=raw_for_archive,
            ) from exc

    return Receipt(
        correction_no=correction_no,
        status=status,
        accepted_days=accepted_days,
        reason=str(data["reason"] or ""),
        raw=dict(data),
    )


def _existing(store, key: str):
    return store.conn.execute(
        "SELECT * FROM submissions WHERE idempotency_key = ?", (key,)
    ).fetchone()


def apply_receipt(
    store,
    state_machine: StateMachine,
    *,
    row_id: str,
    batch_id: str,
    idempotency_key: str,
    receipt: Receipt,
    submitted_diff_days: float,
    operator: str = "his",
    clock: Callable[[], datetime] | None = None,
) -> ReceiptOutcome:
    """把回执落 submissions 表并回写差异行状态；幂等冲突立即阻断。"""
    previous = _existing(store, idempotency_key)
    outcome_kwargs = {
        "correction_no": receipt.correction_no,
        "idempotency_key": idempotency_key,
        "accepted_days": receipt.accepted_days,
        "reason": receipt.reason,
        "row_id": row_id,
        "batch_id": batch_id,
    }

    if previous is not None:
        if previous["correction_no"] != receipt.correction_no:
            store.log_audit(
                batch_id,
                "幂等冲突阻断",
                {
                    "差异行": row_id,
                    "幂等键": idempotency_key,
                    "已落单号": previous["correction_no"],
                    "返回单号": receipt.correction_no,
                    "原始回执": receipt.raw,
                },
            )
            raise IdempotencyViolation(
                f"同一幂等键 {idempotency_key} 已落单号 {previous['correction_no']}，"
                f"本次返回不同单号 {receipt.correction_no}（疑似二次冲正）",
                raw=receipt.raw,
            )
        # 重投同号：返回同一 correction_no，不重复写库、不重复推进状态
        return ReceiptOutcome(status="duplicate", **outcome_kwargs)

    if state_machine.current(row_id, batch_id) != STATE_SUBMITTED:
        raise ReceiptError(
            "RECEIPT_STATE_MISMATCH",
            f"仅 submitted 行可接收回执，当前 {state_machine.current(row_id, batch_id)}",
            raw=receipt.raw,
        )

    submitted_at = (clock or datetime.now)().isoformat()
    manual = (
        receipt.status == "accepted"
        and (
            receipt.accepted_days is None
            or abs(receipt.accepted_days - float(submitted_diff_days)) > 1e-9
        )
    )
    stored_status = "accepted_pending_manual" if manual else receipt.status
    with store.transaction() as tx:
        tx.execute(
            "INSERT INTO submissions("
            "idempotency_key, correction_no, row_id, batch_id, status, accepted_days, reason, submitted_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                idempotency_key,
                receipt.correction_no,
                row_id,
                batch_id,
                stored_status,
                "" if receipt.accepted_days is None else str(receipt.accepted_days),
                receipt.reason,
                submitted_at,
            ),
        )

    if receipt.status == "rejected":
        # reason 回写裁定表：保留护士长原说明，追加 HIS 拒收原因
        current = store.conn.execute(
            "SELECT note FROM adjudications WHERE row_id=? AND batch_id=?", (row_id, batch_id)
        ).fetchone()
        old_note = current["note"] if current else ""
        new_note = f"{old_note}；HIS 拒收：{receipt.reason}".strip("；")
        with store.transaction() as tx:
            tx.execute(
                "UPDATE adjudications SET note=? WHERE row_id=? AND batch_id=?",
                (new_note, row_id, batch_id),
            )
        state_machine.transition(
            row_id, batch_id, STATE_REJECTED, operator=operator, reason=receipt.reason
        )
        return ReceiptOutcome(status="rejected", **outcome_kwargs)

    if manual:
        store.log_audit(
            batch_id,
            "回执天数不一致转人工",
            {
                "差异行": row_id,
                "单号": receipt.correction_no,
                "提交差值": submitted_diff_days,
                "回执接受天数": receipt.accepted_days,
                "本地天数未改写": True,
            },
        )
        return ReceiptOutcome(status="manual_review", **outcome_kwargs)

    state_machine.transition(
        row_id, batch_id, STATE_ACCEPTED, operator=operator, reason=receipt.correction_no
    )
    return ReceiptOutcome(status="accepted", **outcome_kwargs)
