"""规模压力集生成器（task 31）。

按现场量级造 30 名住院 × 每人 10—20 条事件，混入住院、转科、换床、
外出/归返、借用床与出院，并给出对应的费用明细行。生成器固定随机种子，
输出可复现；只做压力与鲁棒性用途，不参与通过判定。
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone

from inpatient_bed_day.models import EventType, FeeLine, OccupancyEvent, SourceKind

BATCH_TZ = timezone(timedelta(hours=8), name="+08:00")


def generate_stress_events(
    n_encounters: int = 30,
    min_events: int = 10,
    max_events: int = 20,
    seed: int = 20261119,
) -> tuple[list[OccupancyEvent], list[FeeLine]]:
    """返回 ``(事件列表, 费用明细列表)``，事件总数不少于 n_encounters × min_events。"""
    rng = random.Random(seed)
    events: list[OccupancyEvent] = []
    fee_lines: list[FeeLine] = []

    for idx in range(n_encounters):
        encounter = f"STR-{idx + 1:03d}"
        total = rng.randint(min_events, max_events)
        base = datetime(2026, 6, 1, 8, 0, tzinfo=BATCH_TZ) + timedelta(days=idx % 7)
        row = 1

        def add(event_type: EventType, offset_hours: int, ward: str, bed: str, end=None) -> None:
            nonlocal row
            events.append(
                OccupancyEvent(
                    encounter_no=encounter,
                    event_type=event_type,
                    occurred_at=base + timedelta(hours=offset_hours),
                    occurred_at_end=(base + timedelta(hours=offset_hours + 2)) if end else None,
                    ward_code=ward,
                    bed_no=bed,
                    source_kind=(
                        SourceKind.LEAVE_REGISTRY
                        if event_type in (EventType.LEAVE_START, EventType.LEAVE_RETURN, EventType.BORROW_BED)
                        else SourceKind.HIS_EVENT
                    ),
                    source_file="stress-registry.xlsx",
                    row_no=row,
                    field="发生时点",
                )
            )
            row += 1

        add(EventType.ADMIT, 0, "W01", "B001")
        # 中间事件：转科 / 换床 / 外出 / 归返 / 借用床交替出现，覆盖全部边界语义。
        for j in range(total - 2):
            offset = 2 * (j + 1)
            ward = f"W{(idx + j) % 5 + 1:02d}"
            bed = f"B{(idx + j) % 9 + 1:03d}"
            kind = j % 5
            if idx % 3 == 0:
                # 三分之一的纯净住院只换床、不涉未确认口径，用于产出可核算的差异行
                add(EventType.BED_CHANGE, offset, "W01", bed)
                continue
            if kind == 0:
                add(EventType.TRANSFER, offset, ward, bed)
            elif kind == 1:
                add(EventType.BED_CHANGE, offset, "W01", bed)
            elif kind == 2:
                add(EventType.LEAVE_START, offset, "W01", "B001")
            elif kind == 3:
                add(EventType.LEAVE_RETURN, offset, "W01", "B001")
            else:
                add(EventType.BORROW_BED, offset, ward, bed, end=True)
        # 出院一定晚于所有中间事件，保证不产生负天数脏数据。
        add(EventType.DISCHARGE, 2 * total + 2, "W01", "B001")

        fee_lines.append(
            FeeLine(
                encounter_no=encounter,
                fee_item_code="FI-BED",
                fee_item_name="床位费",
                period_start=base.date(),
                period_end=(base + timedelta(days=3)).date(),
                billed_days=float(rng.choice([3, 4, 5])),  # 一部分高于还原天数，形成差异行
                fee_date=base.date(),
                source_file="stress-fee.csv",
                row_no=idx + 1,
            )
        )
    return events, fee_lines


__all__ = ["BATCH_TZ", "generate_stress_events"]
