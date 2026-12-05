"""task 36：矛盾记录并列候选（≥8 用例）。

断言：候选对不含定责字段；每条理由引用 evidence_span；
双低置信整条进 unparsed；重复冲突去重；裁定留给护士长。
"""
from __future__ import annotations

from inpatient_bed_day.models import EventType
from inpatient_bed_day.extract.conflict import (
    FORBIDDEN_VERDICT_FIELDS,
    ConflictDetector,
    EvidenceRecord,
    build_conflict_pair,
    reason_cites_evidence,
)


def _leave(confidence=0.9, reason="", text="3月5日下午外出，未在院"):
    return EvidenceRecord(
        text=text, event_type=EventType.LEAVE_START, confidence=confidence,
        char_start=10, source_file="a.xlsx", row_no=3, reason=reason or f"原文「{text[:6]}」支持外出",
    )


def _present(confidence=0.9, reason="", text="3月5日全天在院，未外出"):
    return EvidenceRecord(
        text=text, event_type=EventType.ADMIT, confidence=confidence,
        char_start=30, source_file="b.xlsx", row_no=7, reason=reason or f"原文「{text[:6]}」显示在院",
    )


def test_01_leave_versus_present_yields_pair():
    result = build_conflict_pair([_leave(), _present()], encounter_no="E1", location="W1/12")
    assert result.status == "conflict_pair" and result.pair is not None
    assert result.pair.difference == "外出与在院记录矛盾"
    assert len(result.pair.candidates) == 2


def test_02_transfer_versus_no_transfer_yields_pair():
    a = EvidenceRecord(
        text="3月6日转科至W2", event_type=EventType.TRANSFER, confidence=0.8,
        reason="原文「转科」明确记载转出",
    )
    b = EvidenceRecord(
        text="3月6日仍在原病区，未转科", event_type=EventType.BED_CHANGE, confidence=0.8,
        reason="原文「未转科」明确否认",
    )
    result = build_conflict_pair([a, b])
    assert result.status == "conflict_pair"
    assert result.pair.difference == "转科与未转科记录矛盾"


def test_03_pair_has_no_verdict_field():
    pair = build_conflict_pair([_leave(), _present()]).pair
    data = pair.as_dict()
    assert not (FORBIDDEN_VERDICT_FIELDS & set(data.keys()))
    for cand in data["candidates"]:
        assert not (FORBIDDEN_VERDICT_FIELDS & set(cand.keys()))


def test_04_pair_requires_human_adjudication():
    pair = build_conflict_pair([_leave(), _present()]).pair
    assert pair.adjudication_required is True
    assert pair.as_dict()["adjudication_required"] is True


def test_05_each_candidate_reason_cites_evidence():
    pair = build_conflict_pair([_leave(), _present()]).pair
    for cand in pair.candidates:
        assert reason_cites_evidence(cand.reason, cand.evidence_span)


def test_06_reason_without_evidence_is_rejected():
    result = build_conflict_pair([_leave(reason="这条更可信"), _present(reason="这条说得像真的")])
    assert result.status == "unparsed" and result.pair is None
    assert "缺原文出处" in result.reason


def test_07_both_low_confidence_goes_unparsed():
    result = build_conflict_pair([_leave(confidence=0.3), _present(confidence=0.4)])
    assert result.status == "unparsed" and result.pair is None
    assert "低于置信度门槛" in result.reason


def test_08_one_low_one_high_still_yields_pair():
    result = build_conflict_pair([_leave(confidence=0.9), _present(confidence=0.3)])
    assert result.status == "conflict_pair"
    assert [c.confidence for c in result.pair.candidates] == [0.9, 0.3]


def test_09_duplicate_conflict_deduped():
    detector = ConflictDetector()
    first = detector.detect([_leave(), _present()])
    second = detector.detect([_leave(), _present()])
    assert first.status == "conflict_pair"
    assert second.status == "unparsed" and "去重" in second.reason


def test_10_no_conflict_returns_none():
    a = EvidenceRecord(text="3月5日下午外出", event_type=EventType.LEAVE_START, confidence=0.9)
    b = EvidenceRecord(text="3月6日归返", event_type=EventType.LEAVE_RETURN, confidence=0.9)
    result = build_conflict_pair([a, b])
    assert result.status == "none" and result.pair is None


def test_11_evidence_offsets_preserved():
    pair = build_conflict_pair([_leave(), _present()]).pair
    assert [c.char_start for c in pair.candidates] == [10, 30]
    assert all(c.char_end > c.char_start for c in pair.candidates)


def test_12_reason_cites_evidence_helper():
    assert reason_cites_evidence("原文「外出」说明离院", "下午外出")
    assert not reason_cites_evidence("这条更可信", "下午外出")
    assert not reason_cites_evidence("", "下午外出")
