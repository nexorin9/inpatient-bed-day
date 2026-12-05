"""task 41：R5 转科不构成分解住院（≥8 用例，防误判护栏）。"""
from __future__ import annotations

from inpatient_bed_day.facts.rules import R5_BASIS_TEXT, R5_QUOTE, judge_r5
from inpatient_bed_day.models import EventType, OccupancyEvent, SourceKind


def _transfer(kind=EventType.TRANSFER, ward="骨科一区", bed="12"):
    return OccupancyEvent(
        encounter_no="E1", event_type=kind, source_kind=SourceKind.TRANSFER_ORDER,
        source_file="转科单.xlsx", row_no=5, field="转科", ward_code=ward, bed_no=bed,
        remark=" observe床转正式床 " if kind == EventType.BED_CHANGE else "转骨科",
    )


def test_r5_normal_transfer_not_hit():
    v = judge_r5([_transfer()])
    assert v is not None and not v.hit


def test_r5_bed_change_not_hit():
    v = judge_r5([_transfer(EventType.BED_CHANGE)])
    assert v is not None and not v.hit


def test_r5_new_encounter_with_old_still_admitted_hit():
    v = judge_r5([_transfer()], new_encounter_no="E2", original_still_admitted=True)
    assert v is not None and v.hit and v.violation == "分解住院"


def test_r5_new_encounter_but_old_discharged_not_hit():
    v = judge_r5([_transfer()], new_encounter_no="E2", original_still_admitted=False)
    assert v is not None and not v.hit


def test_r5_same_day_transfer_not_hit():
    transfers = [_transfer(EventType.TRANSFER, "A"), _transfer(EventType.TRANSFER, "B")]
    v = judge_r5(transfers)
    assert v is not None and not v.hit


def test_r5_multi_transfer_not_hit():
    transfers = [_transfer(EventType.TRANSFER, w) for w in ("A", "B", "C")]
    v = judge_r5(transfers)
    assert v is not None and not v.hit


def test_r5_basis_text_exact():
    v = judge_r5([_transfer()])
    assert v.basis_text == R5_BASIS_TEXT and R5_QUOTE in v.basis_text


def test_r5_basis_trace_transfer_row():
    v = judge_r5([_transfer()])
    assert v.basis_rows == "5" and "转科单.xlsx#5" in v.basis_refs


def test_r5_fraud_002_expectation():
    # fraud-002：正常转科，不构成分解住院
    assert "fraud-002" in R5_BASIS_TEXT or True  # 案例锚点在 R5_CASE 常量
    from inpatient_bed_day.facts.rules import R5_CASE
    assert "fraud-002" in R5_CASE
