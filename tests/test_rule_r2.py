"""task 40：R2 费用发生日期不在住院期间（≥10 用例）。"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from inpatient_bed_day.facts.rules import R2_BASIS_TEXT, R2_QUOTE, judge_r2
from inpatient_bed_day.facts.timeline import STATUS_OK, RestoredDays
from inpatient_bed_day.models import FeeLine

TZ = timezone(timedelta(hours=8))


def _fee(fee_date=date(2026, 3, 3)):
    return FeeLine(
        encounter_no="E1", fee_item_code="F1", fee_item_name="床位费",
        period_start=date(2026, 3, 1), period_end=date(2026, 3, 5),
        billed_days=5, fee_date=fee_date, source_file="费用明细.csv", row_no=7,
    )


def _restored(unclosed=False):
    return RestoredDays(
        encounter_no="E1", days=5, status=STATUS_OK, unclosed=unclosed,
        admit_at=datetime(2026, 3, 1, 10, tzinfo=TZ),
        discharge_at=datetime(2026, 3, 5, 10, tzinfo=TZ) if not unclosed else None,
    )


def test_r2_in_range():
    v = judge_r2(_fee(date(2026, 3, 3)), _restored())
    assert v is not None and not v.hit


def test_r2_before_admit():
    v = judge_r2(_fee(date(2026, 2, 28)), _restored())
    assert v is not None and v.hit


def test_r2_after_discharge():
    v = judge_r2(_fee(date(2026, 3, 6)), _restored())
    assert v is not None and v.hit


def test_r2_boundary_admit_not_hit():
    v = judge_r2(_fee(date(2026, 3, 1)), _restored())
    assert v is not None and not v.hit


def test_r2_boundary_discharge_not_hit():
    v = judge_r2(_fee(date(2026, 3, 5)), _restored())
    assert v is not None and not v.hit


def test_r2_bulk_reupload():
    v = judge_r2(_fee(date(2026, 3, 3)), _restored(), bulk_reupload=True)
    assert v is not None and v.hit


def test_r2_open_interval_no_verdict():
    assert judge_r2(_fee(), _restored(unclosed=True)) is None


def test_r2_no_fee_date_no_verdict():
    assert judge_r2(_fee(None), _restored()) is None


def test_r2_basis_text_exact():
    v = judge_r2(_fee(date(2026, 2, 28)), _restored())
    assert v.basis_text == R2_BASIS_TEXT and R2_QUOTE in v.basis_text


def test_r2_basis_trace_fee_row():
    v = judge_r2(_fee(date(2026, 2, 28)), _restored())
    assert v.basis_rows == "7" and "费用明细.csv#7" in v.basis_refs


def test_r2_explicit_range():
    v = judge_r2(_fee(date(2026, 3, 10)), _restored(),
                 admission_date=date(2026, 3, 1), discharge_date=date(2026, 3, 5))
    assert v is not None and v.hit


def test_r2_violation_label():
    v = judge_r2(_fee(date(2026, 2, 28)), _restored())
    assert v.violation == "费用发生日期不在住院期间"
