"""取数适配层的统一契约与共享工具（task 6/7/17/18/19/20）。

三种取数形态（只读 SQL 视图 / 文件投递 / HIS 开放接口）都实现同一个契约：

    fetch(encounter_no, window) -> list[OccupancyEvent]

换院内取数形态不改判定内核；行级出处 ``source_file + row_no + field``
贯穿适配器全链路，判定可以一路回指到原始单据行。

失败一律抛 ``IngestError(code, message, hint)``（错误码集中在本模块），
不允许静默返回空列表冒充「没有差异」——空结果必须与「查不到住院」分开报。
"""

from __future__ import annotations

import hashlib
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterable

from ..ingest_xlsx import BATCH_TZ, IngestError, parse_datetime_or_relative
from ..models import EventType, OccupancyEvent, SourceKind

# --------------------------------------------------------------------------
# 错误码：现场可读，测试逐条断言
# --------------------------------------------------------------------------
ADAPTER_MISSING_COLUMN = "ADAPTER_MISSING_COLUMN"
ADAPTER_VIEW_MISSING = "ADAPTER_VIEW_MISSING"
ADAPTER_PERMISSION_DENIED = "ADAPTER_PERMISSION_DENIED"
ADAPTER_TIMEOUT = "ADAPTER_TIMEOUT"
ADAPTER_UNREACHABLE = "ADAPTER_UNREACHABLE"
ADAPTER_ENCODING_UNKNOWN = "ADAPTER_ENCODING_UNKNOWN"
ADAPTER_AUTH_EXPIRED = "ADAPTER_AUTH_EXPIRED"
ADAPTER_FORBIDDEN = "ADAPTER_FORBIDDEN"
ADAPTER_RECEIPT_ERROR = "ADAPTER_RECEIPT_ERROR"
ADAPTER_PARTIAL_SUCCESS = "ADAPTER_PARTIAL_SUCCESS"
ADAPTER_WORKBOOK_INVALID = "ADAPTER_WORKBOOK_INVALID"
ADAPTER_SOURCE_CONFLICT = "ADAPTER_SOURCE_CONFLICT"
EMPTY_RESULT_SET = "EMPTY_RESULT_SET"
NO_ENCOUNTER_IN_WINDOW = "NO_ENCOUNTER_IN_WINDOW"

#: 批次摘要中「部分成功」的状态标记（不得当完整数据参与判定）
PARTIAL_SUCCESS = "PARTIAL_SUCCESS"
COMPLETE_SUCCESS = "COMPLETE_SUCCESS"


@dataclass(frozen=True)
class FetchWindow:
    """取数日期窗（闭区间，按自然日）。

    三形态共用：SQL 用 ``event_date BETWEEN ? AND ?`` 参数化过滤；
    文件投递按目录日期 + 行内时刻过滤；接口作为 ``from`` / ``to`` 查询参数。
    """

    start: date
    end: date

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise IngestError(
                "ADAPTER_BAD_WINDOW",
                f"取数窗非法：{self.end} 早于 {self.start}",
                "检查 from/to 参数顺序",
            )

    @classmethod
    def coerce(cls, window: "FetchWindow | tuple[date, date] | None") -> "FetchWindow | None":
        if window is None or isinstance(window, FetchWindow):
            return window
        if isinstance(window, (tuple, list)) and len(window) == 2:
            return cls(window[0], window[1])
        raise IngestError(
            "ADAPTER_BAD_WINDOW",
            f"无法识别的取数窗类型 {type(window).__name__}",
            "传 FetchWindow(start, end) 或 (start, end)",
        )

    def contains(self, value: date | datetime | None) -> bool:
        if value is None:
            return False
        day = value.date() if isinstance(value, datetime) else value
        return self.start <= day <= self.end

    @property
    def as_params(self) -> tuple[str, str]:
        return self.start.isoformat(), self.end.isoformat()


class BaseAdapter(ABC):
    """适配器基类：统一契约 + 失败上下文记录。

    ``fetch`` 由各形态实现；失败时异常带错误码、排查提示；成功时
    ``self.last_summary`` 留下本次取数审计（条数、出处、页/文件清单）。
    """

    name: str = "base"

    def __init__(self) -> None:
        self.last_summary: dict = {}

    @abstractmethod
    def fetch(self, encounter_no: str, window: FetchWindow | tuple[date, date] | None) -> list[OccupancyEvent]:
        """按住院号 + 日期窗取出占床事件。失败抛 ``IngestError``。"""
        raise NotImplementedError

    @staticmethod
    def fingerprint(encounter_no: str, window: FetchWindow | None) -> str:
        """请求指纹：幂等重投与运行审计共用。"""
        span = "" if window is None else f"{window.start.isoformat()}|{window.end.isoformat()}"
        raw = f"{encounter_no}|{span}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# 形态无关的值转换（供三个适配器共用，保证逐字段相等）
# --------------------------------------------------------------------------

#: 相对时间表述（「3月5日下午」「术后第2天回」）：有锚点前绝不臆测绝对日期。
_RELATIVE_HINT_RE = re.compile(r"月\s*\d+\s*日|术后第\s*\d+\s*天|次日|隔日|当天|数日后")

_TYPE_TEXT_MAP: dict[str, EventType] = {
    "入科": EventType.ADMIT,
    "入院": EventType.ADMIT,
    "admit": EventType.ADMIT,
    "转科": EventType.TRANSFER,
    "transfer": EventType.TRANSFER,
    "换床": EventType.BED_CHANGE,
    "bed_change": EventType.BED_CHANGE,
    "外出": EventType.LEAVE_START,
    "外出请假": EventType.LEAVE_START,
    "leave_start": EventType.LEAVE_START,
    "归返": EventType.LEAVE_RETURN,
    "返院": EventType.LEAVE_RETURN,
    "leave_return": EventType.LEAVE_RETURN,
    "出院": EventType.DISCHARGE,
    "discharge": EventType.DISCHARGE,
    "借用床": EventType.BORROW_BED,
    "借用": EventType.BORROW_BED,
    "borrow_bed": EventType.BORROW_BED,
}

_KIND_TEXT_MAP: dict[str, SourceKind] = {
    "admission_order": SourceKind.ADMISSION_ORDER,
    "transfer_order": SourceKind.TRANSFER_ORDER,
    "leave_registry": SourceKind.LEAVE_REGISTRY,
    "fee_detail": SourceKind.FEE_DETAIL,
    "his_event": SourceKind.HIS_EVENT,
}


def coerce_event_type(value: object) -> EventType | None:
    """把单据里的登记类型归一为事件类型；不认识的类型返回 None（进脏行）。"""
    if isinstance(value, EventType):
        return value
    text = str(value or "").strip()
    return _TYPE_TEXT_MAP.get(text) or _TYPE_TEXT_MAP.get(text.lower())


def coerce_source_kind(value: object, default: SourceKind = SourceKind.LEAVE_REGISTRY) -> SourceKind:
    if isinstance(value, SourceKind):
        return value
    text = str(value or "").strip()
    return _KIND_TEXT_MAP.get(text, default)


def coerce_datetime(value: object, tz: timezone = BATCH_TZ) -> tuple[datetime | None, str | None, str]:
    """把单元格/接口字段归一为带时区时刻。

    相对时间表述不臆测绝对日期：原文留在 ``relative_time_expr``，
    调用方据此把 ``parse_status`` 标 ``unparsed``。
    """
    if value is None or isinstance(value, datetime):
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=tz), None, "绝对时刻"
        return value, None, "绝对时刻"
    text = str(value).strip()
    # ISO8601（含 +08:00 / Z 偏移）先走标准解析；接口与视图都用它。
    if text and not _RELATIVE_HINT_RE.search(text):
        candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            return datetime.fromisoformat(candidate), None, "绝对时刻"
        except ValueError:
            pass
    return parse_datetime_or_relative(text)


def normalize_tz(dt: datetime, tz: timezone = BATCH_TZ) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def event_key(event: OccupancyEvent) -> tuple[str, str, str]:
    """三形态对齐键：住院号 + 事件类型 + 发生时刻。"""
    at = event.occurred_at.astimezone(BATCH_TZ).isoformat() if event.occurred_at else ""
    return (event.encounter_no, event.event_type.value, at or (event.relative_time_expr or ""))


def sort_events(events: Iterable[OccupancyEvent]) -> list[OccupancyEvent]:
    """稳定排序，供 conformance 与合并去重做集合比较。"""
    return sorted(
        events,
        key=lambda e: (
            e.encounter_no,
            e.occurred_at.astimezone(BATCH_TZ).isoformat() if e.occurred_at else "",
            e.event_type.value,
            e.row_no,
            e.field,
        ),
    )


def event_fingerprint(event: OccupancyEvent) -> str:
    """逐字段指纹：出处字段也计入，确保三路指向同一原始行。"""
    payload = {
        "encounter_no": event.encounter_no,
        "event_type": event.event_type.value,
        "occurred_at": event.occurred_at.astimezone(BATCH_TZ).isoformat() if event.occurred_at else None,
        "occurred_at_end": event.occurred_at_end.astimezone(BATCH_TZ).isoformat() if event.occurred_at_end else None,
        "ward_code": event.ward_code,
        "bed_no": event.bed_no,
        "source_kind": event.source_kind.value,
        "source_file": event.source_file,
        "row_no": event.row_no,
        "field": event.field,
        "remark": event.remark,
        "relative_time_expr": event.relative_time_expr,
        "parse_status": event.parse_status,
    }
    import json

    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


#: 锚点相对时区（供适配器在测试里构造确定性时刻）
REFERENCE_TZ = timezone(timedelta(hours=8), name="+08:00")

__all__ = [
    "ADAPTER_AUTH_EXPIRED",
    "ADAPTER_ENCODING_UNKNOWN",
    "ADAPTER_FORBIDDEN",
    "ADAPTER_MISSING_COLUMN",
    "ADAPTER_PARTIAL_SUCCESS",
    "ADAPTER_PERMISSION_DENIED",
    "ADAPTER_RECEIPT_ERROR",
    "ADAPTER_SOURCE_CONFLICT",
    "ADAPTER_TIMEOUT",
    "ADAPTER_UNREACHABLE",
    "ADAPTER_VIEW_MISSING",
    "ADAPTER_WORKBOOK_INVALID",
    "COMPLETE_SUCCESS",
    "EMPTY_RESULT_SET",
    "NO_ENCOUNTER_IN_WINDOW",
    "PARTIAL_SUCCESS",
    "BaseAdapter",
    "FetchWindow",
    "IngestError",
    "REFERENCE_TZ",
    "coerce_datetime",
    "coerce_event_type",
    "coerce_source_kind",
    "event_fingerprint",
    "event_key",
    "normalize_tz",
    "sort_events",
]
