"""task 26：外出时段叠加与借用床语义（T-2 / T-4 口径待定）。

断言 leave_start/leave_return 与借用床单列、外出未归按 reference_time 截断，
并用 restore_days 的 convention_leave_deduct 参数覆盖两种已确认口径与未确认口径。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from inpatient_bed_day.facts.timeline import (
    STATUS_OK,
    STATUS_PENDING_CONVENTION,
    build_occupancy_intervals,
    restore_days,
    split_by_day,
)
from inpatient_bed_day.models import EventType, OccupancyEvent, SourceKind

TZ = timezone(timedelta(hours=8))
REF = datetime(2026, 3, 10, 0, tzinfo=TZ)


def ev(event_type, day, hour, row, end=None, encounter="ENC-L1", ward="W1", bed="B01"):
    return OccupancyEvent(
        encounter_no=encounter,
        event_type=event_type,
        occurred_at=datetime(2026, 3, day, hour, tzinfo=TZ),
        occurred_at_end=end,
        ward_code=ward,
        bed_no=bed,
        source_kind=SourceKind.LEAVE_REGISTRY,
        source_file="nurse.xlsx",
        row_no=row,
        field="登记时间",
    )


def stay_and_leave():
    """3 日住院，中间整日外出，返回事件列表。"""
    return [
        ev(EventType.ADMIT, 1, 8, 1),
        ev(EventType.LEAVE_START, 2, 0, 2),
        ev(EventType.LEAVE_RETURN, 3, 0, 3),
        ev(EventType.DISCHARGE, 3, 8, 4),
    ]


def test_leave_after_return_is_separate_interval():
    """外出后归返：外出区间单列、不与占床区间混在一起。"""
    events = stay_and_leave()
    occ, leaves, borrows, unclosed, _, _ = build_occupancy_intervals(events, REF)
    assert len(occ) == 1 and len(leaves) == 1 and borrows == []
    assert occ[0].start.day == 1 and occ[0].end.day == 3
    assert leaves[0].start == datetime(2026, 3, 2, 0, tzinfo=TZ)
    assert leaves[0].end == datetime(2026, 3, 3, 0, tzinfo=TZ)
    assert leaves[0].kind == "leave"
    assert unclosed is False


def test_leave_without_return_truncated_at_reference_time():
    """外出未登记归返：开口区间按 reference_time 截断并标记来源。"""
    events = [
        ev(EventType.ADMIT, 1, 8, 1),
        ev(EventType.LEAVE_START, 2, 10, 2),
        ev(EventType.DISCHARGE, 3, 8, 3),
    ]
    ref = datetime(2026, 3, 5, 12, tzinfo=TZ)
    occ, leaves, _, _, _, _ = build_occupancy_intervals(events, ref)
    assert len(leaves) == 1
    assert leaves[0].start == datetime(2026, 3, 2, 10, tzinfo=TZ)
    assert leaves[0].end == ref
    assert leaves[0].source_file == "nurse.xlsx" and leaves[0].row_no == 2


def test_borrow_bed_is_separate_with_pending_t4():
    """借用床单列且标 T-4 口径待定：不默认按占床计费也不默认剔除。"""
    events = [
        ev(EventType.ADMIT, 1, 8, 1),
        ev(EventType.BORROW_BED, 2, 10, 2, end=datetime(2026, 3, 2, 12, tzinfo=TZ)),
        ev(EventType.DISCHARGE, 3, 8, 3),
    ]
    occ, leaves, borrows, _, _, _ = build_occupancy_intervals(events, REF)
    assert len(borrows) == 1 and leaves == [] and len(occ) == 1
    assert borrows[0].kind == "borrow"
    assert borrows[0].days == 2 / 24
    r = restore_days("ENC-L1", events, REF)
    assert r.status == STATUS_PENDING_CONVENTION and r.days is None
    assert "T-4" in r.pending_conventions


def test_open_borrow_truncated_at_reference_time():
    """借用床无结束时刻：按 reference_time 截断为开口段。"""
    ref = datetime(2026, 3, 6, 9, tzinfo=TZ)
    events = [
        ev(EventType.ADMIT, 1, 8, 1),
        ev(EventType.BORROW_BED, 3, 10, 2),
        ev(EventType.DISCHARGE, 4, 8, 3),
    ]
    _, _, borrows, _, _, _ = build_occupancy_intervals(events, ref)
    assert len(borrows) == 1
    assert borrows[0].end == ref
    assert borrows[0].start == datetime(2026, 3, 3, 10, tzinfo=TZ)


def test_leave_crossing_billing_day_splits_into_two():
    """外出跨越出账日：23:00→次日 01:00 切成 2 个日段。"""
    events = [
        ev(EventType.ADMIT, 1, 8, 1),
        ev(EventType.LEAVE_START, 1, 23, 2),
        ev(EventType.LEAVE_RETURN, 2, 1, 3),
        ev(EventType.DISCHARGE, 3, 8, 4),
    ]
    occ, leaves, _, _, _, _ = build_occupancy_intervals(events, REF)
    segs = split_by_day(leaves[0].start, leaves[0].end)
    assert len(segs) == 2
    assert [s.day for s in segs] == [date(2026, 3, 1), date(2026, 3, 2)]
    assert segs[0].hours == 1.0 and segs[1].hours == 1.0
    assert len(occ) == 1


def test_leave_plus_transfer_pending_both_conventions():
    """外出与转科叠加：pending_conventions 同时含 T-2 与 T-3。"""
    events = [
        ev(EventType.ADMIT, 1, 8, 1),
        ev(EventType.LEAVE_START, 2, 0, 2),
        ev(EventType.LEAVE_RETURN, 2, 4, 3),
        ev(EventType.TRANSFER, 2, 10, 4, ward="W2", bed="B12"),
        ev(EventType.DISCHARGE, 3, 8, 5, ward="W2", bed="B12"),
    ]
    r = restore_days("ENC-L1", events, REF)
    assert r.status == STATUS_PENDING_CONVENTION and r.days is None
    assert r.pending_conventions == ["T-2", "T-3"]


def test_three_leave_convention_expectations():
    """T-2 三态：未确认拒判；确认扣减得 2 天；确认不扣减得 3 天。"""
    events = stay_and_leave()
    unconfirmed = restore_days("ENC-L1", events, REF, convention_leave_deduct=None)
    deduct = restore_days("ENC-L1", events, REF, convention_leave_deduct=True)
    no_deduct = restore_days("ENC-L1", events, REF, convention_leave_deduct=False)
    assert unconfirmed.status == STATUS_PENDING_CONVENTION and unconfirmed.days is None
    assert unconfirmed.pending_conventions == ["T-2"]
    assert deduct.status == STATUS_OK and deduct.days == 2.0 and deduct.pending_conventions == []
    assert no_deduct.status == STATUS_OK and no_deduct.days == 3.0 and no_deduct.pending_conventions == []


def test_leave_hours_and_remaining_occupancy_do_not_overlap():
    """外出时长与剩余占床时长分别统计、互不覆盖，合计等于完整住院天数。"""
    events = stay_and_leave()
    occ, leaves, _, _, _, _ = build_occupancy_intervals(events, REF)
    full_days = sum(len(split_by_day(i.start, i.end)) for i in occ)
    leave_days = sum(i.days for i in leaves)
    deduct = restore_days("ENC-L1", events, REF, convention_leave_deduct=True)
    assert full_days == 3.0
    assert leave_days == 1.0
    assert deduct.days == 2.0
    assert deduct.days + leave_days == full_days


def test_merge_multiple_leaves_before_convention_apply():
    """多段外出先归并不重叠，确认扣减后只扣一次。"""
    events = [
        ev(EventType.ADMIT, 1, 8, 1),
        ev(EventType.LEAVE_START, 2, 0, 2),
        ev(EventType.LEAVE_RETURN, 2, 6, 3),
        ev(EventType.LEAVE_START, 2, 12, 4),
        ev(EventType.LEAVE_RETURN, 3, 0, 5),
        ev(EventType.DISCHARGE, 3, 8, 6),
    ]
    _, leaves, _, _, _, _ = build_occupancy_intervals(events, REF)
    assert len(leaves) == 2 and leaves[0].end < leaves[1].start
    r = restore_days("ENC-L1", events, REF, convention_leave_deduct=True)
    assert r.days == 3.0  # 同日两段外出合计不足一日，按日段仍计 3 日


def test_leave_all_day_with_transfer_borrow_pending_three():
    """外出+转科+借用床：两种口径都确认后仍因 T-3/T-4 待定而拒判。"""
    events = [
        ev(EventType.ADMIT, 1, 8, 1),
        ev(EventType.LEAVE_START, 2, 0, 2),
        ev(EventType.LEAVE_RETURN, 3, 0, 3),
        ev(EventType.TRANSFER, 2, 9, 4, ward="W2", bed="B12"),
        ev(EventType.BORROW_BED, 2, 10, 5),
        ev(EventType.DISCHARGE, 3, 8, 6),
    ]
    r = restore_days("ENC-L1", events, REF, convention_leave_deduct=True)
    assert r.status == STATUS_PENDING_CONVENTION and r.days is None
    assert r.pending_conventions == ["T-3", "T-4"]
