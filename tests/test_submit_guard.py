"""task49：submit 前置校验（非 0 退出码语义）、退避重试与部分成功续提。

【替身声明】``httpx.MockTransport`` 只作 tests/ 数据层网络替身；
被测对象是真实 SubmitClient / 重试编排逻辑。取消请求计数断言即证明"拒绝时零请求"。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import httpx
import pytest

from inpatient_bed_day.facts.store import FactStore
from inpatient_bed_day.models import Adjudication
from inpatient_bed_day.workflow.guard import (
    SubmitBlockedError,
    SubmitRejectedError,
    ensure_submittable,
    format_rejections,
    preflight_check,
    submit_batch,
)
from inpatient_bed_day.workflow.state_machine import STATE_ADJUDICATED, STATE_PENDING, StateMachine
from inpatient_bed_day.workflow.submit import (
    RetryPolicy,
    SubmitClient,
    build_request_body,
    idempotency_key,
    submit_correction,
)

ENV = {"HIS_API_BASE_URL": "https://his.example.com", "HIS_API_TOKEN": "test-token-guard"}
BATCH = "B20260314-G1"
FIXED = datetime(2026, 3, 14, 12, 0, tzinfo=timezone(timedelta(hours=8)))


def _row(index: int, **changes) -> dict:
    row = {
        "row_id": f"R{index:03d}",
        "encounter_no": f"ENC-G{index:03d}",
        "fee_item_code": "BED-DAY-A",
        "fee_item_name": "床位费",
        "period_start": date(2026, 3, index),
        "period_end": date(2026, 3, index + 4),
        "billed_days": 5.0,
        "restored_days": 3.5,
        "diff_days": 1.5,
        "basis_refs": [{"source_file": "床位费明细.csv", "row_no": index, "field": "计费天数"}],
        "adjudication": {"row_id": f"R{index:03d}", "adjudicator": "nurse_zhang",
                         "conclusion": "认可差异", "note": "", "signer": "supervisor_li"},
        "batch_id": BATCH,
        "conclusion": "认可差异",
        "signer": "supervisor_li",
        "signed": True,
        "state": STATE_ADJUDICATED,
        "data_status": "ok",
    }
    row.update(changes)
    return row


def _machine(rows):
    store = FactStore()
    sm = StateMachine(store, clock=lambda: FIXED)
    for row in rows:
        rid = row["row_id"]
        sm.transition(rid, BATCH, STATE_PENDING, operator="clerk_wang")
        sm.transition(
            rid, BATCH, STATE_ADJUDICATED, operator="nurse_zhang",
            adjudication=Adjudication(
                row_id=rid, adjudicator="nurse_zhang", conclusion="认可差异",
                signer="supervisor_li", signed=True,
            ),
        )
    return store, sm


def _client(handler):
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return SubmitClient(environ=ENV, transport=httpx.MockTransport(wrapped)), seen


def _accepted(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"correction_no": "CORR-" + request.headers["Idempotency-Key"][:6],
                                     "status": "accepted", "accepted_days": 1.5, "reason": ""})


def _policy(delays=None, random=lambda: 0.0):
    return RetryPolicy(max_retries=3, base_delay=0.01, jitter=0.5,
                       sleep=delays.append if delays is not None else (lambda _: None),
                       random=random)


def test_preflight_model_degraded_rejects_without_any_request(capsys):
    rows = [_row(1)]
    store, sm = _machine(rows)
    client, seen = _client(_accepted)
    with pytest.raises(SubmitRejectedError) as exc:
        submit_batch(client, store, sm, rows, BATCH, model_degraded=True)
    assert exc.value.code == "SUBMIT_PREFLIGHT_REJECTED"
    assert seen == []
    assert "MODEL_DEGRADED" in capsys.readouterr().out
    client.close(); store.close()


@pytest.mark.parametrize(
    "changes,expected_code",
    [
        ({"data_status": "口径待定"}, "CONVENTION_PENDING"),
        ({"signed": False}, "NOT_SIGNED"),
        ({"conclusion": ""}, "NOT_ADJUDICATED"),
        ({"conclusion": "不认可"}, "NOT_ADJUDICATED"),
        ({"data_status": "data_unavailable"}, "DATA_UNAVAILABLE"),
    ],
)
def test_each_preflight_category_rejects_without_request(changes, expected_code, capsys):
    """五类前置校验各一条：均非 0 退出语义，且不发出任何请求。"""
    row = _row(1, **changes)
    rows = [row]
    store, sm = _machine([_row(1)])
    client, seen = _client(_accepted)
    with pytest.raises(SubmitRejectedError) as exc:
        submit_batch(client, store, sm, rows, BATCH)
    assert expected_code in [item.code for item in exc.value.rejections]
    output = capsys.readouterr().out
    assert "处理人" in output and "未发出任何请求" in output
    assert seen == []
    client.close(); store.close()


def test_rejection_list_lists_row_reason_and_owner():
    rows = [_row(1, signed=False, conclusion=""), _row(2, data_status="口径待定")]
    rejections = preflight_check(rows)
    codes = {item.code for item in rejections}
    assert {"NOT_SIGNED", "NOT_ADJUDICATED", "CONVENTION_PENDING"}.issubset(codes)
    assert all(item.row_id and item.reason and item.owner for item in rejections)
    report = format_rejections(rejections)
    assert "行 R001" in report and "处理人：" in report


def test_ensure_submittable_passes_clean_rows():
    ensure_submittable([_row(1), _row(2)])
    assert preflight_check([_row(1)]) == []


def test_timeout_retries_three_times_with_exponential_jitter():
    delays: list[float] = []
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        raise httpx.ReadTimeout("timeout")

    client, seen = _client(handler)
    with pytest.raises(Exception) as exc:
        submit_correction(client, _row(1), policy=_policy(delays, random=lambda: 1.0))
    assert getattr(exc.value, "code", "") == "SUBMIT_TIMEOUT"
    assert attempts["n"] == 4  # 初次 + 3 次重试
    assert len(seen) == 4
    assert delays == pytest.approx([0.015, 0.03, 0.06])
    client.close()


def test_5xx_retries_but_4xx_does_not():
    counts = {"500": 0, "400": 0}

    client, seen = _client(lambda request: httpx.Response(200))
    five = _row(1)
    four = _row(2)
    five_key = idempotency_key(five)

    def handler(request):
        if request.headers["Idempotency-Key"] == five_key:
            counts["500"] += 1
            return httpx.Response(500, text="boom")
        counts["400"] += 1
        return httpx.Response(400, json={"error": "bad request"})

    client.close()
    client, seen = _client(handler)
    submit_correction(client, five, policy=_policy())
    submit_correction(client, four, policy=_policy())
    assert counts["500"] == 4 and len(seen) >= 4
    assert counts["400"] == 1
    client.close()


def test_rejected_receipt_is_not_retried():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(200, json={"correction_no": "C-REJ", "status": "rejected",
                                         "accepted_days": None, "reason": "项目编码不存在"})

    rows = [_row(1)]
    store, sm = _machine(rows)
    client, seen = _client(handler)
    result = submit_batch(client, store, sm, rows, BATCH, policy=_policy())
    assert calls["n"] == 1 and len(seen) == 1
    assert result.succeeded[0]["status"] == "rejected"
    client.close(); store.close()


def test_partial_success_resume_skips_already_submitted_rows():
    def handler(request):
        key = request.headers["Idempotency-Key"]
        if key == idempotency_key(_row(3)):
            return httpx.Response(400, json={"error": "业务拒绝"})
        return _accepted(request)

    rows = [_row(1), _row(2), _row(3)]
    store, sm = _machine(rows)
    client, seen = _client(handler)
    first = submit_batch(client, store, sm, rows, BATCH, policy=_policy())
    assert len(first.succeeded) == 2 and len(first.failed) == 1

    seen.clear()
    second = submit_batch(client, store, sm, rows, BATCH, policy=_policy())
    assert len(second.skipped) == 2
    assert len(seen) == 1  # 仅续提失败的第 3 行
    assert seen[0].headers["Idempotency-Key"] == idempotency_key(_row(3))
    client.close(); store.close()


def test_idempotency_violation_blocks_remaining_rows_in_batch():
    rows = [_row(1), _row(2), _row(3)]
    store, sm = _machine(rows)
    client, seen = _client(_accepted)
    submit_batch(client, store, sm, rows, BATCH, policy=_policy())  # 三行均成功落库

    seen.clear()

    def conflicting(request):
        if request.headers["Idempotency-Key"] == idempotency_key(_row(2)):
            return httpx.Response(200, json={"correction_no": "CORR-DUPLICATE", "status": "accepted",
                                             "accepted_days": 1.5, "reason": ""})
        return _accepted(request)

    client2, seen2 = _client(conflicting)
    with pytest.raises(SubmitBlockedError) as exc:
        submit_batch(client2, store, sm, rows, BATCH, policy=_policy(), force_resubmit=True)
    assert exc.value.code == "IDEMPOTENCY_VIOLATION"
    # 显式重投：第 1 行重投同号（duplicate），第 2 行返回不同单号即阻断，第 3 行无请求
    assert len(seen2) == 2
    assert idempotency_key(_row(3)) not in [request.headers["Idempotency-Key"] for request in seen2]
    assert store.conn.execute(
        "SELECT COUNT(*) FROM run_audit WHERE event='本批提交阻断'"
    ).fetchone()[0] == 1
    client.close(); client2.close(); store.close()
