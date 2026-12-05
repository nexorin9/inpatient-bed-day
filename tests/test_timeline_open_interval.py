"""task 24：开口区间与未闭合住院（末行未出院 / reference_time 截断 / 补录重算）。

断言开口按参考时点截断、未闭合标记与暂算拒判；补录出院后两版结论都留档；
出院早于入院的脏数据不产生负天数区间。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from inpatient_bed_day.facts.timeline import (
    STATUS_OK,
    STATUS_PENDING_EVIDENCE,
    build_occupancy_intervals,
    restore_days,
    split_by_day,
)
from inpatient_bed_day.models import EventType, OccupancyEvent, SourceKind

TZ = timezone(timedelta(hours=8))


def ev(event_type, when, row, end=None, encounter="ENC-O1", status="parsed"):
    return OccupancyEvent(
        encounter_no=encounter,
        event_type=event_type,
        occurred_at=when,
        occurred_at_end=end,
        source_kind=SourceKind.HIS_EVENT,
        source_file="his.xlsx",
        row_no=row,
        field="发生时点",
        parse_status=status,
        relative_time_expr="3月5日下午" if status == "unparsed" else None,
    )


def dt(d, h, m=0):
    return datetime(2026, 3, d, h, m, tzinfo=TZ)


def test_no_discharge_truncated_at_reference_time():
    """末行未出院：占床区间末端等于 reference_time，且打未闭合标记。"""
    events = [ev(EventType.ADMIT, dt(1, 10), 1)]
    ref = dt(3, 8)
    occ, leaves, borrows, unclosed, admit_at, discharge_at = build_occupancy_intervals(events, ref)
    assert unclosed is True
    assert len(occ) == 1
    assert occ[0].start == dt(1, 10)
    assert occ[0].end == ref
    assert discharge_at == ref
    assert leaves == [] and borrows == []


def test_open_result_is_provisional_not_judgeable():
    """未闭合暂算结果不得进写回清单：days=None、状态证据不足、is_judgeable False。"""
    events = [ev(EventType.ADMIT, dt(1, 10), 1)]
    r = restore_days("ENC-O1", events, dt(3, 8))
    assert r.days is None
    assert r.status == STATUS_PENDING_EVIDENCE
    assert r.is_judgeable is False
    assert r.unclosed is True
    assert any("暂算" in x for x in r.reasons)


def test_backfill_discharge_recompute_two_versions():
    """补录出院后重算：v1 未闭合暂算、v2 确算 3 天，两版留档可对比。"""
    admit = ev(EventType.ADMIT, dt(1, 8), 1)
    ref_v1 = dt(2, 12)
    v1 = build_occupancy_intervals([admit], ref_v1)
    assert v1[3] is True and v1[0][0].end == ref_v1

    discharge = ev(EventType.DISCHARGE, dt(3, 8), 9)
    ref_v2 = dt(4, 0)
    v2 = build_occupancy_intervals([admit, discharge], ref_v2)
    assert v2[3] is False
    assert v2[0][0].end == dt(3, 8)

    r1 = restore_days("ENC-O1", [admit], ref_v1)
    r2 = restore_days("ENC-O1", [admit, discharge], ref_v2)
    assert r1.days is None and r1.unclosed is True
    assert r2.days == 3.0 and r2.status == STATUS_OK and r2.unclosed is False
    assert r1.discharge_row is None and r2.discharge_row == 9


def test_discharge_before_admit_no_negative_days():
    """异常：出院早于入院 → 不产生区间、不产生负天数、转脏行说明。"""
    events = [ev(EventType.ADMIT, dt(5, 10), 1), ev(EventType.DISCHARGE, dt(1, 10), 2)]
    occ, _, _, unclosed, _, _ = build_occupancy_intervals(events, dt(6, 0))
    assert occ == []
    assert unclosed is False
    r = restore_days("ENC-O1", events, dt(6, 0))
    assert r.days is None and r.status == STATUS_PENDING_EVIDENCE
    assert any("脏数据" in x or "负天数" in x for x in r.reasons)
    assert all(iv.days >= 0 for iv in r.intervals)


def test_discharge_equal_admit_no_negative_interval():
    """异常：出院与入院同刻 → 零长度不产生区间，记为脏行。"""
    events = [ev(EventType.ADMIT, dt(2, 10), 1), ev(EventType.DISCHARGE, dt(2, 10), 2)]
    occ, _, _, _, _, _ = build_occupancy_intervals(events, dt(3, 0))
    assert occ == []
    r = restore_days("ENC-O1", events, dt(3, 0))
    assert r.days is None and r.status == STATUS_PENDING_EVIDENCE


def test_reference_time_at_day_boundary():
    """开口区间按日界 reference_time 截断：22:00 起到次日 00:00 只 1 段。"""
    events = [ev(EventType.ADMIT, dt(1, 22), 1)]
    ref = dt(2, 0)
    occ, _, _, unclosed, _, _ = build_occupancy_intervals(events, ref)
    assert unclosed is True and occ[0].end == ref
    assert len(split_by_day(occ[0].start, occ[0].end)) == 1


def test_cross_day_reference_truncation():
    """跨日截断：10:00 起按第 4 日 08:00 截断得 4 个日段。"""
    events = [ev(EventType.ADMIT, dt(1, 10), 1)]
    ref = dt(4, 8)
    occ, _, _, _, _, _ = build_occupancy_intervals(events, ref)
    segs = split_by_day(occ[0].start, occ[0].end)
    assert [s.day for s in segs] == [date(2026, 3, 1), date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4)]
    assert segs[0].hours == 14.0 and segs[-1].hours == 8.0


def test_reference_time_before_admit_no_interval():
    """异常：reference_time 早于入院 → 无占床区间，不产生负天数。"""
    events = [ev(EventType.ADMIT, dt(5, 10), 1)]
    occ, _, _, unclosed, _, _ = build_occupancy_intervals(events, dt(3, 0))
    assert occ == [] and unclosed is True
    assert all(iv.days >= 0 for iv in occ)


def test_unparsed_discharge_treated_as_open():
    """出院时间未解析（相对时间）→ 视作未闭合暂算，不臆测具体日期。"""
    events = [ev(EventType.ADMIT, dt(1, 8), 1), ev(EventType.DISCHARGE, None, 2, status="unparsed")]
    occ, _, _, unclosed, _, _ = build_occupancy_intervals(events, dt(4, 0))
    assert unclosed is True and occ[0].end == dt(4, 0)
    r = restore_days("ENC-O1", events, dt(4, 0))
    assert r.days is None and r.unclosed is True


def test_missing_admit_no_interval():
    """异常：缺入科记录 → 无占床区间、证据不足拒判。"""
    events = [ev(EventType.DISCHARGE, dt(3, 8), 2)]
    occ, _, _, unclosed, admit_at, _ = build_occupancy_intervals(events, dt(4, 0))
    assert occ == [] and admit_at is None and unclosed is False
    r = restore_days("ENC-O1", events, dt(4, 0))
    assert r.days is None and r.status == STATUS_PENDING_EVIDENCE


def test_closed_stay_is_judgeable_after_backfill():
    """补录后确算：整段 3 天可判定并给出准确数值。"""
    events = [ev(EventType.ADMIT, dt(1, 8), 1), ev(EventType.DISCHARGE, dt(3, 8), 2)]
    r = restore_days("ENC-O1", events, dt(4, 0))
    assert r.days == 3.0 and r.status == STATUS_OK and r.is_judgeable is True
    assert len(r.occupied_dates) == 3
