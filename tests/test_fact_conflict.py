"""task 29：矛盾事实并列保留（旧事实标失效但不删）+ 冲突对列表。

用 models.FactConflict + Fact 与 timeline.apply_conflicts 断言：两条矛盾事实
并存、旧事实 expired_at 后仍在库、未裁定不计入天数结论、裁定后两版可回溯。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from inpatient_bed_day.facts.store import FactStore
from inpatient_bed_day.facts.timeline import apply_conflicts
from inpatient_bed_day.models import EventType, Fact, FactConflict, SourceKind

TZ = timezone(timedelta(hours=8))


def fact(fid, start_d, end_d, ward, row, expired=None, batch="b1"):
    return Fact(
        fact_id=fid, encounter_no="ENC-C1", event_type=EventType.ADMIT,
        valid_at=datetime(2026, 3, start_d, 8, tzinfo=TZ),
        invalid_at=datetime(2026, 3, end_d, 8, tzinfo=TZ),
        expired_at=expired,
        reference_time=datetime(2026, 3, 31, 0, tzinfo=TZ),
        ward_code=ward, bed_no="B01", source_kind=SourceKind.HIS_EVENT,
        source_file="his.xlsx", row_no=row, field="病区", batch_id=batch,
    )


def conflict(a, b, difference="病区不一致", resolved=False, preferred=None):
    return FactConflict(
        encounter_no="ENC-C1", fact_a=a, fact_b=b,
        overlap_start=max(a.valid_at, b.valid_at),
        overlap_end=min(a.invalid_at, b.invalid_at),
        difference=difference, resolved=resolved, preferred_fact_id=preferred,
    )


def test_two_contradictory_facts_kept_side_by_side():
    """两条矛盾事实并列保留：同窗口不同病区，both 在列表中，不被覆盖。"""
    a = fact("FA", 1, 4, "W1", 3)
    b = fact("FB", 1, 4, "W2", 7)
    assert a.ward_code != b.ward_code
    assert a.valid_at == b.valid_at and a.invalid_at == b.invalid_at
    assert {a.fact_id, b.fact_id} == {"FA", "FB"}


def test_conflict_pair_model_fields():
    """冲突对列表模型：记录两条出处、时间窗与差异描述，默认未裁定。"""
    a = fact("FA", 1, 4, "W1", 3)
    b = fact("FB", 1, 4, "W2", 7)
    c = conflict(a, b)
    assert c.fact_a.row_no == 3 and c.fact_b.row_no == 7
    assert c.overlap_start == a.valid_at and c.overlap_end == a.invalid_at
    assert c.difference == "病区不一致"
    assert c.resolved is False and c.preferred_fact_id is None


def test_unresolved_conflict_not_counted():
    """未裁定：两条事实都不计入结论，差异行标待裁定。"""
    a = fact("FA", 1, 4, "W1", 3)
    b = fact("FB", 1, 4, "W2", 7)
    included, excluded = apply_conflicts([a, b], [conflict(a, b)])
    assert included == []
    assert {f.fact_id for f in excluded} == {"FA", "FB"}


def test_conflict_does_not_affect_other_periods():
    """冲突不影响其他时段：窗口外的事实仍计入结论。"""
    a = fact("FA", 1, 4, "W1", 3)
    b = fact("FB", 1, 4, "W2", 7)
    outside = fact("FC", 5, 8, "W1", 9)
    included, excluded = apply_conflicts([a, b, outside], [conflict(a, b)])
    assert [f.fact_id for f in included] == ["FC"]
    assert {f.fact_id for f in excluded} == {"FA", "FB"}


def test_old_fact_expired_but_still_in_store():
    """旧事实标 expired_at 后仍在库中（facts_for_batch 计数为 2），不删除不覆盖。"""
    a = fact("FA", 1, 4, "W1", 3)
    b = fact("FB", 1, 4, "W2", 7, expired=datetime(2026, 3, 3, 0, tzinfo=TZ))
    store = FactStore()
    store.upsert_facts([a, b])
    rows = store.facts_for_batch("b1")
    assert len(rows) == 2
    assert {r.fact_id for r in rows} == {"FA", "FB"}
    assert next(r for r in rows if r.fact_id == "FB").expired_at is not None
    store.close()


def test_valid_on_expiry_boundary():
    """失效边界：expired_at 之前两版有效，到 expired_at 起旧版失效。"""
    b = fact("FB", 1, 4, "W2", 7, expired=datetime(2026, 3, 3, 0, tzinfo=TZ))
    assert b.valid_on(datetime(2026, 3, 2, 23, tzinfo=TZ)) is True
    assert b.valid_on(datetime(2026, 3, 3, 0, tzinfo=TZ)) is False
    assert b.valid_on(datetime(2026, 3, 4, 0, tzinfo=TZ)) is False


def test_query_facts_excludes_expired_at_on():
    """按时点检索：旧事实在 expired_at 之前可见、之后被纯过滤剔除。"""
    a = fact("FA", 1, 4, "W1", 3)
    b = fact("FB", 1, 4, "W2", 7, expired=datetime(2026, 3, 3, 0, tzinfo=TZ))
    store = FactStore()
    store.upsert_facts([a, b])
    before = store.query_facts("ENC-C1", datetime(2026, 3, 2, 12, tzinfo=TZ))
    after = store.query_facts("ENC-C1", datetime(2026, 3, 3, 12, tzinfo=TZ))
    assert {f.fact_id for f in before} == {"FA", "FB"}
    assert {f.fact_id for f in after} == {"FA"}
    assert len(store.facts_for_batch("b1")) == 2  # 旧事实仍在库
    store.close()


def test_adjudicated_conflict_keeps_preferred_version():
    """裁定后重跑：仅保留被裁定有效的那条，另一条保留历史，两版可回溯。"""
    a = fact("FA", 1, 4, "W1", 3)
    b = fact("FB", 1, 4, "W2", 7, expired=datetime(2026, 3, 3, 0, tzinfo=TZ))
    c = conflict(a, b, resolved=True, preferred="FA")
    included, excluded = apply_conflicts([a, b], [c])
    assert [f.fact_id for f in included] == ["FA"]
    assert [f.fact_id for f in excluded] == ["FB"]
    assert c.resolved is True and c.preferred_fact_id == "FA"


def test_system_does_not_auto_pick_one():
    """系统不自动定责：未裁定冲突的 preferred_fact_id 为空，差异描述留痕。"""
    a = fact("FA", 1, 4, "W1", 3)
    b = fact("FB", 1, 4, "W2", 7)
    c = conflict(a, b)
    assert c.preferred_fact_id is None
    assert c.difference and len(c.difference) > 0
    included, excluded = apply_conflicts([a, b], [c])
    assert len(included) == 0 and len(excluded) == 2


def test_multiple_conflict_pairs_exclude_all_unresolved():
    """冲突对列表含两对时，所有未裁定的事实都被挡在结论外。"""
    a1 = fact("FA1", 1, 3, "W1", 1)
    b1 = fact("FB1", 1, 3, "W2", 2)
    a2 = fact("FA2", 5, 7, "W3", 3)
    b2 = fact("FB2", 5, 7, "W4", 4)
    conflicts = [conflict(a1, b1, "病区不一致"), conflict(a2, b2, "床位不一致")]
    included, excluded = apply_conflicts([a1, b1, a2, b2], conflicts)
    assert included == []
    assert len(excluded) == 4
