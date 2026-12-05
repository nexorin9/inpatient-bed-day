"""task 35：相对时间锚点解析（≥10 用例）。

断言重点：无锚点一律置空并标 unparsed，绝不按批次日臆测；
跨年按最近锚点年；上午/下午折 0.5 天分位（divisor=2，与还原天数口径一致）。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from inpatient_bed_day.extract import (
    REASON_AMBIGUOUS,
    REASON_NO_ANCHOR,
    TimeAnchors,
    half_day_divisor,
    resolve_relative_time,
)

TZ = timezone(timedelta(hours=8))
REF = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)


def _anchors(*, ref=REF, header=None):
    return TimeAnchors(reference_time=ref, registry_header_date=header)


def test_01_month_day_afternoon_with_reference_anchor():
    r = resolve_relative_time("3月5日下午", _anchors())
    assert r.ok and r.start is not None
    assert r.start.date() == date(2026, 3, 5)
    assert r.start.hour == 12 and r.half_day and r.day_fraction == 0.5
    assert r.day_divisor == 2.0 and r.anchor_used == "批次日"


def test_02_month_day_morning_half_day():
    r = resolve_relative_time("3月5日上午", _anchors())
    assert r.ok and r.start is not None
    assert r.start.hour == 0 and r.half_day and r.day_fraction == 0.5


def test_03_next_day_uses_header_date_first():
    r = resolve_relative_time("次日", _anchors(header=date(2026, 3, 1)))
    assert r.ok and r.start is not None
    assert r.start.date() == date(2026, 3, 2) and r.anchor_used == "登记单抬头日期"


def test_04_every_other_day_uses_header_date():
    r = resolve_relative_time("隔日回院", _anchors(header=date(2026, 3, 1)))
    assert r.ok and r.start is not None
    assert r.start.date() == date(2026, 3, 3)


def test_05_postop_day_two_with_header_anchor():
    r = resolve_relative_time("术后第2天回", _anchors(header=date(2026, 3, 1)))
    assert r.ok and r.start is not None
    assert r.start.date() == date(2026, 3, 2) and r.anchor_used == "登记单抬头日期"


def test_06_postop_without_header_anchor_is_unparsed():
    # 有批次日也不臆测：术后天数只能以抬头日期为锚
    r = resolve_relative_time("术后第2天回", _anchors(ref=datetime(2026, 3, 5, tzinfo=TZ), header=None))
    assert not r.ok and r.start is None
    assert REASON_NO_ANCHOR in r.reason


def test_07_cross_year_december_resolves_to_previous_year():
    r = resolve_relative_time("12月28日", _anchors(ref=datetime(2026, 1, 5, tzinfo=TZ)))
    assert r.ok and r.start is not None
    assert r.start.date() == date(2025, 12, 28)


def test_08_cross_year_with_header_anchor():
    r = resolve_relative_time("12月28日下午", _anchors(header=date(2026, 1, 3)))
    assert r.ok and r.start is not None
    assert r.start.date() == date(2025, 12, 28) and r.half_day


def test_09_two_anchors_disagree_is_ambiguous():
    r = resolve_relative_time(
        "12月28日",
        _anchors(header=date(2026, 1, 5), ref=datetime(2026, 12, 20, tzinfo=TZ)),
    )
    assert not r.ok and r.start is None
    assert REASON_AMBIGUOUS in r.reason and r.ambiguous


def test_10_no_anchor_next_day_is_unparsed_exact_reason():
    r = resolve_relative_time("次日", TimeAnchors())
    assert r.status == "unparsed" and r.start is None
    assert r.reason == REASON_NO_ANCHOR


def test_11_no_anchor_month_day_is_unparsed():
    r = resolve_relative_time("3月5日下午", TimeAnchors())
    assert r.status == "unparsed" and r.start is None and r.reason == REASON_NO_ANCHOR


def test_12_absolute_datetime_needs_no_anchor():
    r = resolve_relative_time("2026-03-05 14:30", TimeAnchors())
    assert r.ok and r.start is not None
    assert r.start.date() == date(2026, 3, 5) and r.start.hour == 14


def test_13_vague_number_of_days_is_ambiguous():
    r = resolve_relative_time("数日后回", _anchors())
    assert not r.ok and r.start is None and REASON_AMBIGUOUS in r.reason


def test_14_invalid_date_is_unparsed():
    r = resolve_relative_time("2月30日", _anchors())
    assert not r.ok and r.start is None


def test_15_same_day_uses_primary_anchor():
    r = resolve_relative_time("当天上午", _anchors(header=date(2026, 3, 9)))
    assert r.ok and r.start is not None
    assert r.start.date() == date(2026, 3, 9) and r.half_day


def test_16_empty_expr_unparsed():
    r = resolve_relative_time("", _anchors())
    assert not r.ok and r.start is None and r.reason == "无时间表述"


def test_17_half_day_divisor_matches_restore_days_convention():
    assert half_day_divisor(True) == 2.0
    assert half_day_divisor(False) == 1.0
    r = resolve_relative_time("3月5日下午", _anchors())
    assert 1 / r.day_divisor == 0.5  # 半天记 0.5 天分位，不四舍五入
