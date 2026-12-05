"""task 39：R1 按日计费天数大于还原占床天数（≥10 用例）。"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from inpatient_bed_day.facts.rules import (
    R1_BASIS_TEXT, R1_CASE, R1_CLAUSE, R1_QUOTE, judge_r1,
)
from inpatient_bed_day.facts.timeline import (
    STATUS_OK, STATUS_PENDING_CONVENTION, STATUS_PENDING_EVIDENCE, RestoredDays,
)
from inpatient_bed_day.models import FeeLine

TZ = timezone(timedelta(hours=8))


def _fee(days=13, code="F1"):
    return FeeLine(
        encounter_no="E1", fee_item_code=code, fee_item_name="床位费",
        period_start=date(2026, 3, 1), period_end=date(2026, 3, 13),
        billed_days=days, fee_date=date(2026, 3, 13), source_file="费用明细.csv", row_no=2,
    )


def _restored(days=10, status=STATUS_OK):
    return RestoredDays(
        encounter_no="E1", days=days, status=status,
        admit_row=3, discharge_row=4, admit_source_file="登记.xlsx", discharge_source_file="登记.xlsx",
        admit_at=datetime(2026, 3, 1, 10, tzinfo=TZ), discharge_at=datetime(2026, 3, 10, 10, tzinfo=TZ),
    )


def test_r1_hit():
    v = judge_r1(_fee(13), _restored(10))
    assert v is not None and v.hit and v.diff_days == 3 and v.violation == "超标准收费"


def test_r1_no_hit():
    v = judge_r1(_fee(10), _restored(10))
    assert v is not None and not v.hit and v.diff_days == 0


def test_r1_under_billed():
    v = judge_r1(_fee(8), _restored(10))
    assert v is not None and not v.hit and v.diff_days == -2


def test_r1_half_day_diff():
    v = judge_r1(_fee(10.5), _restored(10))
    assert v is not None and v.hit and v.diff_days == 0.5


def test_r1_pending_convention_no_verdict():
    assert judge_r1(_fee(13), _restored(None, STATUS_PENDING_CONVENTION)) is None


def test_r1_pending_evidence_no_verdict():
    assert judge_r1(_fee(13), _restored(None, STATUS_PENDING_EVIDENCE)) is None


def test_r1_basis_text_exact():
    v = judge_r1(_fee(13), _restored(10))
    assert v.basis_text == R1_BASIS_TEXT
    assert "国务院令第735号" in v.basis_text and "第38条第3项" in v.basis_text
    assert R1_QUOTE in v.basis_text


def test_r1_clause_exact():
    v = judge_r1(_fee(), _restored())
    assert v.basis_clause == R1_CLAUSE


def test_r1_basis_rows_trace():
    v = judge_r1(_fee(), _restored())
    assert v.basis_rows == "3 | 4 | 2"
    assert "登记.xlsx#3" in v.basis_refs and "费用明细.csv#2" in v.basis_refs


def test_r1_multi_items_independent():
    r = _restored(10)
    assert judge_r1(_fee(13, "F1"), r).hit
    assert not judge_r1(_fee(9, "F2"), r).hit
    assert judge_r1(_fee(12, "F3"), r).hit


def test_r1_case_anchor():
    assert "fraud-004" in R1_CASE


def test_r1_policy_version_carried():
    v = judge_r1(_fee(), _restored())
    assert v.policy_version == "policy-2026.11-r1"
