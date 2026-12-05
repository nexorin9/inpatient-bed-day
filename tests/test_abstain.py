"""task 42：四类拒判机制（≥10 用例，四类各≥2）。"""
from __future__ import annotations

from inpatient_bed_day.facts.rules import ABSTAIN_CODES, classify_abstain
from inpatient_bed_day.facts.store import FactStore
from inpatient_bed_day.models import EventType, Fact, SourceKind
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))


def test_abstain_convention_1():
    v = classify_abstain(convention_pending=True, reason="T-2 未确认")
    assert v is not None and v.abstain_code == ABSTAIN_CODES["口径待定"]


def test_abstain_convention_2():
    v = classify_abstain(convention_pending=True, reason="T-3 未确认")
    assert v is not None and v.abstain_code == "ABSTAIN_CONVENTION_PENDING"


def test_abstain_evidence_1():
    v = classify_abstain(evidence_insufficient=True, reason="缺入科记录")
    assert v is not None and v.abstain_code == ABSTAIN_CODES["证据不足"]


def test_abstain_evidence_2():
    v = classify_abstain(evidence_insufficient=True, reason="无依据原文")
    assert v is not None and v.abstain_code == "ABSTAIN_EVIDENCE_INSUFFICIENT"


def test_abstain_field_1():
    v = classify_abstain(field_missing=True, reason="缺计费天数")
    assert v is not None and v.abstain_code == ABSTAIN_CODES["字段缺失"]


def test_abstain_field_2():
    v = classify_abstain(field_missing=True, reason="缺费用项目编码")
    assert v is not None and v.abstain_code == "ABSTAIN_FIELD_MISSING"


def test_abstain_entity_1():
    v = classify_abstain(entity_anomaly=True, reason="住院号缺失")
    assert v is not None and v.abstain_code == ABSTAIN_CODES["实体异常"]


def test_abstain_entity_2():
    v = classify_abstain(entity_anomaly=True, reason="住院号重复")
    assert v is not None and v.abstain_code == "ABSTAIN_ENTITY_ANOMALY"


def test_no_abstain_when_all_clear():
    assert classify_abstain() is None


def test_abstain_priority_entity_first():
    v = classify_abstain(entity_anomaly=True, field_missing=True, convention_pending=True)
    assert v.abstain_code == ABSTAIN_CODES["实体异常"]


def test_abstain_never_downgraded_to_no_problem():
    v = classify_abstain(convention_pending=True)
    assert v is not None and v.abstain and not v.hit and v.violation is None


def test_duplicate_encounter_not_merged_in_store():
    """同住院号两组事件并存，不合并为一人（各自待确认）。"""
    store = FactStore()
    f1 = Fact(fact_id="a", encounter_no="DUP", event_type=EventType.ADMIT,
              valid_at=datetime(2026, 3, 1, 10, tzinfo=TZ), source_kind=SourceKind.HIS_EVENT,
              source_file="a.xlsx", row_no=2, field="入科")
    f2 = Fact(fact_id="b", encounter_no="DUP", event_type=EventType.ADMIT,
              valid_at=datetime(2026, 3, 1, 11, tzinfo=TZ), source_kind=SourceKind.LEAVE_REGISTRY,
              source_file="b.xlsx", row_no=3, field="入科")
    store.upsert_facts([f1, f2])
    facts = store.query_facts("DUP", datetime(2026, 3, 1, 12, tzinfo=TZ))
    assert len(facts) == 2 and {f.fact_id for f in facts} == {"a", "b"}
    store.close()
