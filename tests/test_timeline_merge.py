"""task 23：重叠与相邻区间归并（重叠只计一次 / 乱序到达 / 部分重叠）。

逐条断言并集边界、计天数与出处保留；乱序输入与有序输入的归并结果必须逐字段相等。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from inpatient_bed_day.facts.timeline import Interval, merge_intervals

TZ = timezone(timedelta(hours=8))


def iv(h1: int, h2: int, src="his.xlsx", row=1, field="入科", day=1, kind="occupancy") -> Interval:
    return Interval(
        start=datetime(2026, 3, day, h1, tzinfo=TZ),
        end=datetime(2026, 3, day, h2, tzinfo=TZ),
        source_file=src, row_no=row, field=field, kind=kind,
    )


def test_partial_overlap_merged_once():
    """部分重叠 [1,5)+[3,7) → [1,7)，重叠的 2 小时只计一次。"""
    got = merge_intervals([iv(1, 5), iv(3, 7)])
    assert len(got) == 1
    assert got[0].start == iv(1, 5).start
    assert got[0].end == iv(3, 7).end
    assert got[0].days == 6 / 24


def test_full_containment_keeps_outer_boundaries():
    """完全包含 [1,10)+[3,5) → [1,10)，内层不额外计天。"""
    got = merge_intervals([iv(1, 10), iv(3, 5)])
    assert len(got) == 1
    assert got[0].start.hour == 1 and got[0].end.hour == 10
    assert got[0].days == 9 / 24


def test_adjacent_endpoints_merge_into_one():
    """相邻（端点相接）[1,3)+[3,5) 合并为 [1,5)，避免日界重复计天。"""
    got = merge_intervals([iv(1, 3), iv(3, 5)])
    assert len(got) == 1
    assert got[0].start.hour == 1 and got[0].end.hour == 5
    assert got[0].days == 4 / 24


def test_disjoint_intervals_stay_separate():
    """不相交 [1,3)+[5,7) 保持两段，不误并。"""
    got = merge_intervals([iv(1, 3), iv(5, 7)])
    assert len(got) == 2
    assert [i.start.hour for i in got] == [1, 5]
    assert [i.end.hour for i in got] == [3, 7]


def test_out_of_order_input_equals_ordered_input():
    """乱序到达与按 start 排序后的归并结果逐字段相等（顺序无关性）。"""
    ordered = [iv(1, 4, row=1), iv(3, 6, row=2), iv(8, 10, row=3), iv(9, 12, row=4)]
    shuffled = [ordered[3], ordered[1], ordered[0], ordered[2]]
    got_ordered = merge_intervals(ordered)
    got_shuffled = merge_intervals(shuffled)
    assert got_shuffled == got_ordered
    assert len(got_shuffled) == 2
    assert [(i.start.hour, i.end.hour) for i in got_shuffled] == [(1, 6), (8, 12)]


def test_reverse_order_input_equals_ordered_input():
    """完全逆序输入同样得到一致结果。"""
    ordered = [iv(1, 5), iv(4, 7), iv(10, 13)]
    assert merge_intervals(list(reversed(ordered))) == merge_intervals(ordered)


def test_zero_length_interval_dropped():
    """异常：零长度区间被过滤，不出现在归并结果中。"""
    got = merge_intervals([iv(1, 5), iv(3, 3)])
    assert len(got) == 1
    assert got[0].start.hour == 1 and got[0].end.hour == 5
    assert merge_intervals([iv(3, 3)]) == []


def test_negative_length_interval_dropped():
    """异常：负长度（脏数据）被过滤，不产生负天数。"""
    got = merge_intervals([iv(5, 1), iv(2, 4)])
    assert len(got) == 1
    assert all(i.days >= 0 for i in got)
    assert merge_intervals([iv(9, 2)]) == []


def test_different_sources_overlap_keeps_both_provenance():
    """来源不同（HIS vs 护理登记）重叠时 source_file / field 串接保留双方出处。"""
    got = merge_intervals([
        iv(1, 5, src="his.xlsx", row=3, field="HIS入科"),
        iv(3, 7, src="nurse.xlsx", row=9, field="护理登记"),
    ])
    assert len(got) == 1
    assert "his.xlsx" in got[0].source_file and "nurse.xlsx" in got[0].source_file
    assert "HIS入科" in got[0].field and "护理登记" in got[0].field
    assert got[0].start.hour == 1 and got[0].end.hour == 7


def test_chain_of_three_overlaps_collapses_to_one():
    """链式重叠 [1,4)+[3,6)+[5,8) 折叠为 [1,8)。"""
    got = merge_intervals([iv(1, 4), iv(3, 6), iv(5, 8)])
    assert len(got) == 1
    assert (got[0].start.hour, got[0].end.hour) == (1, 8)
    assert got[0].days == 7 / 24


def test_overlap_counted_only_once():
    """重叠只计一次：归并后总天数小于原始各段天数之和。"""
    raw = [iv(1, 5), iv(3, 7)]
    merged = merge_intervals(raw)
    assert sum(i.days for i in merged) < sum(i.days for i in raw)
    assert sum(i.days for i in merged) == 6 / 24


def test_merge_preserves_kind_of_first_interval():
    """归并保留区间种类（外出/占床不混并时各自独立）。"""
    occ = iv(1, 7, kind="occupancy")
    leave = iv(3, 5, kind="leave")
    got = merge_intervals([occ, leave])
    assert len(got) == 1
    assert got[0].kind == "occupancy"
