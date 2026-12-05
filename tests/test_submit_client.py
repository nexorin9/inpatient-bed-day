"""task47：费用更正单客户端契约——URL / 方法 / 头 / 11 字段请求体逐项断言。

【替身声明】本文件用 ``httpx.MockTransport`` 作**测试数据层替身**，
只替换网络传输，不替换被测客户端逻辑；生产路径是真实 HTTP（源码默认 httpx.Client）。
凭据同样只用测试环境变量占位串，不是最终对接方式。
"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path

import httpx
import pytest

from inpatient_bed_day.config import ConfigError
from inpatient_bed_day.models import Adjudication
from inpatient_bed_day.workflow.submit import (
    BODY_FIELDS,
    CORRECTION_PATH,
    SubmitClient,
    build_request_body,
    idempotency_key,
)

ENV = {
    "HIS_API_BASE_URL": "https://his.example.com/",
    "HIS_API_TOKEN": "test-token-9f8e7d",
}


def _row() -> dict:
    return {
        "encounter_no": "ENC-S001",
        "fee_item_code": "BED-DAY-A",
        "fee_item_name": "床位费",
        "period_start": date(2026, 3, 1),
        "period_end": date(2026, 3, 5),
        "billed_days": 5.0,
        "restored_days": 3.5,
        "diff_days": 1.5,
        "basis_refs": [
            {"source_file": "外出请假与借用床登记.xlsx", "row_no": 3, "field": "外出时间", "excerpt": "不应提交"},
            {"source_file": "床位费明细.csv", "row_no": 2, "field": "计费天数"},
        ],
        "adjudication": {
            "row_id": "R001", "adjudicator": "nurse_zhang", "conclusion": "认可差异",
            "note": "核对入科单第 3 行", "signer": "supervisor_li", "extra": "不应提交",
        },
        "batch_id": "B20260314-01",
    }


def _client(handler=None):
    seen: list[httpx.Request] = []

    def default_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"correction_no": "CORR-0001", "status": "accepted",
                                         "accepted_days": 1.5, "reason": ""})

    client = SubmitClient(environ=ENV, transport=httpx.MockTransport(handler or default_handler))
    return client, seen


def test_post_url_and_method():
    client, seen = _client()
    client.post(build_request_body(_row()), idempotency_key(_row()))
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "https://his.example.com" + CORRECTION_PATH
    client.close()


def test_bearer_header_comes_from_environment():
    client, seen = _client()
    client.post(build_request_body(_row()), idempotency_key(_row()))
    assert seen[0].headers["Authorization"] == f"Bearer {ENV['HIS_API_TOKEN']}"
    client.close()


def test_idempotency_header_is_sha256_of_three_tuple():
    client, seen = _client()
    row = _row()
    expected = hashlib.sha256("ENC-S001|BED-DAY-A|2026-03-01".encode("utf-8")).hexdigest()
    client.post(build_request_body(row), idempotency_key(row))
    assert seen[0].headers["Idempotency-Key"] == expected
    assert len(expected) == 64
    client.close()


def test_request_body_has_exactly_eleven_field_spec():
    body = build_request_body(_row())
    assert tuple(body) == BODY_FIELDS
    assert len(body) == 11


def test_request_body_field_values_serialized():
    import json

    body = build_request_body(_row())
    assert body["encounter_no"] == "ENC-S001"
    assert body["fee_item_code"] == "BED-DAY-A"
    assert body["fee_item_name"] == "床位费"
    assert body["period_start"] == "2026-03-01"
    assert body["period_end"] == "2026-03-05"
    assert body["billed_days"] == 5.0
    assert body["restored_days"] == 3.5
    assert body["diff_days"] == 1.5
    assert body["batch_id"] == "B20260314-01"
    # HTTP 请求体确实按该序列化结果发出
    client, seen = _client()
    client.post(body, idempotency_key(_row()))
    sent = json.loads(seen[0].content)
    assert sent == body
    client.close()


def test_basis_refs_carry_only_source_row_field():
    body = build_request_body(_row())
    assert body["basis_refs"] == [
        {"source_file": "外出请假与借用床登记.xlsx", "row_no": 3, "field": "外出时间"},
        {"source_file": "床位费明细.csv", "row_no": 2, "field": "计费天数"},
    ]


def test_adjudication_subobject_has_expected_keys():
    body = build_request_body(_row())
    assert body["adjudication"] == {
        "row_id": "R001", "adjudicator": "nurse_zhang", "conclusion": "认可差异",
        "note": "核对入科单第 3 行", "signer": "supervisor_li",
    }


def test_adjudication_model_serializes_from_pydantic():
    row = _row()
    row["adjudication"] = Adjudication(
        row_id="R002", adjudicator="nurse_li", conclusion="认可差异",
        signer="supervisor_zhao", signed=True,
    )
    body = build_request_body(row)
    assert body["adjudication"]["row_id"] == "R002"
    assert body["adjudication"]["signer"] == "supervisor_zhao"


def test_idempotency_key_stable_and_row_specific():
    row = _row()
    assert idempotency_key(row) == idempotency_key(dict(row))
    other = dict(row, fee_item_code="BED-DAY-B")
    assert idempotency_key(other) != idempotency_key(row)


def test_missing_credentials_raise_config_error():
    with pytest.raises(ConfigError) as exc:
        SubmitClient(environ={}, transport=httpx.MockTransport(lambda request: httpx.Response(200)))
    assert exc.value.code == "CONFIG_MISSING_CREDENTIAL"
    assert "HIS_API_BASE_URL" in str(exc.value)


def test_source_has_no_hardcoded_token():
    source = (Path(__file__).resolve().parents[1] / "src" / "inpatient_bed_day" / "workflow" / "submit.py").read_text(encoding="utf-8")
    assert 'get_credential("HIS_API_TOKEN"' in source
    assert re.search(r"Bearer\s+[A-Za-z0-9_\-]{8,}", source) is None
    assert ENV["HIS_API_TOKEN"] not in source


def test_trailing_slash_in_base_url_is_normalized():
    client, seen = _client()
    client.post(build_request_body(_row()), idempotency_key(_row()))
    assert "//api" not in str(seen[0].url)
    client.close()
