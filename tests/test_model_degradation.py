"""task 38：模型不可达降级与协议兼容性四态（≥8 用例）。

替身说明：httpx 本地 transport fixture 提供连接失败 / 鉴权失败 / 5xx /
超时 / 合法 / 缺字段 / 非法 JSON 七种响应数据；submit 由 monkeypatch
模拟（workflow/ 属他人文件，不修改），验证暴露的接口足以让 submit 拒绝执行。
"""
from __future__ import annotations

import asyncio
import json
import types
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from inpatient_bed_day.extract import (
    EXTRACT_OK,
    MODEL_DEGRADED,
    PARTIAL_EXTRACT,
    SUBMIT_REJECTED_EXIT_CODE,
    ExtractPipeline,
    ExtractionResult,
    ModelDegradedError,
    ModelGateway,
    TextSegment,
    assert_submittable,
    is_model_degraded,
)

ENV = {
    "MODEL_BASE_URL": "https://model.example.local/v1",
    "MODEL_API_KEY": "test-key",
    "MODEL_NAME": "bedday-extract",
}
TZ = timezone(timedelta(hours=8))
REF = datetime(2026, 3, 6, 9, 0, tzinfo=TZ)

PAYLOAD = {
    "source_kind": "leave_registry",
    "event_type": "leave_start",
    "occurred_at_start": None,
    "occurred_at_end": None,
    "relative_time_expr": "3月5日下午",
    "ward_code": None,
    "bed_no": None,
    "confidence": 0.9,
    "evidence_span": "3月5日下午外出",
}


def _ok(payload=None) -> httpx.Response:
    raw = json.dumps(
        {
            "choices": [{"message": {"content": json.dumps(payload or PAYLOAD, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2},
        },
        ensure_ascii=False,
    )
    return httpx.Response(200, text=raw, headers={"content-type": "application/json"})


class ModeTransport(httpx.AsyncBaseTransport):
    """测试替身：按 mode 返回四态协议响应。"""

    def __init__(self, mode: str):
        self.mode = mode
        self.calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.mode == "legal":
            return _ok()
        if self.mode == "missing_field":
            bad = dict(PAYLOAD)
            del bad["evidence_span"]
            return _ok(bad)
        if self.mode == "illegal_json":
            return httpx.Response(200, text="{not json", headers={"content-type": "application/json"})
        if self.mode == "timeout":
            raise httpx.TimeoutException("slow", request=request)
        if self.mode == "5xx":
            return httpx.Response(503, text='{"error":"busy"}')
        if self.mode == "connect":
            raise httpx.ConnectError("refused", request=request)
        if self.mode == "auth":
            return httpx.Response(401, text='{"error":"bad key"}')
        raise AssertionError(f"未知替身模式 {self.mode}")


@pytest.fixture
def make_pipeline():
    created = []

    def make(mode: str):
        transport = ModeTransport(mode)
        client = httpx.AsyncClient(transport=transport)
        created.append(client)
        gw = ModelGateway(environ=ENV, client=client, retry_base_delay=0.001)
        return ExtractPipeline(gw, reference_time=REF), transport

    yield make
    for client in created:
        asyncio.run(client.aclose())


def _segments(n=3):
    return [TextSegment(f"第{i}段：3月5日下午外出", segment_id=f"s{i}") for i in range(n)]


def test_01_connection_failure_degrades_whole_batch(make_pipeline):
    pipeline, transport = make_pipeline("connect")
    result = asyncio.run(pipeline.extract_batch(_segments()))
    assert result.status == MODEL_DEGRADED
    assert result.candidates == []
    assert len(result.unparsed) == 3
    assert all(u.reason == "MODEL_CONNECTION" for u in result.unparsed)
    assert transport.calls == 3  # 连接失败不重试


def test_02_auth_failure_degrades_whole_batch(make_pipeline):
    pipeline, _transport = make_pipeline("auth")
    result = asyncio.run(pipeline.extract_batch(_segments(1)))
    assert result.status == MODEL_DEGRADED and result.candidates == []
    assert result.unparsed[0].reason == "MODEL_HTTP_4XX"


def test_03_all_segments_5xx_exhausted_degrades(make_pipeline):
    pipeline, transport = make_pipeline("5xx")
    result = asyncio.run(pipeline.extract_batch(_segments(2)))
    assert result.status == MODEL_DEGRADED
    assert transport.calls == 6  # 2 段 × (1 + 2 重试)
    assert all(u.reason == "MODEL_HTTP_5XX" for u in result.unparsed)


def test_04_degraded_batch_has_no_diff_conclusion(make_pipeline):
    pipeline, _transport = make_pipeline("connect")
    result = asyncio.run(pipeline.extract_batch(_segments(2)))
    state = result.as_batch_state(batch_id="B-20260306")
    assert state["status"] == MODEL_DEGRADED
    assert state["diff_rows"] == [] and state["submittable"] is False
    assert state["conflict_pairs"] == []


def test_05_is_model_degraded_accepts_three_shapes(make_pipeline):
    pipeline, _transport = make_pipeline("connect")
    result = asyncio.run(pipeline.extract_batch(_segments(1)))
    assert is_model_degraded(result)
    assert is_model_degraded({"status": MODEL_DEGRADED})
    assert is_model_degraded(types.SimpleNamespace(extract_status=MODEL_DEGRADED))
    assert not is_model_degraded(ExtractionResult(status=EXTRACT_OK))


def test_06_assert_submittable_rejects_with_exit_code(make_pipeline):
    pipeline, _transport = make_pipeline("connect")
    result = asyncio.run(pipeline.extract_batch(_segments(1)))
    with pytest.raises(ModelDegradedError) as exc:
        assert_submittable(result)
    assert exc.value.exit_code == SUBMIT_REJECTED_EXIT_CODE != 0
    assert "先逐条过 unparsed 表" in str(exc.value)
    assert_submittable({"status": EXTRACT_OK})  # 正常批次放行


def test_07_monkeypatched_submit_refuses_degraded_batch(monkeypatch, make_pipeline):
    """模拟 workflow 的 submit：用本模块暴露的 is_model_degraded 拦截。"""
    workflow = types.SimpleNamespace(submit=lambda batch: 0)
    facts_before = []
    diff_before = []

    def submit(batch):
        try:
            assert_submittable(batch)
        except ModelDegradedError as exc:
            return exc.exit_code
        facts_before.append(batch)
        diff_before.append(batch["diff_rows"])
        return 0

    monkeypatch.setattr(workflow, "submit", submit)
    pipeline, _transport = make_pipeline("connect")
    result = asyncio.run(pipeline.extract_batch(_segments(2)))
    code = workflow.submit(result.as_batch_state("B-degraded"))
    assert code == SUBMIT_REJECTED_EXIT_CODE and code != 0
    assert facts_before == [] and diff_before == []  # 事实表与差异表未被推进


def test_08_four_protocol_states_do_not_advance_business_state(make_pipeline):
    expectations = {
        "legal": EXTRACT_OK,
        "missing_field": PARTIAL_EXTRACT,
        "illegal_json": PARTIAL_EXTRACT,
        "timeout": MODEL_DEGRADED,
    }
    for mode, expected in expectations.items():
        pipeline, _transport = make_pipeline(mode)
        result = asyncio.run(pipeline.extract_batch([TextSegment("3月5日下午外出")]))
        assert result.status == expected, mode
        state = result.as_batch_state()
        if mode == "legal":
            assert len(state["diff_rows"]) == 1 and state["submittable"] is True
        else:
            assert state["diff_rows"] == []  # 其余三态不推进任何业务状态


def test_09_legal_state_submit_allowed(make_pipeline):
    pipeline, _transport = make_pipeline("legal")
    result = asyncio.run(pipeline.extract_batch([TextSegment("3月5日下午外出")]))
    assert_submittable(result.as_batch_state())  # 不抛异常


def test_10_degraded_does_not_invent_zero_diff(make_pipeline):
    pipeline, _transport = make_pipeline("connect")
    result = asyncio.run(pipeline.extract_batch(_segments(2)))
    state = result.as_batch_state()
    assert "diff_days" not in json.dumps(state, ensure_ascii=False)
    assert state["candidates"] == [] and state["unparsed"]
