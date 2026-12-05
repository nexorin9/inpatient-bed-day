"""task 10：ModelGateway + 抽取归并集大成集成测试。

端到端覆盖：OpenAI-compatible 协议 → 固定 schema → 锚点解析 → 带出处候选 →
冲突并列 candidate → 调用审计 → 降级与 submit 拒绝。替身仅作响应数据层。
"""
from __future__ import annotations

import asyncio
import json
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from inpatient_bed_day.extract import (
    EXTRACT_OK,
    MODEL_DEGRADED,
    PARTIAL_EXTRACT,
    SUBMIT_REJECTED_EXIT_CODE,
    AuditStore,
    EvidenceRecord,
    ExtractPipeline,
    ExtractTask,
    ModelGateway,
    TextSegment,
    assert_submittable,
    is_model_degraded,
)
from inpatient_bed_day.models import EventType

ENV = {
    "MODEL_BASE_URL": "https://model.example.local/v1",
    "MODEL_API_KEY": "test-key",
    "MODEL_NAME": "bedday-extract",
}
TZ = timezone(timedelta(hours=8))
REF = datetime(2026, 3, 6, 9, 0, tzinfo=TZ)


def _draft(span="3月5日下午外出", event="leave_start", expr="3月5日下午", **over):
    data = {
        "source_kind": "leave_registry",
        "event_type": event,
        "occurred_at_start": None,
        "occurred_at_end": None,
        "relative_time_expr": expr,
        "ward_code": "W1" if "W1" in span else None,
        "bed_no": None,
        "confidence": 0.9,
        "evidence_span": span,
    }
    data.update(over)
    return data


def _resp(payload) -> httpx.Response:
    raw = json.dumps(
        {
            "choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 6},
        },
        ensure_ascii=False,
    )
    return httpx.Response(200, text=raw, headers={"content-type": "application/json"})


class ResponderTransport(httpx.AsyncBaseTransport):
    def __init__(self, responder):
        self.responder = responder
        self.calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        return self.responder(request, self.calls)


@pytest.fixture
def make_pipeline():
    created = []

    def make(responder, **kw):
        transport = ResponderTransport(responder)
        client = httpx.AsyncClient(transport=transport)
        created.append(client)
        gw = ModelGateway(environ=ENV, client=client, retry_base_delay=0.001)
        options = {"reference_time": REF}
        options.update(kw)
        return ExtractPipeline(gw, **options), transport

    yield make
    for client in created:
        asyncio.run(client.aclose())


def _by_text(request, call_no=None):
    text = json.loads(request.content)["messages"][-1]["content"]
    if "借用床" in text:
        return _resp(_draft("3月6日借用床", event="borrow_bed", expr="3月6日"))
    return _resp(_draft())


def test_01_end_to_end_two_tasks(tmp_path, make_pipeline):
    path = tmp_path / "audit.jsonl"
    pipeline, transport = make_pipeline(_by_text, audit_path=str(path))
    segments = [
        TextSegment("W1：3月5日下午外出", segment_id="out", task=ExtractTask.OUTGOING_REGISTRY),
        TextSegment("3月6日借用床", segment_id="borrow", task=ExtractTask.BORROW_BED),
    ]
    result = asyncio.run(pipeline.extract_batch(segments))
    assert result.status == EXTRACT_OK
    assert sorted(c.draft.event_type.value for c in result.candidates) == ["borrow_bed", "leave_start"]
    assert all(c.char_start >= 0 and c.evidence_span for c in result.candidates)
    assert transport.calls == 2
    rows = AuditStore(path).entries()
    assert len(rows) == 2
    assert all(r["schema_version"] == "extract-draft-v1" for r in rows)


def test_02_relative_time_anchor_integrated(make_pipeline):
    pipeline, _transport = make_pipeline(lambda req, n: _resp(_draft("次日下午外出", expr="次日")))
    seg = TextSegment("次日下午外出", segment_id="next", registry_header_date=date(2026, 3, 1))
    cand = asyncio.run(pipeline.extract_batch([seg])).candidates[0]
    assert cand.parse_status == "parsed"
    assert cand.draft.occurred_at_start.date() == date(2026, 3, 2)


def test_03_no_anchor_never_invents_date(make_pipeline):
    pipeline, _transport = make_pipeline(lambda req, n: _resp(_draft()), reference_time=None)
    cand = asyncio.run(pipeline.extract_batch([TextSegment("3月5日下午外出")])).candidates[0]
    assert cand.parse_status == "unparsed"
    assert cand.draft.occurred_at_start is None
    assert "无锚点" in cand.parse_note


def test_04_conflict_candidate_has_no_verdict_field(make_pipeline):
    pipeline, _transport = make_pipeline(_by_text)
    result = asyncio.run(pipeline.extract_batch([TextSegment("3月5日下午外出")]))
    records = [
        EvidenceRecord("3月5日下午外出，未在院", EventType.LEAVE_START, 0.9, reason="原文「外出」支持离院"),
        EvidenceRecord("3月5日全天在院，未外出", EventType.ADMIT, 0.9, reason="原文「在院」支持留院"),
    ]
    result = pipeline.detect_conflicts_on(result, records, encounter_no="E1", location="W1/12")
    assert len(result.conflict_pairs) == 1
    data = result.conflict_pairs[0].as_dict()
    assert not {"preferred", "authoritative", "winner", "verdict"} & set(data.keys())
    assert all("原文" in c["reason"] for c in data["candidates"])


def test_05_batch_dedup_keeps_first(make_pipeline):
    pipeline, transport = make_pipeline(_by_text)
    text = "W1：3月5日下午外出"
    result = asyncio.run(pipeline.extract_batch([TextSegment(text, segment_id="a"), TextSegment(text, segment_id="b")]))
    assert len(result.candidates) == 1 and transport.calls == 1


def test_06_partial_extract_does_not_block_good_segment(make_pipeline):
    def responder(req, n):
        body = json.loads(req.content)
        if "失败" in body["messages"][-1]["content"]:
            return httpx.Response(503, text='{"error":"busy"}')
        return _by_text(req)

    pipeline, _transport = make_pipeline(responder)
    segments = [TextSegment("W1：3月5日下午外出", segment_id="good"), TextSegment("失败：3月5日下午外出", segment_id="bad")]
    result = asyncio.run(pipeline.extract_batch(segments))
    assert result.status == PARTIAL_EXTRACT
    assert len(result.candidates) == 1 and len(result.unparsed) == 1


def test_07_degraded_batch_blocks_submit(monkeypatch, make_pipeline):
    def responder(req, n):
        raise httpx.ConnectError("refused", request=req)

    pipeline, _transport = make_pipeline(responder)
    result = asyncio.run(pipeline.extract_batch(_segments := [TextSegment("3月5日下午外出")]))
    state = result.as_batch_state("B-nightly")
    assert state["status"] == MODEL_DEGRADED and state["diff_rows"] == []

    workflow = types.SimpleNamespace(submit=lambda batch: 0)
    calls = []

    def guarded_submit(batch):
        if is_model_degraded(batch):
            try:
                assert_submittable(batch)
            except Exception as exc:
                return getattr(exc, "exit_code", 1)
        calls.append(batch)
        return 0

    monkeypatch.setattr(workflow, "submit", guarded_submit)
    code = workflow.submit(state)
    assert code == SUBMIT_REJECTED_EXIT_CODE and calls == []


def test_08_audit_four_elements_in_result(make_pipeline):
    pipeline, _transport = make_pipeline(_by_text)
    result = asyncio.run(pipeline.extract_batch([TextSegment("W1：3月5日下午外出")]))
    assert result.audit_summary["calls"] == 1
    entry = result.audit_entries[0]
    for key in ("model", "elapsed_ms", "prompt_tokens", "completion_tokens", "request_digest", "validation_result"):
        assert key in entry
    assert entry["model"] == "bedday-extract" and entry["validation_result"] == "pass"


def test_09_business_layer_no_vendor_sdk():
    src = Path(__file__).resolve().parents[1] / "src" / "inpatient_bed_day" / "extract"
    forbidden = ("import openai", "from openai", "import anthropic", "from langchain")
    for path in src.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not any(token in text for token in forbidden), path.name
