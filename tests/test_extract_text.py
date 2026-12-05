"""task 34：自由文本 → 带出处候选事件（≥10 用例）。

替身说明：``httpx.MockTransport`` 只提供结构化响应数据，产品侧
``ExtractPipeline`` / ``ModelGateway`` 仍是真实协议实现。
断言覆盖：evidence_span 偏移、无关文本空候选、批内去重、长文本截断、
字段无出处置空、校验失败进 unparsed。
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest

from inpatient_bed_day.extract import (
    ExtractPipeline,
    ModelGateway,
    TextSegment,
    is_non_event_text,
    text_fingerprint,
)

ENV = {
    "MODEL_BASE_URL": "https://model.example.local/v1",
    "MODEL_API_KEY": "test-key",
    "MODEL_NAME": "bedday-extract",
}
TZ = timezone(timedelta(hours=8))
REF = datetime(2026, 3, 6, 9, 0, tzinfo=TZ)


def _payload(span: str = "3月5日下午外出", **overrides) -> dict:
    data = {
        "source_kind": "leave_registry",
        "event_type": "leave_start",
        "occurred_at_start": None,
        "occurred_at_end": None,
        "relative_time_expr": "3月5日下午",
        "ward_code": "W1",
        "bed_no": "12",
        "confidence": 0.9,
        "evidence_span": span,
    }
    data.update(overrides)
    return data


@pytest.fixture
def make_pipeline():
    created = []

    def make(payload: dict, *, calls: list | None = None, **pipeline_kw):
        def handler(request: httpx.Request) -> httpx.Response:
            if calls is not None:
                calls.append(json.loads(request.content))
            raw = json.dumps(
                {
                    "choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2},
                },
                ensure_ascii=False,
            )
            return httpx.Response(200, text=raw, headers={"content-type": "application/json"})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        created.append(client)
        gw = ModelGateway(environ=ENV, client=client, retry_base_delay=0.001)
        options = {"reference_time": REF}
        options.update(pipeline_kw)
        return ExtractPipeline(gw, **options)

    yield make
    for client in created:
        asyncio.run(client.aclose())


def test_01_basic_extraction(make_pipeline):
    pipeline = make_pipeline(_payload())
    result = asyncio.run(pipeline.extract_text("W1床12：3月5日下午外出"))
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert cand.draft.event_type.value == "leave_start"
    assert cand.draft.ward_code == "W1" and cand.draft.bed_no == "12"


def test_02_evidence_span_offset_exact(make_pipeline):
    text = "登记：W1床12，3月5日下午外出，事由复查"
    pipeline = make_pipeline(_payload())
    result = asyncio.run(pipeline.extract_text(text))
    cand = result.candidates[0]
    assert cand.evidence_span == "3月5日下午外出"
    assert cand.char_start == text.find(cand.evidence_span)
    assert cand.char_end == cand.char_start + len(cand.evidence_span)
    assert text[cand.char_start : cand.char_end] == cand.evidence_span


def test_03_all_fields_groundable_in_evidence_or_text(make_pipeline):
    text = "W1床12：3月5日下午外出"
    pipeline = make_pipeline(_payload())
    cand = asyncio.run(pipeline.extract_text(text)).candidates[0]
    for field in (cand.draft.ward_code, cand.draft.bed_no, cand.draft.relative_time_expr):
        assert field in text


def test_04_visiting_text_returns_no_candidate(make_pipeline):
    calls = []
    pipeline = make_pipeline(_payload(), calls=calls)
    result = asyncio.run(pipeline.extract_text("探视时间 14:00-16:00，家属两人"))
    assert result.candidates == [] and result.unparsed == []
    assert calls == []  # 无关文本不调用模型


def test_05_item_registry_returns_no_candidate(make_pipeline):
    calls = []
    pipeline = make_pipeline(_payload(), calls=calls)
    result = asyncio.run(pipeline.extract_text("物品登记：枕头2个、热水瓶1个"))
    assert result.candidates == [] and calls == []


def test_06_is_non_event_text_helper():
    assert is_non_event_text("探视登记：王五 15:00")
    assert is_non_event_text("物品登记：被子一床")
    assert not is_non_event_text("3月5日下午外出")
    assert not is_non_event_text("探视登记：外出请假，家属同来")  # 含事件线索不误判为无关


def test_07_same_text_dedup_keeps_first(make_pipeline):
    calls = []
    pipeline = make_pipeline(_payload(), calls=calls)
    text = "W1床12：3月5日下午外出"
    first = asyncio.run(pipeline.extract_text(text))
    second = asyncio.run(pipeline.extract_text(text))
    assert len(first.candidates) == 1 and second.candidates == []
    assert len(calls) == 1  # 第二次直接跳过，不调用模型


def test_08_dedup_ignores_whitespace_difference(make_pipeline):
    pipeline = make_pipeline(_payload())
    first = asyncio.run(pipeline.extract_text("W1床12：3月5日下午外出"))
    second = asyncio.run(pipeline.extract_text("W1床12： 3月5日 下午外出"))
    assert len(first.candidates) == 1 and second.candidates == []
    assert text_fingerprint("3月5日下午外出") == text_fingerprint("3月5日 下午外出")


def test_09_ungrounded_fields_cleared(make_pipeline):
    # 模型编造了原文没有的病区/床号，必须置空并标缺失
    pipeline = make_pipeline(_payload(ward_code="W9", bed_no="99"))
    cand = asyncio.run(pipeline.extract_text("3月5日下午外出")).candidates[0]
    assert cand.draft.ward_code is None and cand.draft.bed_no is None
    assert "无原文出处" in cand.parse_note


def test_10_evidence_span_not_in_text_is_unparsed(make_pipeline):
    pipeline = make_pipeline(_payload(evidence_span="3月6日全天在院"))
    result = asyncio.run(pipeline.extract_text("3月5日下午外出"))
    assert result.candidates == []
    assert result.unparsed[0].reason == "证据片段不在原文"


def test_11_long_text_truncated_with_valid_offset(make_pipeline):
    text = "3月5日下午外出 " + "A" * 200
    pipeline = make_pipeline(_payload(), max_text_chars=20)
    result = asyncio.run(pipeline.extract_text(text))
    assert result.truncated
    cand = result.candidates[0]
    assert cand.truncated and cand.char_start == 0
    assert cand.evidence_span in text[:20]


def test_12_no_anchor_time_is_unparsed(make_pipeline):
    pipeline = make_pipeline(_payload(), reference_time=None, registry_header_date=None)
    cand = asyncio.run(pipeline.extract_text("3月5日下午外出")).candidates[0]
    assert cand.parse_status == "unparsed"
    assert cand.draft.occurred_at_start is None
    assert "无锚点" in cand.parse_note
    assert not cand.fact_ready


def test_13_with_anchor_time_is_parsed(make_pipeline):
    pipeline = make_pipeline(_payload())
    cand = asyncio.run(pipeline.extract_text("3月5日下午外出")).candidates[0]
    assert cand.parse_status == "parsed"
    assert cand.draft.occurred_at_start is not None
    assert cand.draft.occurred_at_start.date() == date(2026, 3, 5)


def test_14_validation_failure_goes_unparsed(make_pipeline):
    bad = _payload()
    del bad["evidence_span"]
    pipeline = make_pipeline(bad)
    result = asyncio.run(pipeline.extract_text("3月5日下午外出"))
    assert result.candidates == []
    assert result.unparsed[0].reason == "MODEL_SCHEMA_INVALID"


def test_15_low_confidence_needs_human_review(make_pipeline):
    pipeline = make_pipeline(_payload(confidence=0.4))
    cand = asyncio.run(pipeline.extract_text("3月5日下午外出")).candidates[0]
    assert cand.needs_review and not cand.fact_ready
    assert cand.as_dict()["state"] == "needs_human_review"


def test_16_header_date_anchor_used(make_pipeline):
    pipeline = make_pipeline(_payload(relative_time_expr="次日", evidence_span="次日下午外出"), reference_time=None, registry_header_date=date(2026, 3, 1))
    cand = asyncio.run(pipeline.extract_text("次日下午外出")).candidates[0]
    assert cand.parse_status == "parsed"
    assert cand.draft.occurred_at_start.date() == date(2026, 3, 2)
