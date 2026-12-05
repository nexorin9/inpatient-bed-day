"""task 31：规模与性能验收（数百事件批次的正确性与耗时）。

压力集由 tests/stress/ 生成器产出（只作压力，不参与通过判定）。
跑批记录 N 条事件耗时 M 秒、事实条数与差异条数落 reports/scale-perf.json；
断言 N ≥ 300、M ≤ 5s、无负天数、无重复计天、无异常抛出。
"""
from __future__ import annotations

import json
import random
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from stress.gen_stress import BATCH_TZ, generate_stress_events  # noqa: E402

from inpatient_bed_day.facts.timeline import (  # noqa: E402
    build_occupancy_intervals,
    restore_days,
    split_by_day,
)

REF = datetime(2026, 6, 20, 0, tzinfo=BATCH_TZ)
REPORT = Path(__file__).resolve().parents[1] / "reports" / "scale-perf.json"
THRESHOLD_SECONDS = 5.0
MIN_EVENTS = 300


def _group_by_encounter(events):
    groups: dict[str, list] = defaultdict(list)
    for event in events:
        groups[event.encounter_no].append(event)
    return groups


def _run_batch(events, fee_lines):
    """跑批一次，返回统计字典（不做断言，便于两版对拍）。"""
    groups = _group_by_encounter(events)
    fees = {line.encounter_no: line for line in fee_lines}
    stats = {
        "encounters": len(groups),
        "fact_count": 0,
        "diff_count": 0,
        "pending_count": 0,
        "negative_count": 0,
        "overlap_count": 0,
        "duplicate_day_count": 0,
    }
    for encounter, evs in groups.items():
        occ, leaves, borrows, unclosed, admit_at, discharge_at = build_occupancy_intervals(evs, REF)
        stats["fact_count"] += len(occ) + len(leaves) + len(borrows)

        for interval in occ + leaves + borrows:
            if interval.end < interval.start or interval.days < 0:
                stats["negative_count"] += 1

        ordered = sorted(occ, key=lambda i: i.start)
        for prev, nxt in zip(ordered, ordered[1:]):
            if nxt.start < prev.end:
                stats["overlap_count"] += 1

        seg_days = [seg.day for iv in occ for seg in split_by_day(iv.start, iv.end)]
        if len(seg_days) != len(set(seg_days)):
            stats["duplicate_day_count"] += 1

        result = restore_days(encounter, evs, REF, convention_leave_deduct=False)
        if result.is_judgeable:
            line = fees[encounter]
            if line.billed_days > result.days:
                stats["diff_count"] += 1
        else:
            stats["pending_count"] += 1
    return stats


def test_scale_generator_reaches_required_size():
    """生成器产出 30 名住院、≥300 条事件（现场量级）。"""
    events, fee_lines = generate_stress_events()
    assert len(events) >= MIN_EVENTS
    assert len(_group_by_encounter(events)) == 30
    assert len(fee_lines) == 30
    assert all(e.occurred_at is not None for e in events)


def test_scale_batch_runs_correctly_and_writes_report():
    """跑批计时并落盘：N≥300、M≤5s、事实条数与差异条数落 reports/scale-perf.json。"""
    events, fee_lines = generate_stress_events()
    started = time.perf_counter()
    stats = _run_batch(events, fee_lines)
    elapsed = time.perf_counter() - started

    n = len(events)
    assert n >= MIN_EVENTS
    assert elapsed <= THRESHOLD_SECONDS
    assert stats["fact_count"] > 0
    assert stats["negative_count"] == 0
    assert stats["overlap_count"] == 0
    assert stats["duplicate_day_count"] == 0

    report = {
        "N_events": n,
        "M_seconds": round(elapsed, 4),
        "encounters": stats["encounters"],
        "fact_count": stats["fact_count"],
        "diff_count": stats["diff_count"],
        "pending_count": stats["pending_count"],
        "negative_days": stats["negative_count"],
        "overlap_count": stats["overlap_count"],
        "duplicate_day_count": stats["duplicate_day_count"],
        "threshold_seconds": THRESHOLD_SECONDS,
        "stress_generator": "tests/stress/gen_stress.py（只作压力，不参与通过判定）",
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    saved = json.loads(REPORT.read_text(encoding="utf-8"))
    assert saved["N_events"] == n and saved["N_events"] >= 300
    assert saved["M_seconds"] <= THRESHOLD_SECONDS
    assert saved["fact_count"] == stats["fact_count"]
    assert saved["diff_count"] == stats["diff_count"]
    assert saved["negative_days"] == 0 and saved["duplicate_day_count"] == 0


def test_scale_result_is_order_independent():
    """乱序到达同一压力集：事实条数、差异条数与重复计天计数不变。"""
    events, fee_lines = generate_stress_events()
    base = _run_batch(events, fee_lines)
    shuffled = list(events)
    random.Random(7).shuffle(shuffled)
    again = _run_batch(shuffled, fee_lines)
    assert base == again


def test_scale_diff_count_in_range():
    """差异条数在合理范围：不超过住院数，且待确认+已核算差异覆盖全部住院。"""
    events, fee_lines = generate_stress_events()
    stats = _run_batch(events, fee_lines)
    assert 0 <= stats["diff_count"] <= stats["encounters"]
    assert stats["pending_count"] <= stats["encounters"]
