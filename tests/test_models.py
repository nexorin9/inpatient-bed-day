"""task 4：领域模型测试（四窗口、唯一实体锚、写回模型）。"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from inpatient_bed_day.models import (
    Adjudication,
    Correction,
    EventType,
    Fact,
    FactConflict,
    FeeLine,
    OccupancyEvent,
    SourceKind,
)

TZ = timezone(timedelta(hours=8))


def _fact(**kw):
    base = dict(
        fact_id="f1", encounter_no="ENC-1", event_type=EventType.ADMIT,
        valid_at=datetime(2026, 3, 1, 10, tzinfo=TZ),
        invalid_at=datetime(2026, 3, 5, 10, tzinfo=TZ),
        source_kind=SourceKind.HIS_EVENT, source_file="x.xlsx", row_no=3, field="入科",
    )
    base.update(kw)
    return Fact(**base)


def test_fact_four_windows():
    f = _fact()
    assert f.valid_at and f.invalid_at
    assert f.expired_at is None and f.reference_time is None


def test_fact_valid_on():
    f = _fact()
    assert f.valid_on(datetime(2026, 3, 2, tzinfo=TZ))
    assert not f.valid_on(datetime(2026, 2, 28, tzinfo=TZ))
    assert not f.valid_on(datetime(2026, 3, 5, 10, tzinfo=TZ))  # 上界开区间


def test_fact_expired_not_valid():
    f = _fact(expired_at=datetime(2026, 3, 3, tzinfo=TZ))
    assert not f.valid_on(datetime(2026, 3, 4, tzinfo=TZ))


def test_open_interval_valid_after():
    f = _fact(invalid_at=None)
    assert f.valid_on(datetime(2026, 3, 20, tzinfo=TZ))


def test_occupancy_event_anchor_required():
    # 唯一实体锚是必填字段：缺失即 Pydantic 校验失败；空串则由业务层拒判（见 abstain）
    with pytest.raises(ValidationError):
        OccupancyEvent(
            event_type=EventType.ADMIT, source_kind=SourceKind.HIS_EVENT,
            source_file="a", row_no=1, field="x",
        )


def test_correction_fields():
    c = Correction(
        encounter_no="E1", fee_item_code="F1", fee_item_name="床位费",
        period_start=date(2026, 3, 1), period_end=date(2026, 3, 5),
        billed_days=6, restored_days=5, diff_days=1, basis_refs=[{"source_file": "a", "row_no": 2, "field": "计费天数"}],
        batch_id="b1",
    )
    assert c.diff_days == 1 and len(c.basis_refs) == 1


def test_adjudication_defaults():
    a = Adjudication(row_id="r1")
    assert a.state == "detected" and not a.signed


def test_fact_conflict_keeps_both():
    a = _fact(fact_id="a")
    b = _fact(fact_id="b", expired_at=datetime(2026, 3, 4, tzinfo=TZ))
    c = FactConflict(
        encounter_no="ENC-1", fact_a=a, fact_b=b,
        overlap_start=datetime(2026, 3, 2, tzinfo=TZ),
        overlap_end=datetime(2026, 3, 4, tzinfo=TZ),
        difference="出院时刻不一致",
    )
    assert c.fact_a.fact_id == "a" and c.fact_b.fact_id == "b"
    assert not c.resolved
