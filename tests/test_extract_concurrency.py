"""task 37：并发节流 / 重试退避 / 调用审计 / 部分成功（≥6 用例）。

替身说明：``AsyncBaseTransport`` 本地 fixture 只提供响应数据与可控延迟，
用于测量在途请求数；产品代码仍是真实 httpx 协议 + asyncio.Semaphore 限流。
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from inpatient_bed_day.extract import (
    EXTRACT_OK,
    MODEL_DEGRADED,
    PARTIAL_EXTRACT,
    AuditStore,
    ExtractPipeline,
    ModelGateway,
    TextSegment,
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


def _legal_response(payload: dict) -> httpx.Response:
    raw = json.dumps(
        {
            "choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3},
        },
        ensure_ascii=False,
    )
    return httpx.Response(200, text=raw, headers={"content-type": "application/json"})


class ScriptedTransport(httpx.AsyncBaseTransport):
    """测试替身：可注入延迟与失败脚本，记录最大在途请求数。"""

    def __init__(self, responder, delay: float = 0.01):
        self.responder = responder
        self.delay = delay
        self.inflight = 0
        self.max_inflight = 0
        self.calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        self.inflight += 1
        self.max_inflight = max(self.max_inflight, self.inflight)
        try:
            await asyncio.sleep(self.delay)
            return self.responder(request, self.calls)
        finally:
            self.inflight -= 1


@pytest.fixture
def make_pipeline():
    created = []

    def make(responder, *, delay=0.01, max_concurrency=4, audit_path=None, **kw):
        transport = ScriptedTransport(responder, delay=delay)
        client = httpx.AsyncClient(transport=transport)
        created.append(client)
        env = dict(ENV)
        env["MODEL_MAX_CONCURRENCY"] = str(max_concurrency)
        gw = ModelGateway(
            environ=env, client=client, retry_base_delay=0.001,
            audit_sink=AuditStore(audit_path) if audit_path else None,
        )
        pipeline = ExtractPipeline(gw, reference_time=REF, **kw)
        return pipeline, transport

    yield make
    for client in created:
        asyncio.run(client.aclose())


def _segments(n: int) -> list[TextSegment]:
    return [TextSegment(text=f"第{i}段：3月5日下午外出", segment_id=f"s{i}") for i in range(n)]


def test_01_default_max_concurrency_is_four():
    gw = ModelGateway(environ=ENV, client=httpx.AsyncClient())
    assert gw.max_concurrency == 4


def test_02_semaphore_limits_inflight(make_pipeline):
    pipeline, transport = make_pipeline(lambda req, n: _legal_response(PAYLOAD), delay=0.02, max_concurrency=2)
    started = time.perf_counter()
    result = asyncio.run(pipeline.extract_batch(_segments(12)))
    elapsed = time.perf_counter() - started
    assert transport.max_inflight <= 2 and transport.max_inflight >= 2
    assert transport.calls == 12 and len(result.candidates) == 12
    assert result.status == EXTRACT_OK
    assert elapsed > 0  # 墙钟耗时可测（替身延迟 20ms × 6 轮 ≈ 0.12s）


def test_03_timeout_is_retried(make_pipeline):
    def responder(req, n):
        if n <= 2:
            raise httpx.TimeoutException("slow", request=req)
        return _legal_response(PAYLOAD)

    pipeline, transport = make_pipeline(responder, max_concurrency=1)
    result = asyncio.run(pipeline.extract_batch([TextSegment("3月5日下午外出")]))
    assert transport.calls == 3 and len(result.candidates) == 1
    assert [e["error_code"] for e in result.audit_entries] == ["MODEL_TIMEOUT", "MODEL_TIMEOUT", None]


def test_04_validation_failure_is_not_retried(make_pipeline):
    bad = dict(PAYLOAD)
    del bad["evidence_span"]

    pipeline, transport = make_pipeline(lambda req, n: _legal_response(bad), max_concurrency=1)
    result = asyncio.run(pipeline.extract_batch([TextSegment("3月5日下午外出")]))
    assert transport.calls == 1
    assert result.status == PARTIAL_EXTRACT
    assert result.unparsed[0].reason == "MODEL_SCHEMA_INVALID"


def test_05_partial_success_keeps_good_segments(make_pipeline):
    def responder(req, n):
        body = json.loads(req.content)
        if "失败段" in body["messages"][-1]["content"]:
            return httpx.Response(503, text='{"error":"busy"}')
        return _legal_response(PAYLOAD)

    segments = [TextSegment(f"第{i}段：3月5日下午外出", segment_id=f"ok{i}") for i in range(4)]
    segments.append(TextSegment("失败段：3月5日下午外出", segment_id="bad"))
    pipeline, transport = make_pipeline(responder, max_concurrency=4)
    result = asyncio.run(pipeline.extract_batch(segments))
    assert result.status == PARTIAL_EXTRACT
    assert len(result.candidates) == 4
    assert len(result.unparsed) == 1 and result.unparsed[0].reason == "MODEL_HTTP_5XX"
    assert transport.calls >= 5


def test_06_audit_entries_have_four_elements(tmp_path, make_pipeline):
    path = tmp_path / "extract-audit.jsonl"
    pipeline, _transport = make_pipeline(lambda req, n: _legal_response(PAYLOAD), audit_path=str(path))
    asyncio.run(pipeline.extract_batch(_segments(3)))
    rows = AuditStore(path).entries()
    assert len(rows) == 3
    for row in rows:
        assert row["model"] == "bedday-extract"
        assert row["elapsed_ms"] > 0
        assert row["prompt_tokens"] == 5 and row["completion_tokens"] == 3
        assert row["request_digest"] and row["validation_result"] == "pass"


def test_07_concurrent_and_serial_results_match(make_pipeline):
    def responder(req, n):
        return _legal_response(PAYLOAD)

    concurrent, _ = make_pipeline(responder, delay=0.005, max_concurrency=4)
    serial, _ = make_pipeline(responder, delay=0.0, max_concurrency=1)
    texts = _segments(6)
    a = asyncio.run(concurrent.extract_batch(texts))
    b = asyncio.run(serial.extract_batch(texts))
    key = lambda r: sorted(
        (c.segment_id, c.draft.event_type.value, c.evidence_span, c.char_start) for c in r.candidates
    )
    assert key(a) == key(b)


def test_08_connection_failure_not_retried(make_pipeline):
    def responder(req, n):
        raise httpx.ConnectError("refused", request=req)

    pipeline, transport = make_pipeline(responder, max_concurrency=1)
    result = asyncio.run(pipeline.extract_batch([TextSegment("3月5日下午外出")]))
    assert transport.calls == 1
    assert result.status == MODEL_DEGRADED
    assert len(result.unparsed) == 1 and result.unparsed[0].reason == "MODEL_CONNECTION"


def test_09_audit_summary_counts_calls_and_failures(make_pipeline):
    def responder(req, n):
        if "失败" in json.loads(req.content)["messages"][-1]["content"]:
            return httpx.Response(503, text='{"error":"busy"}')
        return _legal_response(PAYLOAD)

    pipeline, _transport = make_pipeline(responder, max_concurrency=2)
    segments = [TextSegment("3月5日下午外出", segment_id="ok"), TextSegment("失败：3月5日下午外出", segment_id="bad")]
    result = asyncio.run(pipeline.extract_batch(segments))
    assert result.audit_summary["calls"] == 4  # 一段成功 1 次 + 一段 5xx 重试 3 次
    assert result.audit_summary["failed"] == 3
