"""差异行裁定状态机：六态生命周期 + 进入条件 + 非法跳转错误码 + 状态历史留档。

依据 task44 / spec.md §3「业务状态生命周期」：

* 状态链：``detected → pending_adjudication → adjudicated → submitted → accepted | rejected``；
* 撤回：``adjudicated → pending_adjudication``（清空裁定列重填）；``rejected → pending_adjudication``
  属于提交后的回退，须 ``force=True`` 二次确认并记审计；
* 每个转换有进入条件，非法跳转抛 :class:`WorkflowError`，异常带 ``code`` 与当前状态
  （CLI 层据此转成非 0 退出码），不静默放行；
* 每次状态变更在 ``adjudications`` 主表留当前态（时间戳 / 操作人 / 批次），
  在本模块自建的 ``adjudication_history`` 表留完整历史（含旧裁定快照），供撤回重填回溯。

本模块只依赖事实库门面与数据契约，不碰 CLI 与取数层。所有时间戳经 ``clock`` 注入，
便于产物 sha256 排除时间戳后稳定复现。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Mapping

from ..facts.store import FactStore
from ..models import Adjudication

__all__ = [
    "CONCLUSIONS",
    "ALLOWED_TRANSITIONS",
    "HISTORY_TABLE",
    "STATE_ACCEPTED",
    "STATE_ADJUDICATED",
    "STATE_DETECTED",
    "STATE_PENDING",
    "STATE_REJECTED",
    "STATE_SUBMITTED",
    "STATE_ORDER",
    "Transition",
    "WorkflowError",
    "StateMachine",
    "conclusion_is_valid",
]

# 六个业务状态（字符串常量与 models.Adjudication.state 对齐）
STATE_DETECTED = "detected"
STATE_PENDING = "pending_adjudication"
STATE_ADJUDICATED = "adjudicated"
STATE_SUBMITTED = "submitted"
STATE_ACCEPTED = "accepted"
STATE_REJECTED = "rejected"

STATE_ORDER: tuple[str, ...] = (
    STATE_DETECTED,
    STATE_PENDING,
    STATE_ADJUDICATED,
    STATE_SUBMITTED,
    STATE_ACCEPTED,
    STATE_REJECTED,
)

#: 结论枚举：裁定回填表下拉项与状态机进入条件共用同一份真源
CONCLUSIONS: tuple[str, ...] = ("认可差异", "不认可", "需补材料", "口径待定")

#: 允许的状态跳转表。accepted 为终态；submitted 只能去回执态，不能回退。
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    STATE_DETECTED: frozenset({STATE_PENDING}),
    STATE_PENDING: frozenset({STATE_ADJUDICATED}),
    STATE_ADJUDICATED: frozenset({STATE_SUBMITTED, STATE_PENDING}),
    STATE_SUBMITTED: frozenset({STATE_ACCEPTED, STATE_REJECTED}),
    STATE_ACCEPTED: frozenset(),
    STATE_REJECTED: frozenset({STATE_PENDING}),
}

#: 状态历史表（建在事实库同一个 SQLite 文件内，不改 store.py）
HISTORY_TABLE = "adjudication_history"


def conclusion_is_valid(value: str | None) -> bool:
    """结论值是否落在四值枚举内。"""
    return value in CONCLUSIONS


class WorkflowError(RuntimeError):
    """工作流错误：``code`` 为现场错误码，``current_state`` 便于排查非法跳转。

    CLI 层把 ``code`` 映射成退出码；本层只负责抛错，不吞掉、不推进状态。
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        current_state: str | None = None,
        hint: str = "",
        row_id: str | None = None,
        batch_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.current_state = current_state
        self.hint = hint
        self.row_id = row_id
        self.batch_id = batch_id

    def __str__(self) -> str:
        parts = [f"[{self.code}] {self.message}"]
        if self.current_state is not None:
            parts.append(f"当前状态：{self.current_state}")
        if self.row_id:
            parts.append(f"差异行：{self.row_id}")
        if self.batch_id:
            parts.append(f"批次：{self.batch_id}")
        if self.hint:
            parts.append(f"排查：{self.hint}")
        return "｜".join(parts)


@dataclass(frozen=True)
class Transition:
    """一次状态变更的历史条目。"""

    row_id: str
    batch_id: str
    from_state: str
    to_state: str
    operator: str
    changed_at: str
    reason: str = ""


class StateMachine:
    """差异行状态机，状态落在 :class:`FactStore` 的 adjudications 表与历史表。"""

    def __init__(
        self,
        store: FactStore,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store
        self.clock = clock or datetime.now
        self._ensure_history_table()

    # --- 建表与查询 -------------------------------------------------------

    def _ensure_history_table(self) -> None:
        """在事实库内建状态历史表（幂等）；旧结论快照随历史行留档。"""
        self.store.conn.execute(
            "CREATE TABLE IF NOT EXISTS adjudication_history ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "row_id TEXT NOT NULL,"
            "batch_id TEXT NOT NULL,"
            "from_state TEXT NOT NULL,"
            "to_state TEXT NOT NULL,"
            "operator TEXT NOT NULL DEFAULT '',"
            "changed_at TEXT NOT NULL,"
            "reason TEXT NOT NULL DEFAULT '',"
            "adjudicator TEXT NOT NULL DEFAULT '',"
            "conclusion TEXT NOT NULL DEFAULT '',"
            "note TEXT NOT NULL DEFAULT '',"
            "signer TEXT NOT NULL DEFAULT '',"
            "signed INTEGER NOT NULL DEFAULT 0)"
        )
        self.store.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_adj_hist_row ON adjudication_history(row_id, batch_id)"
        )
        self.store.conn.commit()

    def current(self, row_id: str, batch_id: str) -> str:
        """当前状态；未落库的行视为 ``detected``。"""
        row = self.store.conn.execute(
            "SELECT state FROM adjudications WHERE row_id = ? AND batch_id = ?",
            (row_id, batch_id),
        ).fetchone()
        return row["state"] if row else STATE_DETECTED

    def transitions(self, row_id: str, batch_id: str) -> list[Transition]:
        """按时间顺序返回状态变更序列。"""
        rows = self.history(row_id, batch_id)
        return [
            Transition(
                row_id=row["row_id"],
                batch_id=row["batch_id"],
                from_state=row["from_state"],
                to_state=row["to_state"],
                operator=row["operator"],
                changed_at=row["changed_at"],
                reason=row["reason"],
            )
            for row in rows
        ]

    def history(self, row_id: str, batch_id: str) -> list[dict]:
        """完整状态历史（含旧裁定快照），供撤回重填回溯。"""
        rows = self.store.conn.execute(
            f"SELECT * FROM {HISTORY_TABLE} WHERE row_id = ? AND batch_id = ? ORDER BY id",
            (row_id, batch_id),
        ).fetchall()
        return [dict(row) for row in rows]

    # --- 进入条件 ---------------------------------------------------------

    def _adjudication_fields(self, row_id: str, batch_id: str) -> dict:
        row = self.store.conn.execute(
            "SELECT adjudicator, conclusion, note, signer, signed FROM adjudications "
            "WHERE row_id = ? AND batch_id = ?",
            (row_id, batch_id),
        ).fetchone()
        if row is None:
            return {"adjudicator": "", "conclusion": "", "note": "", "signer": "", "signed": 0}
        return {
            "adjudicator": row["adjudicator"],
            "conclusion": row["conclusion"],
            "note": row["note"],
            "signer": row["signer"],
            "signed": int(row["signed"]),
        }

    @staticmethod
    def _as_adjudication(value: Adjudication | Mapping[str, object] | None) -> dict | None:
        if value is None:
            return None
        if isinstance(value, Adjudication):
            return {
                "adjudicator": value.adjudicator,
                "conclusion": value.conclusion,
                "note": value.note,
                "signer": value.signer,
                "signed": int(value.signed),
            }
        return dict(value)

    def _check_entry(
        self,
        row_id: str,
        batch_id: str,
        from_state: str,
        to_state: str,
        adjudication: Adjudication | Mapping[str, object] | None,
        force: bool,
        operator: str,
    ) -> None:
        """逐转换校验进入条件，不满足即抛带错误码的 :class:`WorkflowError`。"""
        ctx = {"row_id": row_id, "batch_id": batch_id, "current_state": from_state}

        if to_state == STATE_ADJUDICATED:
            data = self._as_adjudication(adjudication)
            if data is None:
                raise WorkflowError(
                    "WORKFLOW_MISSING_ADJUDICATION",
                    "进入 adjudicated 必须提供裁定内容",
                    hint="回填裁定人 / 结论 / 签署后重跑",
                    **ctx,
                )
            conclusion = str(data.get("conclusion") or "")
            if not conclusion_is_valid(conclusion):
                raise WorkflowError(
                    "WORKFLOW_INVALID_CONCLUSION",
                    f"结论 {conclusion or '空'} 不在枚举「认可差异 / 不认可 / 需补材料 / 口径待定」内",
                    hint="修正回填表结论列",
                    **ctx,
                )
            if not str(data.get("adjudicator") or "").strip():
                raise WorkflowError(
                    "WORKFLOW_MISSING_ADJUDICATOR", "裁定人不得为空", hint="回填裁定人账号", **ctx
                )
            signer = str(data.get("signer") or "").strip()
            if not signer or not bool(data.get("signed")):
                raise WorkflowError(
                    "WORKFLOW_UNSIGNED", "未签署不得推进到 adjudicated", hint="由主管签署后再提交", **ctx
                )
            if signer == str(data.get("adjudicator") or "").strip():
                raise WorkflowError(
                    "WORKFLOW_SAME_PERSON", "裁定人与签署人不得为同一账号", hint="换一位主管签署", **ctx
                )
            if conclusion == "需补材料" and not str(data.get("note") or "").strip():
                raise WorkflowError(
                    "WORKFLOW_NOTE_REQUIRED", "结论为「需补材料」时说明不得为空", hint="在说明列写明所缺材料", **ctx
                )

        elif to_state == STATE_SUBMITTED:
            data = self._as_adjudication(adjudication) or self._adjudication_fields(row_id, batch_id)
            conclusion = str(data.get("conclusion") or "")
            if not conclusion:
                raise WorkflowError(
                    "WORKFLOW_MISSING_ADJUDICATION", "未裁定不得提交", hint="先回填裁定与签署", **ctx
                )
            if not bool(data.get("signed")):
                raise WorkflowError(
                    "WORKFLOW_UNSIGNED", "未签署不得提交", hint="由主管签署后再提交", **ctx
                )
            if conclusion != "认可差异":
                raise WorkflowError(
                    "WORKFLOW_NOT_APPROVED",
                    f"结论「{conclusion}」不可提交；仅「认可差异」可写回 HIS",
                    hint="不认可 / 需补材料 / 口径待定行转人工处理",
                    **ctx,
                )

        elif to_state == STATE_PENDING and from_state in {STATE_SUBMITTED, STATE_REJECTED}:
            if not force:
                raise WorkflowError(
                    "WORKFLOW_NEEDS_CONFIRM",
                    f"从 {from_state} 撤回须人工二次确认",
                    hint="确认后以 force=True 重试，供给侧原因写入审计",
                    **ctx,
                )
            if not operator.strip():
                raise WorkflowError(
                    "WORKFLOW_MISSING_OPERATOR", "二次撤回须记录操作人", hint="传入操作人账号", **ctx
                )

        elif to_state in {STATE_ACCEPTED, STATE_REJECTED}:
            if from_state != STATE_SUBMITTED:
                raise WorkflowError(
                    "WORKFLOW_ILLEGAL_TRANSITION",
                    f"只有 submitted 行可接收回执，当前为 {from_state}",
                    **ctx,
                )

    # --- 转换与落库 -------------------------------------------------------

    def transition(
        self,
        row_id: str,
        batch_id: str,
        to_state: str,
        *,
        operator: str = "",
        adjudication: Adjudication | Mapping[str, object] | None = None,
        force: bool = False,
        reason: str = "",
    ) -> Transition:
        """执行一次状态转换：先校验进入条件，再写主表与历史表（同一事务）。"""
        from_state = self.current(row_id, batch_id)
        if to_state not in ALLOWED_TRANSITIONS[from_state]:
            allowed = " / ".join(sorted(ALLOWED_TRANSITIONS[from_state])) or "无（终态）"
            raise WorkflowError(
                "WORKFLOW_ILLEGAL_TRANSITION",
                f"不允许的跳转 {from_state} → {to_state}；当前状态允许：{allowed}",
                hint="按 detected→pending_adjudication→adjudicated→submitted→accepted|rejected 顺序推进",
                current_state=from_state,
                row_id=row_id,
                batch_id=batch_id,
            )
        self._check_entry(row_id, batch_id, from_state, to_state, adjudication, force, operator)

        changed_at = self.clock().isoformat()
        fields = self._adjudication_fields(row_id, batch_id)
        # 撤回时历史行存「被清空前的旧裁定快照」，主表存清空后的空值
        history_fields = dict(fields)
        if to_state == STATE_ADJUDICATED:
            fields.update(self._as_adjudication(adjudication) or {})
            history_fields = dict(fields)
        elif to_state == STATE_PENDING:
            fields = {"adjudicator": "", "conclusion": "", "note": "", "signer": "", "signed": 0}

        with self.store.transaction() as tx:
            tx.execute(
                "INSERT OR REPLACE INTO adjudications("
                "row_id, batch_id, adjudicator, conclusion, note, signer, signed, state, changed_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row_id,
                    batch_id,
                    str(fields.get("adjudicator") or ""),
                    str(fields.get("conclusion") or ""),
                    str(fields.get("note") or ""),
                    str(fields.get("signer") or ""),
                    int(bool(fields.get("signed"))),
                    to_state,
                    changed_at,
                ),
            )
            tx.execute(
                f"INSERT INTO {HISTORY_TABLE}("
                "row_id, batch_id, from_state, to_state, operator, changed_at, reason,"
                " adjudicator, conclusion, note, signer, signed"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row_id,
                    batch_id,
                    from_state,
                    to_state,
                    operator,
                    changed_at,
                    reason,
                    str(history_fields.get("adjudicator") or ""),
                    str(history_fields.get("conclusion") or ""),
                    str(history_fields.get("note") or ""),
                    str(history_fields.get("signer") or ""),
                    int(bool(history_fields.get("signed"))),
                ),
            )
        if force and from_state in {STATE_SUBMITTED, STATE_REJECTED}:
            # 审计写入放在状态事务之外，避免嵌套事务
            self.store.log_audit(
                batch_id,
                "撤回落二次确认",
                {
                    "差异行": row_id,
                    "原状态": from_state,
                    "目标状态": to_state,
                    "操作人": operator,
                    "原因": reason,
                },
            )
        return Transition(row_id, batch_id, from_state, to_state, operator, changed_at, reason)

    def can_transition(
        self,
        row_id: str,
        batch_id: str,
        to_state: str,
        *,
        operator: str = "",
        adjudication: Adjudication | Mapping[str, object] | None = None,
        force: bool = False,
    ) -> bool:
        """是否允许转换（只判断不写库），供提交前置校验复用。"""
        try:
            from_state = self.current(row_id, batch_id)
            if to_state not in ALLOWED_TRANSITIONS[from_state]:
                return False
            self._check_entry(row_id, batch_id, from_state, to_state, adjudication, force, operator)
            return True
        except WorkflowError:
            return False

    def withdraw(
        self,
        row_id: str,
        batch_id: str,
        *,
        operator: str,
        reason: str = "",
        force: bool = False,
    ) -> Transition:
        """撤回裁定：adjudicated → pending_adjudication，清空裁定列，旧结论留档。"""
        return self.transition(
            row_id,
            batch_id,
            STATE_PENDING,
            operator=operator,
            force=force,
            reason=reason or "撤回裁定重填",
        )
