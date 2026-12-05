"""task44 / task12：差异行状态机——合法路径、非法跳转、撤回与历史留档。

替身说明：事实库用内存 SQLite（真实 FactStore），时钟固定注入以保证断言稳定；
这里没有 HTTP 替身，HTTP 替身只出现在 test_submit_client.py 的 tests/ 数据层。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from inpatient_bed_day.facts.store import FactStore
from inpatient_bed_day.models import Adjudication
from inpatient_bed_day.workflow.state_machine import (
    STATE_ACCEPTED,
    STATE_ADJUDICATED,
    STATE_DETECTED,
    STATE_PENDING,
    STATE_REJECTED,
    STATE_SUBMITTED,
    StateMachine,
    WorkflowError,
)

FIXED = datetime(2026, 3, 14, 10, 0, tzinfo=timezone(timedelta(hours=8)))
ROW = "ENC-D001|BED-DAY-A|2026-03-01"
BATCH = "B20260314-01"


def _machine():
    store = FactStore()
    return store, StateMachine(store, clock=lambda: FIXED)


def _adjud(**overrides) -> Adjudication:
    data = {
        "row_id": ROW,
        "adjudicator": "nurse_zhang",
        "conclusion": "认可差异",
        "note": "核对入科单第 3 行后确认",
        "signer": "supervisor_li",
        "signed": True,
        "state": STATE_ADJUDICATED,
    }
    data.update(overrides)
    return Adjudication(**data)


def _to_adjudicated(sm: StateMachine, adjudication: Adjudication | None = None) -> None:
    sm.transition(ROW, BATCH, STATE_PENDING, operator="clerk_wang")
    sm.transition(
        ROW, BATCH, STATE_ADJUDICATED, operator="nurse_zhang",
        adjudication=adjudication or _adjud(),
    )


def _to_submitted(sm: StateMachine) -> None:
    _to_adjudicated(sm)
    sm.transition(ROW, BATCH, STATE_SUBMITTED, operator="supervisor_li")


def test_initial_state_is_detected():
    store, sm = _machine()
    assert sm.current(ROW, BATCH) == STATE_DETECTED
    assert sm.history(ROW, BATCH) == []
    store.close()


def test_happy_path_detected_to_accepted():
    store, sm = _machine()
    first = sm.transition(ROW, BATCH, STATE_PENDING, operator="clerk_wang")
    assert first.to_state == STATE_PENDING
    sm.transition(ROW, BATCH, STATE_ADJUDICATED, operator="nurse_zhang", adjudication=_adjud())
    sm.transition(ROW, BATCH, STATE_SUBMITTED, operator="supervisor_li")
    done = sm.transition(ROW, BATCH, STATE_ACCEPTED, operator="his", reason="CORR-0001")
    assert sm.current(ROW, BATCH) == STATE_ACCEPTED
    assert [t.to_state for t in sm.transitions(ROW, BATCH)] == [
        STATE_PENDING, STATE_ADJUDICATED, STATE_SUBMITTED, STATE_ACCEPTED,
    ]
    assert done.changed_at == FIXED.isoformat()
    store.close()


def test_illegal_skip_detected_to_submitted_reports_current_state():
    store, sm = _machine()
    with pytest.raises(WorkflowError) as exc:
        sm.transition(ROW, BATCH, STATE_SUBMITTED, operator="clerk_wang")
    assert exc.value.code == "WORKFLOW_ILLEGAL_TRANSITION"
    assert exc.value.current_state == STATE_DETECTED
    assert "当前状态：detected" in str(exc.value)
    assert sm.current(ROW, BATCH) == STATE_DETECTED
    store.close()


def test_terminal_accepted_cannot_go_back_to_detected():
    store, sm = _machine()
    _to_submitted(sm)
    sm.transition(ROW, BATCH, STATE_ACCEPTED, operator="his", reason="CORR-0002")
    with pytest.raises(WorkflowError) as exc:
        sm.transition(ROW, BATCH, STATE_DETECTED, operator="clerk_wang")
    assert exc.value.code == "WORKFLOW_ILLEGAL_TRANSITION"
    assert exc.value.current_state == STATE_ACCEPTED
    store.close()


def test_unadjudicated_row_cannot_be_submitted():
    """手工把裁定结论清空后，submitted 进入条件必须拦住。"""
    store, sm = _machine()
    _to_adjudicated(sm)
    store.conn.execute(
        "UPDATE adjudications SET conclusion='' WHERE row_id=? AND batch_id=?", (ROW, BATCH)
    )
    with pytest.raises(WorkflowError) as exc:
        sm.transition(ROW, BATCH, STATE_SUBMITTED, operator="supervisor_li")
    assert exc.value.code == "WORKFLOW_MISSING_ADJUDICATION"
    assert "未裁定" in str(exc.value)
    store.close()


def test_unsigned_row_cannot_be_submitted():
    store, sm = _machine()
    _to_adjudicated(sm)
    store.conn.execute(
        "UPDATE adjudications SET signed=0 WHERE row_id=? AND batch_id=?", (ROW, BATCH)
    )
    with pytest.raises(WorkflowError) as exc:
        sm.transition(ROW, BATCH, STATE_SUBMITTED, operator="supervisor_li")
    assert exc.value.code == "WORKFLOW_UNSIGNED"
    store.close()


def test_non_approved_conclusion_cannot_be_submitted():
    store, sm = _machine()
    _to_adjudicated(sm, _adjud(conclusion="需补材料", note="缺出院记录"))
    with pytest.raises(WorkflowError) as exc:
        sm.transition(ROW, BATCH, STATE_SUBMITTED, operator="supervisor_li")
    assert exc.value.code == "WORKFLOW_NOT_APPROVED"
    assert "认可差异" in str(exc.value)
    store.close()


def test_invalid_conclusion_rejected_on_entering_adjudicated():
    store, sm = _machine()
    sm.transition(ROW, BATCH, STATE_PENDING, operator="clerk_wang")
    with pytest.raises(WorkflowError) as exc:
        sm.transition(
            ROW, BATCH, STATE_ADJUDICATED, operator="nurse_zhang",
            adjudication=_adjud(conclusion="也许"),
        )
    assert exc.value.code == "WORKFLOW_INVALID_CONCLUSION"
    store.close()


def test_same_adjudicator_and_signer_rejected():
    store, sm = _machine()
    sm.transition(ROW, BATCH, STATE_PENDING, operator="clerk_wang")
    with pytest.raises(WorkflowError) as exc:
        sm.transition(
            ROW, BATCH, STATE_ADJUDICATED, operator="nurse_zhang",
            adjudication=_adjud(signer="nurse_zhang"),
        )
    assert exc.value.code == "WORKFLOW_SAME_PERSON"
    store.close()


def test_supplement_conclusion_requires_note():
    store, sm = _machine()
    sm.transition(ROW, BATCH, STATE_PENDING, operator="clerk_wang")
    with pytest.raises(WorkflowError) as exc:
        sm.transition(
            ROW, BATCH, STATE_ADJUDICATED, operator="nurse_zhang",
            adjudication=_adjud(conclusion="需补材料", note=""),
        )
    assert exc.value.code == "WORKFLOW_NOTE_REQUIRED"
    store.close()


def test_withdraw_adjudicated_clears_columns_and_keeps_old_conclusion_in_history():
    store, sm = _machine()
    _to_adjudicated(sm)
    sm.withdraw(ROW, BATCH, operator="nurse_zhang", reason="护士长改判")
    assert sm.current(ROW, BATCH) == STATE_PENDING
    current = store.conn.execute(
        "SELECT conclusion, signer, signed FROM adjudications WHERE row_id=? AND batch_id=?",
        (ROW, BATCH),
    ).fetchone()
    assert current["conclusion"] == "" and current["signed"] == 0
    history = sm.history(ROW, BATCH)
    assert history[-1]["from_state"] == STATE_ADJUDICATED
    assert history[-1]["to_state"] == STATE_PENDING
    # 撤回的历史行保存被清空前的旧结论快照
    assert history[-1]["conclusion"] == "认可差异"
    assert history[-1]["operator"] == "nurse_zhang"
    store.close()


def test_rejected_to_pending_requires_second_confirmation_and_logs_audit():
    store, sm = _machine()
    _to_submitted(sm)
    sm.transition(ROW, BATCH, STATE_REJECTED, operator="his", reason="项目编码不存在")
    with pytest.raises(WorkflowError) as exc:
        sm.withdraw(ROW, BATCH, operator="nurse_zhang")
    assert exc.value.code == "WORKFLOW_NEEDS_CONFIRM"
    sm.withdraw(ROW, BATCH, operator="supervisor_li", reason="主管二次确认重裁", force=True)
    assert sm.current(ROW, BATCH) == STATE_PENDING
    audit = store.conn.execute(
        "SELECT * FROM run_audit WHERE batch_id=? AND event='撤回落二次确认'", (BATCH,)
    ).fetchall()
    assert len(audit) == 1 and "supervisor_li" in audit[0]["payload"]
    store.close()


def test_history_records_operator_batch_and_timestamp():
    store, sm = _machine()
    _to_adjudicated(sm)
    rows = sm.history(ROW, BATCH)
    assert len(rows) == 2
    assert all(r["batch_id"] == BATCH for r in rows)
    assert all(r["changed_at"] == FIXED.isoformat() for r in rows)
    assert [r["operator"] for r in rows] == ["clerk_wang", "nurse_zhang"]
    store.close()


def test_can_transition_has_no_side_effect():
    store, sm = _machine()
    assert sm.can_transition(ROW, BATCH, STATE_PENDING, operator="clerk_wang") is True
    assert sm.can_transition(ROW, BATCH, STATE_SUBMITTED, operator="clerk_wang") is False
    assert sm.current(ROW, BATCH) == STATE_DETECTED
    assert sm.history(ROW, BATCH) == []
    store.close()


def test_rejected_path_keeps_reason_in_history():
    store, sm = _machine()
    _to_submitted(sm)
    sm.transition(ROW, BATCH, STATE_REJECTED, operator="his", reason="HIS 拒收：项目编码不存在")
    assert sm.current(ROW, BATCH) == STATE_REJECTED
    assert sm.history(ROW, BATCH)[-1]["reason"] == "HIS 拒收：项目编码不存在"
    store.close()
