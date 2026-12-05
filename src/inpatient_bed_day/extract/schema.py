"""抽取任务路由表与固定 schema 绑定（task 33）。

五类护理自由文本各绑定一套固定 Pydantic schema，版本号随调用记入审计。
结构化校验失败即拒：该文本段进 unparsed 并记失败原因，**不从其他字段推断缺失值**。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Literal, Type

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..models import EventType, SourceKind
from .confidence import CONFIDENCE_THRESHOLD

__all__ = [
    "CONFIDENCE_THRESHOLD",
    "SCHEMA_VERSION",
    "ExtractTask",
    "OccupancyEventDraft",
    "OutgoingRegistryDraft",
    "LeaveNoteDraft",
    "BorrowBedDraft",
    "BedChangeRemarkDraft",
    "ObserveToFormalDraft",
    "TaskSpec",
    "TASK_ROUTES",
    "SchemaValidationError",
    "get_task_spec",
    "validate_extraction",
]


#: schema 版本随调用写进审计（口径/schema 变更可追溯）
SCHEMA_VERSION = "extract-draft-v1"



class ExtractTask(str, Enum):
    """五类抽取任务：路由键。"""

    OUTGOING_REGISTRY = "outgoing_registry"
    LEAVE_NOTE = "leave_note"
    BORROW_BED = "borrow_bed"
    BED_CHANGE_REMARK = "bed_change_remark"
    OBSERVE_TO_FORMAL = "observe_to_formal"


class OccupancyEventDraft(BaseModel):
    """模型产出的候选事件草稿（spec.md §5 固定九字段）。

    ``extra="forbid"``：多字段即校验失败，不做字段级猜测修补；
    四个可选字段缺失即置空（明确「没有出处」），不是从别处推断出来。
    """

    model_config = ConfigDict(extra="forbid")

    source_kind: SourceKind
    event_type: EventType
    occurred_at_start: datetime | None = None
    occurred_at_end: datetime | None = None
    relative_time_expr: str | None = None
    ward_code: str | None = None
    bed_no: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    evidence_span: str = Field(min_length=1)

    @field_validator("confidence", mode="before")
    @classmethod
    def _strict_confidence(cls, value: object) -> object:
        # 类型不符（字符串 / bool）直接拒，不做数字字符串强转
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("confidence 必须是 0~1 的数字")
        return value

    @field_validator("evidence_span", mode="before")
    @classmethod
    def _strict_span(cls, value: object) -> object:
        if not isinstance(value, str):
            raise ValueError("evidence_span 必须是原文字符串")
        return value


class OutgoingRegistryDraft(OccupancyEventDraft):
    """外出登记：只产出「外出开始」一类事件。"""

    event_type: Literal[EventType.LEAVE_START]


class LeaveNoteDraft(OccupancyEventDraft):
    """请假说明：外出与归返都可能。"""

    event_type: Literal[EventType.LEAVE_START, EventType.LEAVE_RETURN]


class BorrowBedDraft(OccupancyEventDraft):
    """借用床登记。"""

    event_type: Literal[EventType.BORROW_BED]


class BedChangeRemarkDraft(OccupancyEventDraft):
    """床位变更备注（换床）。"""

    event_type: Literal[EventType.BED_CHANGE]


class ObserveToFormalDraft(OccupancyEventDraft):
    """观察床转正式床备注。"""

    event_type: Literal[EventType.BED_CHANGE]


@dataclass(frozen=True)
class TaskSpec:
    """一个任务的固定绑定：schema + 版本 + 给模型的输出约束提示。"""

    key: ExtractTask
    name: str
    schema: Type[OccupancyEventDraft]
    schema_version: str
    output_hint: str


def _spec(
    key: ExtractTask,
    name: str,
    schema: Type[OccupancyEventDraft],
    allowed: str,
) -> TaskSpec:
    return TaskSpec(
        key=key,
        name=name,
        schema=schema,
        schema_version=SCHEMA_VERSION,
        output_hint=(
            f"只输出 JSON 对象，字段严格为：source_kind, event_type, occurred_at_start, "
            f"occurred_at_end, relative_time_expr, ward_code, bed_no, confidence, evidence_span。"
            f"event_type 只允许 {allowed}；evidence_span 必须逐字引用原文片段；"
            "没有出处的字段置 null，禁止猜测日期。"
        ),
    )


#: 任务路由表：五类文本 → 固定 schema
TASK_ROUTES: dict[ExtractTask, TaskSpec] = {
    ExtractTask.OUTGOING_REGISTRY: _spec(
        ExtractTask.OUTGOING_REGISTRY, "外出登记", OutgoingRegistryDraft, "leave_start"
    ),
    ExtractTask.LEAVE_NOTE: _spec(
        ExtractTask.LEAVE_NOTE, "请假说明", LeaveNoteDraft, "leave_start / leave_return"
    ),
    ExtractTask.BORROW_BED: _spec(
        ExtractTask.BORROW_BED, "借用床", BorrowBedDraft, "borrow_bed"
    ),
    ExtractTask.BED_CHANGE_REMARK: _spec(
        ExtractTask.BED_CHANGE_REMARK, "床位变更备注", BedChangeRemarkDraft, "bed_change"
    ),
    ExtractTask.OBSERVE_TO_FORMAL: _spec(
        ExtractTask.OBSERVE_TO_FORMAL, "观察床转正式床", ObserveToFormalDraft, "bed_change"
    ),
}


def get_task_spec(task: ExtractTask | str) -> TaskSpec:
    """取任务绑定；未知任务直接报错，不静默回落通用 schema。"""
    try:
        key = task if isinstance(task, ExtractTask) else ExtractTask(task)
    except ValueError as exc:
        raise SchemaValidationError(f"未知抽取任务：{task}") from exc
    return TASK_ROUTES[key]


class SchemaValidationError(ValueError):
    """结构化校验失败。``reason`` 直接写进 unparsed 表。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def validate_extraction(task: ExtractTask | str, payload: dict | str) -> OccupancyEventDraft:
    """按任务固定 schema 校验模型输出。

    * 接受 dict 或 JSON 字符串（非法 JSON 直接拒）；
    * 校验失败抛 :class:`SchemaValidationError`，调用方把该段送进 unparsed；
    * **不做任何字段修补**：缺字段、多字段、类型不符一律拒，不从其他字段推断。
    """
    spec = get_task_spec(task)
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise SchemaValidationError(f"非法 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise SchemaValidationError("模型输出顶层必须是 JSON 对象")
    try:
        return spec.schema.model_validate(payload)
    except Exception as exc:  # ValidationError 及其子类统一收口
        raise SchemaValidationError(f"[{spec.name}] schema 校验失败：{exc}") from exc
