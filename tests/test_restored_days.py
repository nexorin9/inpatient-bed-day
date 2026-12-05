"""task 27：还原占床天数计算器（按 fee_item_code 分别计 / 到分位 / 出账口径时点取事实）。

逐条断言整日、0.5 天分位、开口暂算、多项目账期裁剪、出账前后两版差异与跨时区归一。
billed_days 取自费用明细，diff = billed − restored。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from inpatient_bed_day.facts.timeline import (
    STATUS_OK,
    STATUS_PENDING_EVIDENCE,
    restore_days,
    restore_days_by_fee_item,
    split_by_day,
)
from inpatient_bed_day.models import EventType, FeeLine, OccupancyEvent, SourceKind

TZ = timezone(timedelta(hours=8))
UTC = timezone.utc
REF = datetime(2026, 3, 10, 0, tzinfo=TZ)


def ev(event_type, when, row, status="parsed"):
    return OccupancyEvent(
        encounter_no="ENC-R1",
        event_type=event_type,
        occurred_at=when,
        source_kind=SourceKind.HIS_EVENT,
        source_file="his.xlsx",
        row_no=row,
        field="发生时点",
        parse_status=status,
        relative_time_expr="3月5日下午" if status == "unparsed" else None,
    )


def dt(d, h):
    return datetime(2026, 3, d, h, tzinfo=TZ)


def fee(code, start_d, end_d, billed, row):
    return FeeLine(
        encounter_no="ENC-R1", fee_item_code=code, fee_item_name=code,
        period_start=date(2026, 3, start_d), period_end=date(2026, 3, end_d),
        billed_days=billed, fee_date=date(2026, 3, start_d),
        source_file="fee.csv", row_no=row,
    )


def test_whole_three_days_equals_three():
    """整日：3 月 1 日 08:00 到 3 日 08:00 还原 3.0 天。"""
    events = [ev(EventType.ADMIT, dt(1, 8), 1), ev(EventType.DISCHARGE, dt(3, 8), 2)]
    r = restore_days("ENC-R1", events, REF)
    assert r.days == 3.0 and r.status == STATUS_OK
    assert r.occupied_dates == [date(2026, 3, 1), date(2026, 3, 2), date(2026, 3, 3)]
    assert len(r.segments) == 3


def test_single_day_equals_one():
    """单日住院：同日 09:00—18:00 还原 1.0 天。"""
    events = [ev(EventType.ADMIT, dt(1, 9), 1), ev(EventType.DISCHARGE, dt(1, 18), 2)]
    assert restore_days("ENC-R1", events, REF).days == 1.0


def test_half_day_divisor_two_single_day():
    """半天分位：divisor=2 时单日还原 0.5 天，不四舍五入到整数。"""
    events = [ev(EventType.ADMIT, dt(1, 9), 1), ev(EventType.DISCHARGE, dt(1, 18), 2)]
    r = restore_days("ENC-R1", events, REF, divisor=2)
    assert r.days == 0.5 and r.status == STATUS_OK


def test_half_day_divisor_two_three_days():
    """半天分位三日：3/2 = 1.5 天，保留 0.5 分位。"""
    events = [ev(EventType.ADMIT, dt(1, 8), 1), ev(EventType.DISCHARGE, dt(3, 8), 2)]
    assert restore_days("ENC-R1", events, REF, divisor=2).days == 1.5


def test_half_day_divisor_two_two_days():
    """半天分位两日：2/2 = 1.0 天。"""
    events = [ev(EventType.ADMIT, dt(1, 8), 1), ev(EventType.DISCHARGE, dt(2, 8), 2)]
    assert restore_days("ENC-R1", events, REF, divisor=2).days == 1.0


def test_open_stay_is_not_judgeable():
    """开口住院：days=None，不进写回清单，参考时点写入原因说明。"""
    events = [ev(EventType.ADMIT, dt(1, 8), 1)]
    r = restore_days("ENC-R1", events, REF)
    assert r.days is None and r.unclosed is True
    assert r.status == STATUS_PENDING_EVIDENCE
    assert any("2026-03-10" in x for x in r.reasons)


def test_bad_discharge_no_negative_days():
    """异常：出院早于入院 → 拒判且无负天数。"""
    events = [ev(EventType.ADMIT, dt(5, 8), 1), ev(EventType.DISCHARGE, dt(1, 8), 2)]
    r = restore_days("ENC-R1", events, REF)
    assert r.days is None and r.status == STATUS_PENDING_EVIDENCE
    assert all(i.days >= 0 for i in r.intervals)


def test_unparsed_relative_time_rejects():
    """异常：未解析相对时间表述 → 证据不足拒判，不按批次日臆测。"""
    events = [ev(EventType.ADMIT, dt(1, 8), 1), ev(EventType.DISCHARGE, None, 2, status="unparsed")]
    r = restore_days("ENC-R1", events, REF)
    assert r.days is None and r.status == STATUS_PENDING_EVIDENCE
    assert any("相对时间" in x for x in r.reasons)


def test_multiple_fee_items_counted_separately():
    """多项目分别计：床位费账期 1 日、诊查费账期 3 日，各自还原不共用一个天数。"""
    events = [ev(EventType.ADMIT, dt(1, 8), 1), ev(EventType.DISCHARGE, dt(3, 8), 2)]
    lines = [fee("FI-BED", 1, 1, 2.0, 1), fee("FI-RM", 1, 3, 4.0, 2)]
    got = restore_days_by_fee_item("ENC-R1", events, lines, REF)
    assert set(got) == {"FI-BED", "FI-RM"}
    assert got["FI-BED"].days == 1.0
    assert got["FI-RM"].days == 3.0
    assert got["FI-BED"].occupied_dates == [date(2026, 3, 1)]


def test_multiple_fee_items_half_day_divisor():
    """多项目 + 半天分位：1 日账期 0.5 天、3 日账期 1.5 天。"""
    events = [ev(EventType.ADMIT, dt(1, 8), 1), ev(EventType.DISCHARGE, dt(3, 8), 2)]
    lines = [fee("FI-BED", 1, 1, 2.0, 1), fee("FI-RM", 1, 3, 4.0, 2)]
    got = restore_days_by_fee_item("ENC-R1", events, lines, REF, divisor=2)
    assert got["FI-BED"].days == 0.5
    assert got["FI-RM"].days == 1.5


def test_billed_minus_restored_keeps_half_day():
    """diff = billed − restored：4.0 − 1.5 = 2.5，保留 0.5 分位。"""
    events = [ev(EventType.ADMIT, dt(1, 8), 1), ev(EventType.DISCHARGE, dt(3, 8), 2)]
    restored = restore_days("ENC-R1", events, REF, divisor=2).days
    line = fee("FI-RM", 1, 3, 4.0, 2)
    assert restored == 1.5
    assert round(line.billed_days - restored, 2) == 2.5


def test_reference_time_before_and_after_backfill_differs():
    """出账时点前后两版：开口暂算覆盖 2 日，补录后确算 3 日，逐项可对比。"""
    admit = ev(EventType.ADMIT, dt(1, 8), 1)
    before = restore_days("ENC-R1", [admit], datetime(2026, 3, 2, 8, tzinfo=TZ))
    after = restore_days("ENC-R1", [admit, ev(EventType.DISCHARGE, dt(3, 8), 2)], REF)
    assert before.days is None and after.days == 3.0
    assert before.occupied_dates == [date(2026, 3, 1), date(2026, 3, 2)]
    assert len(before.segments) == 2 and len(after.segments) == 3


def test_cross_timezone_normalized_to_one_day():
    """跨时区：入科 +08 与出院 UTC 表示同一本地时序，归一后还原 2.0 天。"""
    admit = ev(EventType.ADMIT, datetime(2026, 3, 1, 0, 0, tzinfo=UTC), 1)  # +08 的 08:00
    discharge = ev(EventType.DISCHARGE, datetime(2026, 3, 2, 0, 0, tzinfo=UTC), 2)  # +08 的 08:00
    r = restore_days("ENC-R1", [admit, discharge], REF)
    assert r.days == 2.0
    assert r.admit_at == dt(1, 8) and r.discharge_at == dt(2, 8)
    assert len(split_by_day(r.admit_at, r.discharge_at)) == 2


def test_fee_item_rejects_propagate_to_each_item():
    """拒判传递：转科 T-3 未确认时每个项目的还原结果都为 None 且状态一致。"""
    events = [
        ev(EventType.ADMIT, dt(1, 8), 1),
        ev(EventType.TRANSFER, dt(2, 9), 2),
        ev(EventType.DISCHARGE, dt(3, 8), 3),
    ]
    lines = [fee("FI-BED", 1, 3, 3.0, 1)]
    got = restore_days_by_fee_item("ENC-R1", events, lines, REF)
    assert got["FI-BED"].days is None
    assert got["FI-BED"].status == "口径待定"
    assert "T-3" in got["FI-BED"].pending_conventions
