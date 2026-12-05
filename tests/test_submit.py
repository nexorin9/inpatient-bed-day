"""task12 集大成：回填裁定 → 主管签署 → 幂等写回 HIS → 回执回写 → 重跑不冲正。

覆盖 task44 状态机与 task47 提交客户端的端到端链路；
每一步用真实 FactStore / openpyxl / httpx 客户端逻辑，
只有网络传输在 tests/ 数据层用 httpx.MockTransport 替身。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import httpx
import pytest

from inpatient_bed_day.facts.store import FactStore
from inpatient_bed_day.workflow import (
    STATE_ACCEPTED,
    STATE_ADJUDICATED,
    STATE_PENDING,
    STATE_REJECTED,
    SubmitClient,
    SubmitRejectedError,
    StateMachine,
    idempotency_key,
    parse_adjudication_sheet,
    submit_batch,
    write_adjudication_sheet,
)

ENV = {"HIS_API_BASE_URL": "https://his.example.com", "HIS_API_TOKEN": "test-token-e2e"}
BATCH = "B20260314-E2E"
FIXED = datetime(2026, 3, 14, 13, 0, tzinfo=timezone(timedelta(hours=8)))


def _sheet_row(index: int) -> dict:
    return {
        "行号": f"R{index:03d}",
        "住院号": f"ENC-E{index:03d}",
        "费用项目编码": "BED-DAY-A",
        "费用项目名称": "床位费",
        "账期起": f"2026-03-0{index}",
        "账期止": f"2026-03-0{index + 4}",
        "计费天数": "5",
        "还原占床天数": "3.5",
        "差值天数": "1.5",
        "裁定人": "nurse_zhang",
        "结论": "认可差异",
        "说明": "核对入科单第 3 行后认可差异",
        "签署": "supervisor_li",
    }


def _work_row(index: int, **changes) -> dict:
    sheet = _sheet_row(index)
    row = {
        "row_id": sheet["行号"],
        "encounter_no": sheet["住院号"],
        "fee_item_code": "BED-DAY-A",
        "fee_item_name": "床位费",
        "period_start": date(2026, 3, index),
        "period_end": date(2026, 3, index + 4),
        "billed_days": 5.0,
        "restored_days": 3.5,
        "diff_days": 1.5,
        "basis_refs": [
            {"source_file": "外出请假与借用床登记.xlsx", "row_no": 3, "field": "外出时间"},
            {"source_file": "床位费明细.csv", "row_no": 2, "field": "计费天数"},
        ],
        "adjudication": {
            "row_id": sheet["行号"], "adjudicator": "nurse_zhang", "conclusion": "认可差异",
            "note": sheet["说明"], "signer": "supervisor_li",
        },
        "batch_id": BATCH,
        "conclusion": "认可差异",
        "signer": "supervisor_li",
        "signed": True,
        "state": STATE_ADJUDICATED,
        "data_status": "ok",
    }
    row.update(changes)
    return row


def _machine():
    store = FactStore()
    sm = StateMachine(store, clock=lambda: FIXED)
    return store, sm


def _adjudicated_rows(sm: StateMachine, sheet_rows: list[dict], parsed) -> None:
    by_id = {item.row_id: item for item in parsed.submit_rows}
    for sheet in sheet_rows:
        rid = sheet["行号"]
        sm.transition(rid, BATCH, STATE_PENDING, operator="clerk_wang")
        sm.transition(rid, BATCH, STATE_ADJUDICATED, operator="nurse_zhang", adjudication=by_id[rid])


def _client(handler=None):
    seen: list[httpx.Request] = []

    def default_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"correction_no": "CORR-E2E-001", "status": "accepted",
                                         "accepted_days": 1.5, "reason": ""})

    target = handler or default_handler

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return target(request)

    return SubmitClient(environ=ENV, transport=httpx.MockTransport(wrapped)), seen


def _policy():
    from inpatient_bed_day.workflow.submit import RetryPolicy
    return RetryPolicy(max_retries=3, base_delay=0.001, jitter=0.0,
                       sleep=lambda _: None, random=lambda: 0.0)


def test_end_to_end_sheet_to_accepted_correction(tmp_path):
    sheet_path = write_adjudication_sheet(tmp_path / "裁定回填.xlsx", [_sheet_row(1)])
    parsed = parse_adjudication_sheet(sheet_path)
    assert [item.row_id for item in parsed.submit_rows] == ["R001"]

    store, sm = _machine()
    _adjudicated_rows(sm, [_sheet_row(1)], parsed)
    client, seen = _client()
    result = submit_batch(client, store, sm, [_work_row(1)], BATCH, policy=_policy())

    assert len(result.succeeded) == 1 and result.succeeded[0]["status"] == "accepted"
    assert sm.current("R001", BATCH) == STATE_ACCEPTED
    row = store.conn.execute("SELECT * FROM submissions").fetchone()
    assert row["correction_no"] == "CORR-E2E-001"
    assert row["idempotency_key"] == idempotency_key(_work_row(1))
    assert seen[0].headers["Authorization"] == "Bearer test-token-e2e"
    client.close(); store.close()


def test_second_batch_run_reuses_submission_without_second_correction(tmp_path):
    sheet_path = write_adjudication_sheet(tmp_path / "裁定回填.xlsx", [_sheet_row(1)])
    parsed = parse_adjudication_sheet(sheet_path)
    store, sm = _machine()
    _adjudicated_rows(sm, [_sheet_row(1)], parsed)
    client, seen = _client()
    submit_batch(client, store, sm, [_work_row(1)], BATCH, policy=_policy())
    first_count = store.conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]

    seen.clear()
    second = submit_batch(client, store, sm, [_work_row(1)], BATCH, policy=_policy())
    assert len(second.skipped) == 1 and seen == []
    assert store.conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == first_count == 1
    assert store.conn.execute("SELECT correction_no FROM submissions").fetchone()[0] == "CORR-E2E-001"
    client.close(); store.close()


def test_degraded_batch_submit_rejected_with_nonzero_error_code(tmp_path):
    sheet_path = write_adjudication_sheet(tmp_path / "裁定回填.xlsx", [_sheet_row(1)])
    parsed = parse_adjudication_sheet(sheet_path)
    store, sm = _machine()
    _adjudicated_rows(sm, [_sheet_row(1)], parsed)
    client, seen = _client()
    with pytest.raises(SubmitRejectedError) as exc:
        submit_batch(client, store, sm, [_work_row(1)], BATCH,
                     model_degraded=True, policy=_policy())
    assert exc.value.code == "SUBMIT_PREFLIGHT_REJECTED"  # CLI 层转非 0 退出码
    assert seen == []
    assert sm.current("R001", BATCH) == STATE_ADJUDICATED
    assert store.conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0
    client.close(); store.close()


def test_convention_pending_batch_submit_rejected(tmp_path):
    sheet_path = write_adjudication_sheet(tmp_path / "裁定回填.xlsx", [_sheet_row(1)])
    parsed = parse_adjudication_sheet(sheet_path)
    store, sm = _machine()
    _adjudicated_rows(sm, [_sheet_row(1)], parsed)
    client, seen = _client()
    with pytest.raises(SubmitRejectedError) as exc:
        submit_batch(client, store, sm, [_work_row(1, data_status="口径待定")], BATCH, policy=_policy())
    assert any(item.code == "CONVENTION_PENDING" for item in exc.value.rejections)
    assert seen == []
    client.close(); store.close()


def test_rejected_receipt_returns_reason_to_adjudication_sheet(tmp_path):
    sheet_path = write_adjudication_sheet(tmp_path / "裁定回填.xlsx", [_sheet_row(1)])
    parsed = parse_adjudication_sheet(sheet_path)
    store, sm = _machine()
    _adjudicated_rows(sm, [_sheet_row(1)], parsed)

    def handler(request):
        return httpx.Response(200, json={"correction_no": "CORR-E2E-REJ", "status": "rejected",
                                         "accepted_days": None, "reason": "床位费项目编码与 HIS 目录不一致"})

    client, _ = _client(handler)
    result = submit_batch(client, store, sm, [_work_row(1)], BATCH, policy=_policy())
    assert result.succeeded[0]["status"] == "rejected"
    assert sm.current("R001", BATCH) == STATE_REJECTED
    note = store.conn.execute(
        "SELECT note FROM adjudications WHERE row_id='R001' AND batch_id=?", (BATCH,)
    ).fetchone()["note"]
    assert "床位费项目编码与 HIS 目录不一致" in note
    client.close(); store.close()
