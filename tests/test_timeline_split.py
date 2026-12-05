"""task 22：跨零点按日切分（日历日边界 / 跨月跨年 / 时区偏移不一致）。

全部用例直接断言 facts.timeline.split_by_day 的日段数、日段起止与
_hours/_days 属性；异常用例（零长度、负长度、空值）断言返回空列表而非抛错。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from inpatient_bed_day.facts.timeline import _normalize_tz, split_by_day
from inpatient_bed_day.ingest_xlsx import BATCH_TZ

UTC = timezone.utc
PLUS9 = timezone(timedelta(hours=9), name="+09:00")


def dt(y, m, d, h=0, mi=0, tz=BATCH_TZ) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=tz)


def test_single_day_segment_hours():
    """单日内区间只切出一段，起止与小时数逐项相等。"""
    segs = split_by_day(dt(2026, 3, 1, 9), dt(2026, 3, 1, 18))
    assert len(segs) == 1
    assert segs[0].day == date(2026, 3, 1)
    assert segs[0].start == dt(2026, 3, 1, 9)
    assert segs[0].end == dt(2026, 3, 1, 18)
    assert segs[0].hours == 9.0
    assert segs[0].days == pytest.approx(9 / 24)


def test_cross_midnight_two_segments():
    """跨零点：22:00→次日 06:00 切成 2 段，各段止于/始于日界。"""
    segs = split_by_day(dt(2026, 3, 1, 22), dt(2026, 3, 2, 6))
    assert len(segs) == 2
    assert (segs[0].day, segs[0].start.hour, segs[0].end.hour) == (date(2026, 3, 1), 22, 0)
    assert (segs[1].day, segs[1].start.hour, segs[1].end.hour) == (date(2026, 3, 2), 0, 6)
    assert segs[0].hours == 2.0
    assert segs[1].hours == 6.0


def test_cross_month_jan_to_feb():
    """跨月：1 月 31 日 23:00 → 2 月 1 日 01:00，月份正确进位。"""
    segs = split_by_day(dt(2026, 1, 31, 23), dt(2026, 2, 1, 1))
    assert [s.day for s in segs] == [date(2026, 1, 31), date(2026, 2, 1)]
    assert segs[0].end == dt(2026, 2, 1, 0)
    assert segs[1].start == dt(2026, 2, 1, 0)
    assert segs[0].hours == 1.0 and segs[1].hours == 1.0


def test_cross_year_dec_to_jan():
    """跨年：2025-12-31 → 2026-01-01，年份正确进位。"""
    segs = split_by_day(dt(2025, 12, 31, 20), dt(2026, 1, 1, 4))
    assert [s.day for s in segs] == [date(2025, 12, 31), date(2026, 1, 1)]
    assert segs[0].end == dt(2026, 1, 1, 0)
    assert segs[1].start == dt(2026, 1, 1, 0)


def test_leap_day_february_29():
    """闰年 2 月 29 日：2-28 23:00 → 3-1 01:00 切出 3 段且含 2-29。"""
    segs = split_by_day(dt(2024, 2, 28, 23), dt(2024, 3, 1, 1))
    assert [s.day for s in segs] == [date(2024, 2, 28), date(2024, 2, 29), date(2024, 3, 1)]
    assert len(segs) == 3
    assert segs[1].hours == 24.0


def test_non_leap_year_skips_february_29():
    """平年无 2-29：2025-02-28 23:00 → 03-01 01:00 只切 2 段。"""
    segs = split_by_day(dt(2025, 2, 28, 23), dt(2025, 3, 1, 1))
    assert [s.day for s in segs] == [date(2025, 2, 28), date(2025, 3, 1)]
    assert len(segs) == 2


def test_timezone_offset_normalized_to_batch_tz():
    """时区偏移不一致：UTC 时刻归一到批次 +08:00 后再切日界。"""
    start_utc = datetime(2026, 3, 1, 2, 0, tzinfo=UTC)  # 等同 +08 的 10:00
    end_utc = datetime(2026, 3, 2, 2, 0, tzinfo=UTC)  # 等同 +08 的 10:00
    segs = split_by_day(start_utc, end_utc)
    assert [s.day for s in segs] == [date(2026, 3, 1), date(2026, 3, 2)]
    assert segs[0].start == dt(2026, 3, 1, 10)
    assert segs[0].hours == 14.0 and segs[1].hours == 10.0
    assert all(s.start.tzinfo == BATCH_TZ for s in segs)


def test_same_utc_instant_two_writes_not_double_counted():
    """同一 UTC 瞬间的两种本地写法切出的日段完全相等，不重复计天。"""
    start_plus8 = dt(2026, 3, 1, 10, tz=BATCH_TZ)
    start_utc = datetime(2026, 3, 1, 2, 0, tzinfo=UTC)
    end = dt(2026, 3, 2, 10)
    assert _normalize_tz(start_plus8) == _normalize_tz(start_utc)
    segs_a = split_by_day(start_plus8, end)
    segs_b = split_by_day(start_utc, end)
    assert segs_a == segs_b
    assert len(segs_a) == len(segs_b) == 2


def test_different_offset_same_instant_plus9():
    """+09:00 与 +08:00 表示同一时刻时归一后相等（偏移不一致审计可标注）。"""
    a = dt(2026, 3, 1, 10, tz=BATCH_TZ)
    b = datetime(2026, 3, 1, 11, 0, tzinfo=PLUS9)
    assert _normalize_tz(a) == _normalize_tz(b)
    assert _normalize_tz(a).utcoffset() == timedelta(hours=8)


def test_zero_length_returns_empty():
    """异常：零长度区间返回空列表，不产生 0 天日段。"""
    assert split_by_day(dt(2026, 3, 1, 10), dt(2026, 3, 1, 10)) == []


def test_negative_length_returns_empty():
    """异常：负时长（脏数据）返回空列表，绝不产生负天数段。"""
    assert split_by_day(dt(2026, 3, 5, 10), dt(2026, 3, 1, 10)) == []


def test_none_end_returns_empty():
    """异常：结束时刻为 None 返回空列表，不抛异常。"""
    assert split_by_day(dt(2026, 3, 1, 10), None) == []


def test_none_start_returns_empty():
    """异常：起始时刻为 None 返回空列表，不抛异常。"""
    assert split_by_day(None, dt(2026, 3, 1, 10)) == []


def test_end_exactly_at_midnight_is_exclusive():
    """含开不含闭：终点正好落在日界时不多切出下一天。"""
    segs = split_by_day(dt(2026, 3, 1, 10), dt(2026, 3, 2, 0))
    assert len(segs) == 1
    assert segs[0].end == dt(2026, 3, 2, 0)
    assert segs[0].hours == 14.0


def test_exact_three_whole_days():
    """整日区间：00:00→3 天后 00:00 恰好切出 3 段，每段 24 小时。"""
    segs = split_by_day(dt(2026, 3, 1, 0), dt(2026, 4, 1, 0))
    assert len(segs) == 31
    assert all(s.hours == 24.0 for s in segs)
    assert segs[-1].day == date(2026, 3, 31)


def test_custom_tz_parameter():
    """可注入参考时区：同一时刻按 UTC 日界切分结果与按 +08 不同。"""
    start = datetime(2026, 3, 1, 20, 0, tzinfo=UTC)
    end = datetime(2026, 3, 2, 4, 0, tzinfo=UTC)
    segs_utc = split_by_day(start, end, tz=UTC)
    segs_plus8 = split_by_day(start, end, tz=BATCH_TZ)
    assert [s.day for s in segs_utc] == [date(2026, 3, 1), date(2026, 3, 2)]
    assert [s.day for s in segs_plus8] == [date(2026, 3, 2)]
