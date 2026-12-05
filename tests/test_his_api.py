"""task 7/19：HIS 开放接口适配器的正常分页、幂等与失败路径。

HTTP 用 httpx 真实协议，测试替身用 httpx.MockTransport（只在 tests 数据层）。
"""

from __future__ import annotations

from datetime import date

import httpx
import pytest

from inpatient_bed_day.adapters.base import (
    ADAPTER_AUTH_EXPIRED,
    ADAPTER_FORBIDDEN,
    ADAPTER_PARTIAL_SUCCESS,
    ADAPTER_RECEIPT_ERROR,
    ADAPTER_TIMEOUT,
    ADAPTER_UNREACHABLE,
    COMPLETE_SUCCESS,
    PARTIAL_SUCCESS,
    FetchWindow,
    event_fingerprint,
)
from inpatient_bed_day.adapters.his_api import HisApiAdapter
from inpatient_bed_day.ingest_xlsx import IngestError

WINDOW = FetchWindow(date(2026, 3, 1), date(2026, 3, 5))
BASE = "https://his.invalid.local"
TOKEN = "test-token"

ROW_1 = {
    "encounter_no": "ENC-HIS-001", "event_type": "admit",
    "occurred_at": "2026-03-01T09:00:00+08:00", "occurred_at_end": None,
    "ward_code": "普外一区", "bed_no": "P01", "source_kind": "his_event",
    "source_file": "HIS床位事件流", "row_no": 2, "field": "occurred_at",
    "remark": "", "relative_time_expr": None, "parse_status": "parsed",
}
ROW_2 = {
    "encounter_no": "ENC-HIS-001", "event_type": "transfer",
    "occurred_at": "2026-03-03T10:00:00+08:00", "occurred_at_end": None,
    "ward_code": "骨科二区", "bed_no": "O02", "source_kind": "his_event",
    "source_file": "HIS床位事件流", "row_no": 3, "field": "occurred_at",
    "remark": "", "relative_time_expr": None, "parse_status": "parsed",
}
ROW_3 = {
    "encounter_no": "ENC-HIS-001", "event_type": "discharge",
    "occurred_at": "2026-03-05T11:00:00+08:00", "occurred_at_end": None,
    "ward_code": "骨科二区", "bed_no": "O02", "source_kind": "his_event",
    "source_file": "HIS床位事件流", "row_no": 4, "field": "occurred_at",
    "remark": "", "relative_time_expr": None, "parse_status": "parsed",
}


def make_adapter(handler, **kwargs) -> HisApiAdapter:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return HisApiAdapter(BASE, TOKEN, client=client, **kwargs)


def test_正常分页_游标推进与审计() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert request.url.params["from"] == "2026-03-01"
        assert request.url.params["to"] == "2026-03-05"
        cursor = request.url.params.get("cursor")
        if cursor is None:
            return httpx.Response(200, json={"status": "ok", "events": [ROW_1, ROW_2], "next_cursor": "p2", "total_pages": 2})
        assert cursor == "p2"
        return httpx.Response(200, json={"status": "ok", "events": [ROW_3], "next_cursor": None, "total_pages": 2})

    adapter = make_adapter(handler)
    events = adapter.fetch("ENC-HIS-001", WINDOW)
    assert len(events) == 2 + 1
    assert [e.event_type.value for e in events] == ["admit", "transfer", "discharge"]
    assert len(calls) == 2
    assert [p["count"] for p in adapter.last_page_audit] == [2, 1]
    assert [p["cursor"] for p in adapter.last_page_audit] == [None, "p2"]
    assert adapter.last_summary["status"] == COMPLETE_SUCCESS


def test_401凭据失效_不自动重试() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(401, json={"message": "token expired"})

    with pytest.raises(IngestError) as exc:
        make_adapter(handler).fetch("ENC-HIS-001", WINDOW)
    assert exc.value.code == ADAPTER_AUTH_EXPIRED
    assert "HIS_API_TOKEN" in exc.value.hint
    assert len(calls) == 1  # 凭据失效不自动重试


def test_403越权_报禁止码() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "forbidden"})

    with pytest.raises(IngestError) as exc:
        make_adapter(handler).fetch("ENC-HIS-001", WINDOW)
    assert exc.value.code == ADAPTER_FORBIDDEN
    assert "数据权限" in exc.value.hint


def test_超时_报超时码() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("read timeout")

    with pytest.raises(IngestError) as exc:
        make_adapter(handler).fetch("ENC-HIS-001", WINDOW)
    assert exc.value.code == ADAPTER_TIMEOUT


def test_连接不可达_报不可达码() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    with pytest.raises(IngestError) as exc:
        make_adapter(handler).fetch("ENC-HIS-001", WINDOW)
    assert exc.value.code == ADAPTER_UNREACHABLE


def test_回执错误码_HTTP200也报错() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "error", "code": "E_BED_VIEW", "message": "视图不可用"})

    with pytest.raises(IngestError) as exc:
        make_adapter(handler).fetch("ENC-HIS-001", WINDOW)
    assert exc.value.code == ADAPTER_RECEIPT_ERROR
    assert "E_BED_VIEW" in str(exc.value)


def test_部分成功_已取页保留且标PARTIAL_SUCCESS() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("cursor") is None:
            return httpx.Response(200, json={"status": "ok", "events": [ROW_1, ROW_2], "next_cursor": "p2", "total_pages": 2})
        return httpx.Response(500, json={"message": "page 2 failed"})

    adapter = make_adapter(handler)
    with pytest.raises(IngestError) as exc:
        adapter.fetch("ENC-HIS-001", WINDOW)
    assert exc.value.code == ADAPTER_PARTIAL_SUCCESS
    assert len(exc.value.partial_events) == 2  # 已取页数据保留
    assert exc.value.page_summary["status"] == PARTIAL_SUCCESS
    assert exc.value.page_summary["missing_pages"] == [2]
    assert exc.value.page_summary["failure_code"] == ADAPTER_RECEIPT_ERROR
    assert adapter.last_summary["status"] == PARTIAL_SUCCESS


def test_幂等重投_两次结果集合相等且不重复请求() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"status": "ok", "events": [ROW_1, ROW_2], "next_cursor": None})

    adapter = make_adapter(handler)
    first = adapter.fetch("ENC-HIS-001", WINDOW)
    second = adapter.fetch("ENC-HIS-001", WINDOW)
    assert [event_fingerprint(e) for e in first] == [event_fingerprint(e) for e in second]
    assert len(calls) == 1  # 第二次重投走请求指纹缓存
    assert adapter.last_summary["idempotent_replay"] is True


def test_缺凭据_明确错误码() -> None:
    with pytest.raises(IngestError) as exc:
        HisApiAdapter(base_url=None, token=None, environ={}).fetch("ENC-HIS-001", WINDOW)
    assert exc.value.code == "CONFIG_MISSING_CREDENTIAL"
    assert "HIS_API_BASE_URL" in str(exc.value)


# --------------------------------------------------------------------------
# 多来源合并去重（task 7 第 2 步）
# --------------------------------------------------------------------------


def test_多来源同源事件归并去重并保留全部出处() -> None:
    from inpatient_bed_day.adapters.merge import merge_events
    from inpatient_bed_day.models import EventType, OccupancyEvent, SourceKind

    his = OccupancyEvent(
        encounter_no="ENC-MERGE-001", event_type=EventType.ADMIT,
        occurred_at=__import__("datetime").datetime(2026, 3, 1, 9, tzinfo=__import__("datetime").timezone.utc),
        ward_code="W1", bed_no="B01", source_kind=SourceKind.HIS_EVENT,
        source_file="HIS事件流", row_no=2, field="occurred_at",
    )
    nursing = his.model_copy(deep=True)
    nursing.source_kind = SourceKind.LEAVE_REGISTRY
    nursing.source_file = "护理登记.xlsx"
    nursing.row_no = 9

    result = merge_events([("his_event", [his]), ("leave_registry", [nursing])])
    assert len(result.events) == 1
    assert result.summary["duplicate_groups"] == 1
    assert result.summary["conflict_groups"] == 0
    provenance = result.duplicates[0]["provenance"]
    assert {p["source_file"] for p in provenance} == {"HIS事件流", "护理登记.xlsx"}
    assert {p["row_no"] for p in provenance} == {2, 9}
    assert "出处合并" in (result.events[0].remark or "")


def test_多来源冲突_并列保留不合并() -> None:
    from inpatient_bed_day.adapters.merge import merge_events
    from inpatient_bed_day.models import EventType, OccupancyEvent, SourceKind

    at = __import__("datetime").datetime(2026, 3, 1, 9, tzinfo=__import__("datetime").timezone.utc)
    his = OccupancyEvent(
        encounter_no="ENC-MERGE-002", event_type=EventType.ADMIT, occurred_at=at,
        ward_code="W1", bed_no="B01", source_kind=SourceKind.HIS_EVENT,
        source_file="HIS事件流", row_no=2, field="occurred_at",
    )
    nursing = his.model_copy(deep=True)
    nursing.ward_code = "W2"  # 护理登记写了一个 HIS 没有的病区码 → 冲突
    nursing.source_kind = SourceKind.LEAVE_REGISTRY
    nursing.source_file = "护理登记.xlsx"
    nursing.row_no = 12

    result = merge_events([("his_event", [his]), ("leave_registry", [nursing])])
    assert len(result.events) == 2
    assert result.summary["status"] == "CONFLICT"
    assert len(result.conflicts) == 1
    assert "来源不一致" in result.conflicts[0]["差异"]
