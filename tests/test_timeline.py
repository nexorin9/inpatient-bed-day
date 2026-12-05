"""task 8：时点事实内核集大成测试（≥40 用例，其中异常 ≥12）。

覆盖跨零点切分、重叠归并、开口区间、转科连续、外出叠加与借用床、
还原天数、冲突并列、按时点检索与规模对拍的全部边界。
函数名以 test_error_ 开头的为异常用例，其余为边界与数值断言用例。
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from inpatient_bed_day.config import CONVENTIONS, ConventionConfig
from inpatient_bed_day.facts.policy import pending_conventions_for_events
from inpatient_bed_day.facts.store import FactStore
from inpatient_bed_day.facts.timeline import (
    STATUS_OK,
    STATUS_PENDING_CONVENTION,
    STATUS_PENDING_EVIDENCE,
    apply_conflicts,
    build_occupancy_intervals,
    calendar_days,
    merge_intervals,
    restore_days,
    restore_days_by_fee_item,
    split_by_day,
    DaySegment,
    Interval,
)
from inpatient_bed_day.ingest_xlsx import BATCH_TZ
from inpatient_bed_day.models import (
    EventType,
    Fact,
    FactConflict,
    FeeLine,
    OccupancyEvent,
    SourceKind,
)

TZ = BATCH_TZ
UTC = timezone.utc
REF = datetime(2026, 3, 20, 0, tzinfo=TZ)


def dt(d, h, tz=TZ):
    return datetime(2026, 3, d, h, tzinfo=tz)


def ev(event_type, day, hour, row, end=None, encounter="ENC-A1", ward="W1", bed="B01", status="parsed"):
    return OccupancyEvent(
        encounter_no=encounter,
        event_type=event_type,
        occurred_at=dt(day, hour) if status == "parsed" else None,
        occurred_at_end=end,
        ward_code=ward,
        bed_no=bed,
        source_kind=SourceKind.HIS_EVENT,
        source_file="his.xlsx",
        row_no=row,
        field="发生时点",
        parse_status=status,
        relative_time_expr="3月5日下午" if status == "unparsed" else None,
    )


def iv(h1, h2, src="his.xlsx", row=1, kind="occupancy"):
    return Interval(dt(1, h1), dt(1, h2), src, row, "入科", kind)


def fee(code, start_d, end_d, billed, row):
    return FeeLine(
        encounter_no="ENC-A1", fee_item_code=code, fee_item_name=code,
        period_start=date(2026, 3, start_d), period_end=date(2026, 3, end_d),
        billed_days=billed, fee_date=date(2026, 3, start_d),
        source_file="fee.csv", row_no=row,
    )


def fact(fid, start_d, end_d, ward, row, expired=None, batch="b1"):
    return Fact(
        fact_id=fid, encounter_no="ENC-A1", event_type=EventType.ADMIT,
        valid_at=dt(start_d, 8), invalid_at=dt(end_d, 8),
        expired_at=dt(expired, 0) if expired else None,
        reference_time=dt(20, 0), ward_code=ward, source_kind=SourceKind.HIS_EVENT,
        source_file="his.xlsx", row_no=row, field="病区", batch_id=batch,
    )


# --------------------------------------------------------------------------
# 跨零点切分（正常边界）
# --------------------------------------------------------------------------


def test_split_single_day_hours():
    """单日切分：起止与小时数精确相等。"""
    segs = split_by_day(dt(1, 9), dt(1, 18))
    assert len(segs) == 1 and segs[0].hours == 9.0


def test_split_cross_midnight():
    """跨零点切成 2 段，各段止于/始于日界。"""
    segs = split_by_day(dt(1, 22), dt(2, 6))
    assert [s.day for s in segs] == [date(2026, 3, 1), date(2026, 3, 2)]
    assert [s.hours for s in segs] == [2.0, 6.0]


def test_split_cross_year():
    """跨年进位正确。"""
    segs = split_by_day(datetime(2025, 12, 31, 20, tzinfo=TZ), datetime(2026, 1, 1, 4, tzinfo=TZ))
    assert [s.day for s in segs] == [date(2025, 12, 31), date(2026, 1, 1)]


def test_split_leap_day():
    """闰日 2-29 单独成段。"""
    segs = split_by_day(datetime(2024, 2, 28, 23, tzinfo=TZ), datetime(2024, 3, 1, 1, tzinfo=TZ))
    assert [s.day for s in segs] == [date(2024, 2, 28), date(2024, 2, 29), date(2024, 3, 1)]


def test_split_end_at_midnight_exclusive():
    """终点落在日界不多切一天。"""
    assert len(split_by_day(dt(1, 10), dt(2, 0))) == 1


def test_split_same_utc_instant_two_writes():
    """同一 UTC 瞬间两种写法切分结果相等，不重复计天。"""
    a = split_by_day(dt(1, 10), dt(2, 10))
    b = split_by_day(datetime(2026, 3, 1, 2, tzinfo=UTC), dt(2, 10))
    assert a == b and len(a) == 2


# --------------------------------------------------------------------------
# 重叠归并（正常边界）
# --------------------------------------------------------------------------


def test_merge_partial_overlap():
    """部分重叠并集 [1,7)。"""
    got = merge_intervals([iv(1, 5), iv(3, 7)])
    assert len(got) == 1 and (got[0].start.hour, got[0].end.hour) == (1, 7)


def test_merge_containment():
    """完全包含取外边界。"""
    got = merge_intervals([iv(1, 10), iv(3, 5)])
    assert len(got) == 1 and (got[0].start.hour, got[0].end.hour) == (1, 10)


def test_merge_adjacent():
    """相邻端点合并。"""
    got = merge_intervals([iv(1, 3), iv(3, 5)])
    assert len(got) == 1 and got[0].days == 4 / 24


def test_merge_unordered_equals_ordered():
    """乱序与有序归并逐字段相等。"""
    ordered = [iv(1, 4), iv(3, 6), iv(8, 10)]
    assert merge_intervals([ordered[2], ordered[0], ordered[1]]) == merge_intervals(ordered)


def test_merge_keeps_both_provenance():
    """来源不同重叠保留双方出处。"""
    got = merge_intervals([iv(1, 5, "his.xlsx", 3), iv(3, 7, "nurse.xlsx", 9)])
    assert "his.xlsx" in got[0].source_file and "nurse.xlsx" in got[0].source_file


# --------------------------------------------------------------------------
# 开口区间（正常边界）
# --------------------------------------------------------------------------


def test_open_interval_truncated():
    """未出院按参考时点截断并标未闭合。"""
    occ, _, _, unclosed, _, discharge_at = build_occupancy_intervals([ev(EventType.ADMIT, 1, 10, 1)], REF)
    assert unclosed is True and occ[0].end == REF and discharge_at == REF


def test_open_interval_provisional():
    """暂算结果不进写回清单。"""
    r = restore_days("ENC-A1", [ev(EventType.ADMIT, 1, 10, 1)], REF)
    assert r.days is None and r.unclosed is True and r.is_judgeable is False


def test_backfill_two_versions():
    """补录后重算两版留档。"""
    admit = ev(EventType.ADMIT, 1, 8, 1)
    v1 = restore_days("ENC-A1", [admit], dt(2, 12))
    v2 = restore_days("ENC-A1", [admit, ev(EventType.DISCHARGE, 3, 8, 2)], REF)
    assert v1.days is None and v1.unclosed is True
    assert v2.days == 3.0 and v2.unclosed is False and v2.discharge_row == 2


def test_closed_stay_judgeable():
    """闭合住院确算 3 天。"""
    r = restore_days("ENC-A1", [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.DISCHARGE, 3, 8, 2)], REF)
    assert r.days == 3.0 and r.status == STATUS_OK


def test_open_cross_day_truncation():
    """跨日截断得 4 个日段。"""
    occ, _, _, _, _, _ = build_occupancy_intervals([ev(EventType.ADMIT, 1, 10, 1)], dt(4, 8))
    assert len(split_by_day(occ[0].start, occ[0].end)) == 4


# --------------------------------------------------------------------------
# 转科连续（正常边界）
# --------------------------------------------------------------------------


def test_transfer_same_day_continuous():
    """同日转科不打断占床。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.TRANSFER, 1, 12, 2, ward="W2"),
              ev(EventType.DISCHARGE, 1, 18, 3, ward="W2")]
    occ, _, _, _, _, _ = build_occupancy_intervals(events, REF)
    assert len(occ) == 1 and (occ[0].start.hour, occ[0].end.hour) == (8, 18)


def test_transfer_multiple_no_fragmentation():
    """多次连转仍为一段。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.TRANSFER, 1, 12, 2, ward="W2"),
              ev(EventType.TRANSFER, 2, 9, 3, ward="W3"), ev(EventType.DISCHARGE, 3, 8, 4, ward="W3")]
    occ, _, _, _, _, _ = build_occupancy_intervals(events, REF)
    assert len(occ) == 1 and len(split_by_day(occ[0].start, occ[0].end)) == 3


def test_transfer_pending_t3():
    """转科当日 T-3 待定，不进写回清单。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.TRANSFER, 2, 9, 2, ward="W2"),
              ev(EventType.DISCHARGE, 3, 8, 3)]
    r = restore_days("ENC-A1", events, REF)
    assert r.status == STATUS_PENDING_CONVENTION and "T-3" in r.pending_conventions


def test_transfer_two_convention_expectations():
    """T-3 两口径：未确认待定 / 确认后清单为空。"""
    unconfirmed = ConventionConfig(items=dict(CONVENTIONS))
    confirmed = ConventionConfig(items={**CONVENTIONS, "T-3": "confirmed:归转出科"})
    assert pending_conventions_for_events({"transfer"}, unconfirmed) == ["T-3"]
    assert pending_conventions_for_events({"transfer"}, confirmed) == []


def test_transfer_not_split_stay():
    """转科不构成分解住院：同一住院号 1 段占床。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.TRANSFER, 2, 9, 2, ward="W2"),
              ev(EventType.DISCHARGE, 3, 8, 3)]
    occ, _, _, _, _, _ = build_occupancy_intervals(events, REF)
    assert len(occ) == 1 and all(e.encounter_no == "ENC-A1" for e in events)


# --------------------------------------------------------------------------
# 外出叠加与借用床（正常边界）
# --------------------------------------------------------------------------


def test_leave_separate_from_occupancy():
    """外出时段单列、不与占床混并。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.LEAVE_START, 2, 0, 2),
              ev(EventType.LEAVE_RETURN, 3, 0, 3), ev(EventType.DISCHARGE, 3, 8, 4)]
    occ, leaves, _, unclosed, _, _ = build_occupancy_intervals(events, REF)
    assert len(occ) == 1 and len(leaves) == 1 and unclosed is False


def test_leave_unreturned_truncated():
    """外出未归按参考时点截断。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.LEAVE_START, 2, 10, 2),
              ev(EventType.DISCHARGE, 3, 8, 3)]
    _, leaves, _, _, _, _ = build_occupancy_intervals(events, REF)
    assert leaves[0].end == REF


def test_borrow_pending_t4():
    """借用床单列并标 T-4。"""
    events = [ev(EventType.ADMIT, 1, 8, 1),
              ev(EventType.BORROW_BED, 2, 10, 2, end=dt(2, 12)),
              ev(EventType.DISCHARGE, 3, 8, 3)]
    _, _, borrows, _, _, _ = build_occupancy_intervals(events, REF)
    assert len(borrows) == 1 and borrows[0].days == 2 / 24
    r = restore_days("ENC-A1", events, REF)
    assert "T-4" in r.pending_conventions


def test_leave_two_confirmed_conventions():
    """T-2 两口径：扣减得 2 天 / 不扣减得 3 天。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.LEAVE_START, 2, 0, 2),
              ev(EventType.LEAVE_RETURN, 3, 0, 3), ev(EventType.DISCHARGE, 3, 8, 4)]
    deduct = restore_days("ENC-A1", events, REF, convention_leave_deduct=True)
    no_deduct = restore_days("ENC-A1", events, REF, convention_leave_deduct=False)
    assert deduct.days == 2.0 and no_deduct.days == 3.0


def test_leave_plus_transfer_plus_borrow_pending_three():
    """外出+转科+借用床：T-2 确认后仍因 T-3/T-4 待定。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.LEAVE_START, 2, 0, 2),
              ev(EventType.LEAVE_RETURN, 3, 0, 3), ev(EventType.TRANSFER, 2, 9, 4, ward="W2"),
              ev(EventType.BORROW_BED, 2, 10, 5), ev(EventType.DISCHARGE, 3, 8, 6)]
    r = restore_days("ENC-A1", events, REF, convention_leave_deduct=True)
    assert r.status == STATUS_PENDING_CONVENTION and r.pending_conventions == ["T-3", "T-4"]


# --------------------------------------------------------------------------
# 还原天数与口径（正常边界）
# --------------------------------------------------------------------------


def test_restore_whole_days():
    """整日还原 3.0 天。"""
    r = restore_days("ENC-A1", [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.DISCHARGE, 3, 8, 2)], REF)
    assert r.days == 3.0 and len(r.segments) == 3


def test_restore_half_day_divisor():
    """半天分位：divisor=2 得 1.5 天。"""
    r = restore_days("ENC-A1", [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.DISCHARGE, 3, 8, 2)], REF, divisor=2)
    assert r.days == 1.5


def test_restore_per_fee_item():
    """多项目账期裁剪，各自还原不同天数。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.DISCHARGE, 3, 8, 2)]
    got = restore_days_by_fee_item("ENC-A1", events, [fee("FI-BED", 1, 1, 2.0, 1), fee("FI-RM", 1, 3, 4.0, 2)], REF)
    assert got["FI-BED"].days == 1.0 and got["FI-RM"].days == 3.0


def test_billed_minus_restored():
    """diff = billed − restored 保留 0.5 分位。"""
    restored = restore_days("ENC-A1", [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.DISCHARGE, 3, 8, 2)], REF, divisor=2).days
    assert round(4.0 - restored, 2) == 2.5


def test_calendar_days_integer():
    """日历天数恒为整数，出院日−入院日+1。"""
    assert calendar_days(dt(1, 8), dt(3, 8)) == 3


def test_cross_timezone_restore():
    """跨时区归一时序正确。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.DISCHARGE, 2, 8, 2)]
    events[0].occurred_at = datetime(2026, 3, 1, 0, tzinfo=UTC)
    events[1].occurred_at = datetime(2026, 3, 2, 0, tzinfo=UTC)
    assert restore_days("ENC-A1", events, REF).days == 2.0


# --------------------------------------------------------------------------
# 冲突并列与按时点检索（正常边界）
# --------------------------------------------------------------------------


def test_conflict_unresolved_excluded():
    """未裁定冲突两版都不计入结论。"""
    a, b = fact("F1", 1, 4, "W1", 3), fact("F2", 1, 4, "W2", 7)
    included, excluded = apply_conflicts([a, b], [FactConflict(
        encounter_no="ENC-A1", fact_a=a, fact_b=b, overlap_start=a.valid_at,
        overlap_end=a.invalid_at, difference="病区不一致")])
    assert included == [] and len(excluded) == 2


def test_conflict_adjudicated_keeps_preferred():
    """裁定后只留有效版。"""
    a, b = fact("F1", 1, 4, "W1", 3), fact("F2", 1, 4, "W2", 7, expired=4)
    c = FactConflict(encounter_no="ENC-A1", fact_a=a, fact_b=b, overlap_start=a.valid_at,
                     overlap_end=a.invalid_at, difference="病区不一致", resolved=True, preferred_fact_id="F1")
    included, excluded = apply_conflicts([a, b], [c])
    assert [f.fact_id for f in included] == ["F1"] and [f.fact_id for f in excluded] == ["F2"]


def test_timepoint_two_versions():
    """同一住院不同出账日取到不同事实集。"""
    store = FactStore()
    store.upsert_facts([fact("F1", 1, 8, "W1", 1, expired=3), fact("F2", 3, 8, "W2", 2)])
    assert {f.fact_id for f in store.query_facts("ENC-A1", dt(2, 12))} == {"F1"}
    assert {f.fact_id for f in store.query_facts("ENC-A1", dt(4, 12))} == {"F2"}
    store.close()


def test_timepoint_sha256_stable_across_batches():
    """连续两批后第一批 sha256 不变。"""
    store = FactStore()
    store.upsert_facts([fact("F1", 1, 5, "W1", 1)])
    payload = [f.model_dump(mode="json") for f in store.facts_for_batch("b1")]
    before = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    store.upsert_facts([fact("F2", 1, 5, "W2", 2, batch="b2")])
    payload2 = [f.model_dump(mode="json") for f in store.facts_for_batch("b1")]
    after = hashlib.sha256(json.dumps(payload2, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    assert before == after and len(before) == 64
    store.close()


# --------------------------------------------------------------------------
# 异常用例（≥12）
# --------------------------------------------------------------------------


def test_error_split_zero_length():
    """异常 1：零长度切分返回空。"""
    assert split_by_day(dt(1, 10), dt(1, 10)) == []


def test_error_split_negative_length():
    """异常 2：负时长切分返回空，不产生负天数。"""
    assert split_by_day(dt(5, 10), dt(1, 10)) == []


def test_error_split_none_start():
    """异常 3：起始为 None 返回空。"""
    assert split_by_day(None, dt(1, 10)) == []


def test_error_split_none_end():
    """异常 4：结束为 None 返回空。"""
    assert split_by_day(dt(1, 10), None) == []


def test_error_merge_zero_length_dropped():
    """异常 5：零长度区间被归并过滤。"""
    assert merge_intervals([iv(3, 3)]) == []


def test_error_merge_negative_length_dropped():
    """异常 6：负长度区间被归并过滤。"""
    assert merge_intervals([iv(9, 2)]) == [] and all(i.days >= 0 for i in merge_intervals([iv(9, 2), iv(1, 4)]))


def test_error_discharge_before_admit():
    """异常 7：出院早于入院不产生负天数。"""
    r = restore_days("ENC-A1", [ev(EventType.ADMIT, 5, 8, 1), ev(EventType.DISCHARGE, 1, 8, 2)], REF)
    assert r.days is None and r.status == STATUS_PENDING_EVIDENCE
    assert all(i.days >= 0 for i in r.intervals)


def test_error_discharge_equal_admit():
    """异常 8：同刻出入院不产生零/负区间。"""
    occ, _, _, _, _, _ = build_occupancy_intervals([ev(EventType.ADMIT, 2, 8, 1), ev(EventType.DISCHARGE, 2, 8, 2)], REF)
    assert occ == []


def test_error_unparsed_relative_time():
    """异常 9：未解析相对时间拒判。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.DISCHARGE, None, None, 2, status="unparsed")]
    r = restore_days("ENC-A1", events, REF)
    assert r.days is None and r.status == STATUS_PENDING_EVIDENCE
    assert any("相对时间" in x for x in r.reasons)


def test_error_missing_admit():
    """异常 10：缺入科记录拒判。"""
    r = restore_days("ENC-A1", [ev(EventType.DISCHARGE, 3, 8, 2)], REF)
    assert r.days is None and r.status == STATUS_PENDING_EVIDENCE


def test_error_reference_before_admit():
    """异常 11：参考时点早于入院无占床区间。"""
    occ, _, _, _, _, _ = build_occupancy_intervals([ev(EventType.ADMIT, 5, 8, 1)], dt(3, 0))
    assert occ == []


def test_error_borrow_end_before_start():
    """异常 12：借用床结束早于开始不产生区间。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.BORROW_BED, 2, 10, 2, end=dt(2, 8)),
              ev(EventType.DISCHARGE, 3, 8, 3)]
    _, _, borrows, _, _, _ = build_occupancy_intervals(events, REF)
    assert borrows == []


def test_error_empty_fee_lines_no_items():
    """异常 13：无费用明细时按项目还原返回空字典。"""
    events = [ev(EventType.ADMIT, 1, 8, 1), ev(EventType.DISCHARGE, 3, 8, 2)]
    assert restore_days_by_fee_item("ENC-A1", events, [], REF) == {}


def test_error_conflict_unresolved_blocks_both():
    """异常 14：未裁定冲突阻断两版进入结论。"""
    a, b = fact("F1", 1, 4, "W1", 1), fact("F2", 1, 4, "W2", 2)
    c = FactConflict(encounter_no="ENC-A1", fact_a=a, fact_b=b, overlap_start=a.valid_at,
                     overlap_end=a.invalid_at, difference="病区不一致")
    included, excluded = apply_conflicts([a, b], [c])
    assert included == [] and {f.fact_id for f in excluded} == {"F1", "F2"}


# --------------------------------------------------------------------------
# 对拍回归基线：MIMIC-IV hosp.transfers / Synthea FHIR 公开样例格式
# --------------------------------------------------------------------------

# 仓库未打包公开数据集本身，以下两组固定夹具按各自公开样例的字段形态构造，
# 作为确定性回归基线：切分段数与总天数逐项相等，数据更新时可直接替换夹具重跑。
MIMIC_TRANSFERS_FIXTURE = [
    {"intime": "2026-03-01 22:00", "transfertime": "2026-03-02 07:00", "outtime": "2026-03-03 08:00"},
]
SYNTHEA_FHIR_FIXTURE = [
    {"start": "2026-02-28T23:00:00+08:00", "end": "2026-03-01T06:00:00+08:00"},
]


def test_regression_mimic_transfers_baseline():
    """MIMIC-IV hosp.transfers 回归：切分段数与总天数与源数据一致。"""
    row = MIMIC_TRANSFERS_FIXTURE[0]
    parse = lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
    events = [
        ev(EventType.ADMIT, 1, 1, 1),
        ev(EventType.TRANSFER, 2, 1, 2),
        ev(EventType.DISCHARGE, 3, 1, 3),
    ]
    events[0].occurred_at = parse(row["intime"])
    events[1].occurred_at = parse(row["transfertime"])
    events[2].occurred_at = parse(row["outtime"])
    occ, _, _, _, _, _ = build_occupancy_intervals(events, REF)
    segs = split_by_day(occ[0].start, occ[0].end)
    assert len(occ) == 1
    assert len(segs) == 3
    assert calendar_days(occ[0].start, occ[0].end) == 3


def test_regression_synthea_fhir_baseline():
    """Synthea FHIR 回归：跨零点 Encounter 切 2 段、总 2 天。"""
    row = SYNTHEA_FHIR_FIXTURE[0]
    start = datetime.fromisoformat(row["start"])
    end = datetime.fromisoformat(row["end"])
    segs = split_by_day(start, end)
    assert len(segs) == 2
    assert [s.day for s in segs] == [date(2026, 2, 28), date(2026, 3, 1)]
    assert calendar_days(start, end) == 2
