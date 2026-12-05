"""task48：回执严格校验、accepted / rejected 回写、二次冲正防护与转人工。

替身说明：回执由本地 dict / httpx.Response 构造，只作测试数据；
客户端 HTTP 替身仅在 test_submit_client.py 的 tests/ 数据层出现。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from inpatient_bed_day.facts.store import FactStore
from inpatient_bed_day.models import Adjudication
from inpatient_bed_day.workflow.receipt import (
    IdempotencyViolation,
    ReceiptError,
    apply_receipt,
    parse_receipt,
)
from inpatient_bed_day.workflow.state_machine import (
    STATE_ACCEPTED,
    STATE_ADJUDICATED,
    STATE_PENDING,
    STATE_REJECTED,
    STATE_SUBMITTED,
    StateMachine,
)

FIXED = datetime(2026, 3, 14, 11, 0, tzinfo=timezone(timedelta(hours=8)))
ROW = "ENC-P001|BED-DAY-A|2026-03-01"
BATCH = "B20260314-01"
KEY = "key-" + "a" * 64


def _machine():
    store = FactStore()
    sm = StateMachine(store, clock=lambda: FIXED)
    sm.transition(ROW, BATCH, STATE_PENDING, operator="clerk_wang")
    sm.transition(
        ROW, BATCH, STATE_ADJUDICATED, operator="nurse_zhang",
        adjudication=Adjudication(
            row_id=ROW, adjudicator="nurse_zhang", conclusion="认可差异",
            note="入科单第 3 行", signer="supervisor_li", signed=True,
        ),
    )
    sm.transition(ROW, BATCH, STATE_SUBMITTED, operator="supervisor_li")
    return store, sm


def _receipt(status="accepted", correction_no="CORR-0001", accepted_days=1.5, reason=""):
    return parse_receipt({
        "correction_no": correction_no, "status": status,
        "accepted_days": accepted_days, "reason": reason,
    })


def _apply(store, sm, receipt, key=KEY, diff=1.5):
    return apply_receipt(
        store, sm, row_id=ROW, batch_id=BATCH, idempotency_key=key,
        receipt=receipt, submitted_diff_days=diff,
        clock=lambda: FIXED,
    )


def test_parse_accepted_receipt():
    receipt = _receipt()
    assert receipt.status == "accepted"
    assert receipt.correction_no == "CORR-0001"
    assert receipt.accepted_days == 1.5
    assert receipt.raw["status"] == "accepted"


def test_parse_rejected_receipt():
    receipt = _receipt(status="rejected", accepted_days=None, reason="项目编码不存在")
    assert receipt.status == "rejected" and receipt.reason == "项目编码不存在"


def test_missing_field_raises_with_raw_archived():
    payload = {"correction_no": "C1", "status": "accepted", "accepted_days": 1.5}
    with pytest.raises(ReceiptError) as exc:
        parse_receipt(payload)
    assert exc.value.code == "ADAPTER_RECEIPT_INVALID"
    assert exc.value.raw == payload


def test_unknown_status_raises_with_raw_archived():
    payload = {"correction_no": "C1", "status": "pending", "accepted_days": 1.5, "reason": ""}
    with pytest.raises(ReceiptError) as exc:
        parse_receipt(payload)
    assert exc.value.code == "ADAPTER_RECEIPT_INVALID"
    assert "pending" in str(exc.value)


def test_non_json_response_keeps_raw_text():
    response = httpx.Response(200, text="gateway boom")
    with pytest.raises(ReceiptError) as exc:
        parse_receipt(response)
    assert exc.value.code == "ADAPTER_RECEIPT_INVALID"
    assert exc.value.raw == "gateway boom"


def test_accepted_applies_days_back_and_advances_state():
    store, sm = _machine()
    outcome = _apply(store, sm, _receipt())
    assert outcome.status == "accepted"
    assert sm.current(ROW, BATCH) == STATE_ACCEPTED
    row = store.conn.execute(
        "SELECT correction_no, status, accepted_days FROM submissions WHERE idempotency_key=?", (KEY,)
    ).fetchone()
    assert row["correction_no"] == "CORR-0001"
    assert row["status"] == "accepted" and row["accepted_days"] == "1.5"
    store.close()


def test_rejected_writes_reason_to_adjudication_note():
    store, sm = _machine()
    receipt = _receipt(status="rejected", correction_no="CORR-0002", reason="收费项目编码不存在")
    outcome = _apply(store, sm, receipt)
    assert outcome.status == "rejected" and sm.current(ROW, BATCH) == STATE_REJECTED
    note = store.conn.execute(
        "SELECT note FROM adjudications WHERE row_id=? AND batch_id=?", (ROW, BATCH)
    ).fetchone()["note"]
    assert "收费项目编码不存在" in note
    assert "入科单第 3 行" in note  # 护士长原说明不丢
    store.close()


def test_duplicate_receipt_returns_same_correction_number_without_new_row():
    store, sm = _machine()
    first = _apply(store, sm, _receipt())
    second = _apply(store, sm, _receipt())
    assert first.correction_no == second.correction_no == "CORR-0001"
    assert second.status == "duplicate"
    assert store.conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 1
    assert sm.current(ROW, BATCH) == STATE_ACCEPTED
    store.close()


def test_different_correction_number_on_same_key_is_blocked():
    store, sm = _machine()
    _apply(store, sm, _receipt(correction_no="CORR-0001"))
    with pytest.raises(IdempotencyViolation) as exc:
        _apply(store, sm, _receipt(correction_no="CORR-9999"))
    assert exc.value.code == "IDEMPOTENCY_VIOLATION"
    assert store.conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 1
    audit = store.conn.execute(
        "SELECT * FROM run_audit WHERE batch_id=? AND event='幂等冲突阻断'", (BATCH,)
    ).fetchall()
    assert len(audit) == 1 and "CORR-9999" in audit[0]["payload"]
    store.close()


def test_accepted_days_mismatch_goes_manual_without_rewriting_local_days():
    store, sm = _machine()
    outcome = _apply(store, sm, _receipt(accepted_days=2.0), diff=1.5)
    assert outcome.status == "manual_review"
    assert sm.current(ROW, BATCH) == STATE_SUBMITTED
    row = store.conn.execute(
        "SELECT status, accepted_days FROM submissions WHERE idempotency_key=?", (KEY,)
    ).fetchone()
    assert row["status"] == "accepted_pending_manual"
    assert row["accepted_days"] == "2.0"
    audit = store.conn.execute(
        "SELECT * FROM run_audit WHERE batch_id=? AND event='回执天数不一致转人工'", (BATCH,)
    ).fetchall()
    assert len(audit) == 1 and '"本地天数未改写": true' in audit[0]["payload"]
    store.close()


def test_receipt_for_unsubmitted_row_is_rejected():
    store = FactStore()
    sm = StateMachine(store, clock=lambda: FIXED)
    with pytest.raises(ReceiptError) as exc:
        _apply(store, sm, _receipt())
    assert exc.value.code == "RECEIPT_STATE_MISMATCH"
    store.close()
