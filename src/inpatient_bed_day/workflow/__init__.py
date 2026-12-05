"""裁定状态机 + 幂等写回 HIS 费用更正单工作流（task12 / 44–49）。

对外入口按使用顺序：

1. :mod:`state_machine`：差异行六态生命周期与非法跳转错误码；
2. :mod:`adjudication`：裁定回填表生成与严格解析、同批重跑幂等；
3. :mod:`submit`：真实 HTTP 写客户端与幂等键、11 字段请求体；
4. :mod:`receipt`：回执严格校验、二次冲正防护与状态回写；
5. :mod:`guard`：提交前置校验、拒绝清单与部分成功续提。

凭据只经 ``config.get_credential`` 读环境变量；HTTP 替身只存在于 tests/ 数据层。
"""

from __future__ import annotations

from .adjudication import (
    AdjudicationSheet,
    AdjudicationSheetError,
    SheetIssue,
    dedup_rows,
    parse_adjudication_sheet,
    preserve_existing_adjudication,
    row_key,
    stable_sha256,
    write_adjudication_sheet,
    write_stable_csv,
)
from .guard import (
    BatchSubmitResult,
    Rejection,
    SubmitBlockedError,
    SubmitRejectedError,
    ensure_submittable,
    format_rejections,
    preflight_check,
    submit_batch,
)
from .receipt import (
    IdempotencyViolation,
    Receipt,
    ReceiptError,
    ReceiptOutcome,
    apply_receipt,
    parse_receipt,
)
from .state_machine import (
    CONCLUSIONS,
    ALLOWED_TRANSITIONS,
    STATE_ACCEPTED,
    STATE_ADJUDICATED,
    STATE_DETECTED,
    STATE_PENDING,
    STATE_REJECTED,
    STATE_SUBMITTED,
    StateMachine,
    Transition,
    WorkflowError,
)
from .submit import (
    BODY_FIELDS,
    CORRECTION_PATH,
    RetryPolicy,
    SubmitClient,
    SubmitError,
    backoff_delay,
    build_request_body,
    idempotency_key,
    submit_correction,
)

__all__ = [
    "ALLOWED_TRANSITIONS",
    "AdjudicationSheet",
    "AdjudicationSheetError",
    "BODY_FIELDS",
    "BatchSubmitResult",
    "CONCLUSIONS",
    "CORRECTION_PATH",
    "IdempotencyViolation",
    "Receipt",
    "ReceiptError",
    "ReceiptOutcome",
    "RetryPolicy",
    "Rejection",
    "STATE_ACCEPTED",
    "STATE_ADJUDICATED",
    "STATE_DETECTED",
    "STATE_PENDING",
    "STATE_REJECTED",
    "STATE_SUBMITTED",
    "SheetIssue",
    "StateMachine",
    "SubmitBlockedError",
    "SubmitClient",
    "SubmitError",
    "SubmitRejectedError",
    "Transition",
    "WorkflowError",
    "apply_receipt",
    "backoff_delay",
    "build_request_body",
    "dedup_rows",
    "ensure_submittable",
    "format_rejections",
    "idempotency_key",
    "parse_adjudication_sheet",
    "parse_receipt",
    "preflight_check",
    "preserve_existing_adjudication",
    "row_key",
    "stable_sha256",
    "submit_batch",
    "submit_correction",
    "write_adjudication_sheet",
    "write_stable_csv",
]
