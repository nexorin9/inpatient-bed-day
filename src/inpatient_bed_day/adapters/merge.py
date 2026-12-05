"""多来源合并去重与来源一致性断言（task 7/20）。

权威层级：HIS 事件流 = 权威时间源；护理登记 = 补充证据源；费用明细 = 被核对对象。
归并键 ``encounter_no + event_type + occurred_at``：

* 同一事实在多来源出现 → 保留一条主事件，出处（file / row / field）全部保留在审计里；
* 同一键但内容不一致（如护理登记写了一个 HIS 没有的病区码）→ **不合并**，
  并列保留并标冲突；三形态一致性测试要求这种情形报「来源不一致」而不是取并集。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from ..ingest_xlsx import IngestError
from ..models import OccupancyEvent
from .base import ADAPTER_SOURCE_CONFLICT, event_fingerprint, event_key, sort_events


@dataclass
class MergeResult:
    events: list[OccupancyEvent] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    duplicates: list[dict] = field(default_factory=list)
    summary: dict = field(default_factory=dict)


def _content_signature(event: OccupancyEvent) -> str:
    """除出处外的内容指纹：同键同内容才允许合并。"""
    payload = {
        "encounter_no": event.encounter_no,
        "event_type": event.event_type.value,
        "occurred_at": event.occurred_at.isoformat() if event.occurred_at else None,
        "occurred_at_end": event.occurred_at_end.isoformat() if event.occurred_at_end else None,
        "ward_code": event.ward_code,
        "bed_no": event.bed_no,
        # source_kind 天然随来源不同而不同，不参与内容一致性判定。
        "remark": event.remark,
        "relative_time_expr": event.relative_time_expr,
        "parse_status": event.parse_status,
    }
    import json

    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def merge_events(
    sources: list[tuple[str, Iterable[OccupancyEvent]]],
) -> MergeResult:
    """按权威层级归并多来源事件；冲突并列保留，出处全部留存。

    ``sources`` 顺序即优先级，通常传
    ``[("his_event", ...), ("leave_registry", ...), ("fee_detail", ...)]``。
    """
    result = MergeResult()
    by_key: dict[tuple[str, str, str], list[tuple[str, OccupancyEvent]]] = {}
    for label, events in sources:
        for event in events:
            by_key.setdefault(event_key(event), []).append((label, event))

    for key, entries in by_key.items():
        signatures = {_content_signature(e) for _, e in entries}
        provenance = [
            {"source_kind": label, "source_file": e.source_file, "row_no": e.row_no, "field": e.field}
            for label, e in entries
        ]
        if len(signatures) == 1:
            primary = entries[0][1]
            merged = primary.model_copy(deep=True)
            merged.remark = (merged.remark or "") + "【出处合并】" + ";".join(
                f"{p['source_file']}#{p['row_no']}:{p['field']}" for p in provenance
            )
            result.events.append(merged)
            result.duplicates.append({"key": key, "provenance": provenance})
        else:
            # 内容冲突：不合并、不取并集，并列保留全部版本交裁定。
            for label, event in entries:
                conflict_event = event.model_copy(deep=True)
                conflict_event.remark = (conflict_event.remark or "") + f"【来源不一致:{label}】"
                result.events.append(conflict_event)
            result.conflicts.append(
                {
                    "key": key,
                    "差异": "来源不一致：同一住院号+事件类型+发生时刻，但病区/床号/备注等字段不一致，并列保留交裁定",
                    "provenance": provenance,
                }
            )

    result.events = sort_events(result.events)
    result.summary = {
        "sources": [label for label, _ in sources],
        "merged_events": len(result.events),
        "duplicate_groups": len(result.duplicates),
        "conflict_groups": len(result.conflicts),
        "status": "CONFLICT" if result.conflicts else "OK",
    }
    return result


def assert_sources_consistent(
    *event_lists: Iterable[OccupancyEvent], labels: tuple[str, ...] = ()
) -> dict:
    """三形态一致性断言：指纹集合必须完全相等，否则报「来源不一致」。

    返回逐字段指纹集合（供测试断言出处指向同一原始行）。
    """
    names = labels or tuple(f"来源{i + 1}" for i in range(len(event_lists)))
    sets = [set(event_fingerprint(e) for e in events) for events in event_lists]
    for i in range(1, len(sets)):
        if sets[0] != sets[i]:
            only_a = sets[0] - sets[i]
            only_b = sets[i] - sets[0]
            raise IngestError(
                ADAPTER_SOURCE_CONFLICT,
                f"来源不一致：{names[0]} 与 {names[i]} 的事件集合不等"
                f"（仅 {names[0]} 有 {len(only_a)} 条，仅 {names[i]} 有 {len(only_b)} 条）",
                "逐条核对 source_file / row_no / field，不得取并集掩盖差异",
            )
    return {"labels": list(names), "fingerprints": sets[0], "count": len(sets[0])}


__all__ = ["MergeResult", "assert_sources_consistent", "merge_events"]
