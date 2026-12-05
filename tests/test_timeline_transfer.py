"""task 25：转科连续性（床位与病区变化不打断占床 / 转科当日归属口径待定）。

断言 transfer / bed_change 不改变占床区间数量；转科当日归属 T-3 未确认时
restore_days 标「口径待定」且 pending_conventions 含 T-3；口径确认后由配置切换。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from inpatient_bed_day.config import CONVENTIONS, ConventionConfig
from inpatient_bed_day.facts.policy import pending_conventions_for_events
from inpatient_bed_day.facts.timeline import (
    STATUS_OK,
    STATUS_PENDING_CONVENTION,
    build_occupancy_intervals,
    restore_days,
    split_by_day,
)
from inpatient_bed_day.models import EventType, OccupancyEvent, SourceKind

TZ = timezone(timedelta(hours=8))


def ev(event_type, day, hour, row, ward="W1", bed="B01", encounter="ENC-T1"):
    return OccupancyEvent(
        encounter_no=encounter,
        event_type=event_type,
        occurred_at=datetime(2026, 3, day, hour, tzinfo=TZ),
        ward_code=ward,
        bed_no=bed,
        source_kind=SourceKind.HIS_EVENT,
        source_file="his.xlsx",
        row_no=row,
        field="发生时点",
    )


REF = datetime(2026, 3, 10, 0, tzinfo=TZ)


def test_same_day_transfer_does_not_cut_occupancy():
    """同日转科：08:00 入院、12:00 转科、18:00 出院仍是 1 段完整占床。"""
    events = [
        ev(EventType.ADMIT, 1, 8, 1, "W1", "B01"),
        ev(EventType.TRANSFER, 1, 12, 2, "W2", "B12"),
        ev(EventType.DISCHARGE, 1, 18, 3, "W2", "B12"),
    ]
    occ, _, _, unclosed, admit_at, discharge_at = build_occupancy_intervals(events, REF)
    assert len(occ) == 1
    assert (occ[0].start.hour, occ[0].end.hour) == (8, 18)
    assert unclosed is False
    assert admit_at.hour == 8 and discharge_at.hour == 18


def test_cross_day_transfer_keeps_one_interval():
    """跨日转科：占床区间仍为 1 段，覆盖 3 个日历日。"""
    events = [
        ev(EventType.ADMIT, 1, 8, 1),
        ev(EventType.TRANSFER, 2, 9, 2, "W2", "B12"),
        ev(EventType.DISCHARGE, 3, 10, 3, "W2", "B12"),
    ]
    occ, _, _, _, _, _ = build_occupancy_intervals(events, REF)
    assert len(occ) == 1
    assert len(split_by_day(occ[0].start, occ[0].end)) == 3


def test_multiple_transfers_no_fragmentation():
    """多次连转：逐段转科后占床仍为 1 段，无碎片化。"""
    events = [
        ev(EventType.ADMIT, 1, 8, 1),
        ev(EventType.TRANSFER, 1, 12, 2, "W2", "B12"),
        ev(EventType.TRANSFER, 2, 9, 3, "W3", "B23"),
        ev(EventType.TRANSFER, 2, 15, 4, "W4", "B34"),
        ev(EventType.DISCHARGE, 4, 8, 5, "W4", "B34"),
    ]
    occ, _, _, _, _, _ = build_occupancy_intervals(events, REF)
    assert len(occ) == 1
    assert occ[0].start.day == 1 and occ[0].end.day == 4
    assert len(split_by_day(occ[0].start, occ[0].end)) == 4


def test_bed_change_alone_does_not_cut_occupancy():
    """仅换床（bed_change）：病区不变、床号变化同样不打断占床。"""
    events = [
        ev(EventType.ADMIT, 1, 8, 1, "W1", "B01"),
        ev(EventType.BED_CHANGE, 2, 10, 2, "W1", "B09"),
        ev(EventType.DISCHARGE, 3, 8, 3, "W1", "B09"),
    ]
    occ, _, _, _, _, _ = build_occupancy_intervals(events, REF)
    assert len(occ) == 1
    assert occ[0].row_no == 1  # 出处仍是入科行，不被换床覆盖


def test_transfer_day_convention_pending():
    """转科当日归属 T-3 未确认 → 口径待定拒判，pending_conventions 含 T-3。"""
    events = [
        ev(EventType.ADMIT, 1, 8, 1),
        ev(EventType.TRANSFER, 2, 9, 2, "W2", "B12"),
        ev(EventType.DISCHARGE, 3, 8, 3),
    ]
    r = restore_days("ENC-T1", events, REF)
    assert r.status == STATUS_PENDING_CONVENTION
    assert r.days is None and r.is_judgeable is False
    assert "T-3" in r.pending_conventions
    assert any("口径待定" in x or "未确认口径" in x for x in r.reasons)


def test_two_convention_expectations_via_config():
    """两种口径各一套期望：T-3 未确认→待定清单含 T-3；确认后清单为空。"""
    unconfirmed = ConventionConfig(items=dict(CONVENTIONS))
    confirmed = ConventionConfig(items={**CONVENTIONS, "T-3": "confirmed:归转出科"})
    assert pending_conventions_for_events({"transfer"}, unconfirmed) == ["T-3"]
    assert pending_conventions_for_events({"transfer"}, confirmed) == []
    assert unconfirmed.is_confirmed("T-3") is False
    assert confirmed.is_confirmed("T-3") is True


def test_transfer_is_not_split_stay():
    """转科不构成分解住院：同一住院号 1 段占床；新住院号是另一实体锚。"""
    transfer_events = [
        ev(EventType.ADMIT, 1, 8, 1, encounter="ENC-T1"),
        ev(EventType.TRANSFER, 2, 9, 2, "W2", "B12", encounter="ENC-T1"),
        ev(EventType.DISCHARGE, 3, 8, 3, encounter="ENC-T1"),
    ]
    new_admit = ev(EventType.ADMIT, 2, 9, 9, "W9", "B99", encounter="ENC-T2")
    occ_transfer, _, _, _, _, _ = build_occupancy_intervals(transfer_events, REF)
    occ_new, _, _, _, _, _ = build_occupancy_intervals([new_admit], REF)
    assert len(occ_transfer) == 1
    assert all(e.encounter_no == "ENC-T1" for e in transfer_events)
    assert new_admit.encounter_no == "ENC-T2" != "ENC-T1"
    assert len(occ_new) == 1  # 新住院号是独立住院，不是同一次转科被切两段


def test_out_of_order_transfer_events_still_one_interval():
    """乱序到达（出院排在转科前）仍不打断占床连续性。"""
    events = [
        ev(EventType.DISCHARGE, 3, 8, 3),
        ev(EventType.ADMIT, 1, 8, 1),
        ev(EventType.TRANSFER, 2, 9, 2, "W2", "B12"),
    ]
    occ, _, _, _, _, _ = build_occupancy_intervals(events, REF)
    assert len(occ) == 1
    assert occ[0].start.day == 1 and occ[0].end.day == 3


def test_transfer_with_bad_discharge_no_negative_days():
    """异常：转科后出院早于入院 → 不产生负天数区间。"""
    events = [
        ev(EventType.ADMIT, 5, 8, 1),
        ev(EventType.TRANSFER, 5, 12, 2, "W2", "B12"),
        ev(EventType.DISCHARGE, 1, 8, 3),
    ]
    occ, _, _, _, _, _ = build_occupancy_intervals(events, REF)
    assert occ == []
    r = restore_days("ENC-T1", events, REF)
    assert r.days is None and all(iv.days >= 0 for iv in r.intervals)


def test_transfer_reasons_keep_both_ward_codes_in_events():
    """多次转科的病区码变化完整留在事件里，供 R5 追溯，不丢证据。"""
    events = [
        ev(EventType.ADMIT, 1, 8, 1, "W1", "B01"),
        ev(EventType.TRANSFER, 2, 9, 2, "W2", "B12"),
        ev(EventType.TRANSFER, 3, 9, 3, "W3", "B23"),
        ev(EventType.DISCHARGE, 4, 8, 4, "W3", "B23"),
    ]
    wards = [e.ward_code for e in events]
    assert wards == ["W1", "W2", "W3", "W3"]
    occ, _, _, _, _, _ = build_occupancy_intervals(events, REF)
    assert len(occ) == 1  # 病区码变化不进占床区间分割依据
