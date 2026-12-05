"""task 30：按时点检索与增量并入（新批次不重算历史批次结论）。

断言 FactStore.query_facts 是纯过滤（valid_at ≤ on < invalid_at 且未失效），
连续两批运行后第一批结论与产物 sha256 不变，四窗口留档可复现任意历史时点。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from inpatient_bed_day.facts.store import FactStore
from inpatient_bed_day.models import EventType, Fact, SourceKind

TZ = timezone(timedelta(hours=8))


def f(fid, valid_day, invalid_day=None, expired_day=None, ref_day=None, enc="ENC-Q1", batch="b1"):
    return Fact(
        fact_id=fid, encounter_no=enc, event_type=EventType.ADMIT,
        valid_at=datetime(2026, 3, valid_day, 8, tzinfo=TZ),
        invalid_at=datetime(2026, 3, invalid_day, 8, tzinfo=TZ) if invalid_day else None,
        expired_at=datetime(2026, 3, expired_day, 0, tzinfo=TZ) if expired_day else None,
        reference_time=datetime(2026, 3, ref_day, 0, tzinfo=TZ) if ref_day else None,
        ward_code="W1", bed_no="B01", source_kind=SourceKind.HIS_EVENT,
        source_file="his.xlsx", row_no=int(fid[1:]), field="入科", batch_id=batch,
    )


def at(day, hour=12):
    return datetime(2026, 3, day, hour, tzinfo=TZ)


def digest(store: FactStore, batch: str) -> str:
    """第一批结论产物的规范化 sha256（字段排序后序列化）。"""
    payload = [x.model_dump(mode="json") for x in store.facts_for_batch(batch)]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def test_query_facts_is_pure_filter():
    """同一住院在窗口内取到事实，窗口外取不到，返回对象均为 Fact。"""
    store = FactStore()
    store.upsert_facts([f("F1", 1, 5)])
    inside = store.query_facts("ENC-Q1", at(2))
    outside = store.query_facts("ENC-Q1", at(6))
    assert len(inside) == 1 and isinstance(inside[0], Fact)
    assert inside[0].fact_id == "F1" and outside == []
    store.close()


def test_valid_at_inclusive_and_invalid_at_exclusive():
    """含开不含闭：valid_at 当刻有效，invalid_at 当刻失效。"""
    store = FactStore()
    store.upsert_facts([f("F1", 1, 5)])
    assert len(store.query_facts("ENC-Q1", datetime(2026, 3, 1, 8, tzinfo=TZ))) == 1
    assert store.query_facts("ENC-Q1", datetime(2026, 3, 5, 8, tzinfo=TZ)) == []
    store.close()


def test_four_windows_reproduce_versions():
    """四窗口留档：valid_at / invalid_at / expired_at / reference_time 各自可查。"""
    store = FactStore()
    old = f("F1", 1, 8, expired_day=4, ref_day=2)
    new = f("F2", 4, 8, ref_day=5)
    store.upsert_facts([old, new])
    assert {x.fact_id for x in store.query_facts("ENC-Q1", at(3))} == {"F1"}
    assert {x.fact_id for x in store.query_facts("ENC-Q1", at(6))} == {"F2"}
    assert len(store.facts_for_batch("b1")) == 2  # 旧版仍在库
    store.close()


def test_same_encounter_different_billing_days():
    """同一住院不同出账日取到不同事实集，逐例断言 ID。"""
    store = FactStore()
    store.upsert_facts([
        f("F1", 1, 8, expired_day=3, ref_day=1),
        f("F2", 3, 8, ref_day=4),
    ])
    day_before = {x.fact_id for x in store.query_facts("ENC-Q1", at(2))}
    day_after = {x.fact_id for x in store.query_facts("ENC-Q1", at(4))}
    assert day_before == {"F1"}
    assert day_after == {"F2"}
    store.close()


def test_two_batches_first_sha256_unchanged():
    """连续两批运行后第一批结论产物 sha256 不变（回归断言）。"""
    store = FactStore()
    store.upsert_facts([f("F1", 1, 5), f("F2", 2, 6)])
    before = digest(store, "b1")
    before_rows = [x.model_dump(mode="json") for x in store.query_facts("ENC-Q1", at(3))]
    store.upsert_facts([f("F3", 6, 9, enc="ENC-Q2", batch="b2")])
    after = digest(store, "b1")
    after_rows = [x.model_dump(mode="json") for x in store.query_facts("ENC-Q1", at(3))]
    assert before == after
    assert before_rows == after_rows
    assert len(before) == 64
    store.close()


def test_new_batch_does_not_recompute_history():
    """新批次只写本批：历史批次的结论与事实条数不变。"""
    store = FactStore()
    store.upsert_facts([f("F1", 1, 5)])
    before = store.query_facts("ENC-Q1", at(2))
    store.upsert_facts([f("F9", 1, 5, enc="ENC-Q9", batch="b2")])
    after = store.query_facts("ENC-Q1", at(2))
    assert before == after
    assert len(store.facts_for_batch("b1")) == 1
    assert len(store.facts_for_batch("b2")) == 1
    store.close()


def test_order_independence_of_write_and_query():
    """先写后查与先查后写得到同一结果（顺序无关性）。"""
    store_a = FactStore()
    store_a.upsert_facts([f("F1", 1, 5)])
    result_a = [x.model_dump(mode="json") for x in store_a.query_facts("ENC-Q1", at(2))]

    store_b = FactStore()
    assert store_b.query_facts("ENC-Q1", at(2)) == []
    store_b.upsert_facts([f("F1", 1, 5)])
    result_b = [x.model_dump(mode="json") for x in store_b.query_facts("ENC-Q1", at(2))]
    assert result_a == result_b
    store_a.close()
    store_b.close()


def test_expired_fact_excluded_from_point_query():
    """旧事实标 expired_at 后按时点检索被排除，但仍留在库中。"""
    store = FactStore()
    store.upsert_facts([
        f("F1", 1, 5, expired_day=4),
        f("F2", 3, 5),
    ])
    assert {x.fact_id for x in store.query_facts("ENC-Q1", at(3))} == {"F1", "F2"}
    assert {x.fact_id for x in store.query_facts("ENC-Q1", at(4))} == {"F2"}
    assert len(store.facts_for_batch("b1")) == 2
    store.close()


def test_clear_new_batch_preserves_history():
    """清本批（重跑幂等）不影响历史批次。"""
    store = FactStore()
    store.upsert_facts([f("F1", 1, 5), f("F9", 1, 5, enc="ENC-Q9", batch="b2")])
    store.clear_batch("b2")
    assert store.facts_for_batch("b2") == []
    assert len(store.facts_for_batch("b1")) == 1
    assert len(store.query_facts("ENC-Q1", at(2))) == 1
    store.close()


def test_query_order_deterministic_by_valid_at_and_row():
    """纯过滤结果按 valid_at + row_no 稳定排序，不因写入顺序变化。"""
    store = FactStore()
    store.upsert_facts([
        f("F3", 3, 8, enc="ENC-Q1"),
        f("F1", 1, 8, enc="ENC-Q1"),
        f("F2", 2, 8, enc="ENC-Q1"),
    ])
    ids = [x.fact_id for x in store.query_facts("ENC-Q1", at(4))]
    assert ids == ["F1", "F2", "F3"]
    store.close()


def test_open_fact_invalid_at_none_visible():
    """开口事实 invalid_at 为 None 时，在任意晚于 valid_at 的时点都有效。"""
    store = FactStore()
    store.upsert_facts([f("F1", 1)])
    assert len(store.query_facts("ENC-Q1", at(20))) == 1
    store.close()
