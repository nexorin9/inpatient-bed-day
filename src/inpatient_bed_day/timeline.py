"""时点事实内核（竖切版）：按零点切分 → 还原占床天数。

住院天数的第一件事是把区间切到日界上——切错一天，差值就错一天，金额就错。
本模块提供竖切所需的最窄路径：

* :func:`split_by_day` 把 ``[start, end)`` 按自然日切成日段（含开不含闭）；
* :func:`occupied_dates` 给出住院期间实际占到的日历日；
* :func:`restore_days` 汇总成**还原占床天数**，并在证据不足或口径待定时**拒判**。

**天数口径（口径版本 policy-2026.11-r1，对应 spec.md R3）**
实际住院天数 = 出院日 − 入院日 + 1，即入院当日与出院当日各计 1 天。
产品不另立第四套天数口径，只做「还原 vs 计费」的差。

本模块是竖切版本；任务 8 会在其基础上补齐重叠归并、转科连续、外出叠加与冲突并列，
并迁入 ``facts/timeline.py``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .ingest_xlsx import BATCH_TZ
from .models import EventType, OccupancyEvent

# 口径版本：天数算法或院内口径变更时改这里，导出包逐行带版本号，便于事后解释。
POLICY_VERSION = "policy-2026.11-r1"

# 天数口径说明，随差异表一起交付（写进导出包首页口径说明）。
DAY_CONVENTION = (
    "实际住院天数 = 出院日 − 入院日 + 1（入院当日与出院当日各计 1 天）；"
    "本产品口径「还原占床天数」在此基础上扣减已登记且可解析的不在院时段。"
)

# 未取得院内书面确认的口径项（spec.md T-1…T-4）。相关差异行一律标「口径待定」，
# 不进写回清单；口径确认后只改配置不改代码。
UNCONFIRMED_CONVENTIONS = {
    "T-1": "跨零点如何拆",
    "T-2": "外出请假是否占床计费",
    "T-3": "转科当日归属哪一科",
    "T-4": "借用床是否计费",
}

# 还原结果状态
STATUS_OK = "已核算"
STATUS_PENDING_CONVENTION = "口径待定"
STATUS_PENDING_EVIDENCE = "证据不足"


@dataclass(frozen=True)
class DaySegment:
    """一个日段：自然日 ``day`` 上的 ``[start, end)`` 区间。"""

    day: date
    start: datetime
    end: datetime

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600.0

    @property
    def days(self) -> float:
        return self.hours / 24.0


@dataclass
class RestoredDays:
    """一名住院的还原占床天数结果。

    ``days`` 为 ``None`` 表示**拒判**：此时 ``status`` 说明拒判原因，
    该行进待确认清单，不得进写回清单。
    """

    encounter_no: str
    days: float | None
    status: str
    reasons: list[str] = field(default_factory=list)
    occupied_dates: list[date] = field(default_factory=list)
    segments: list[DaySegment] = field(default_factory=list)
    admit_row: int | None = None
    discharge_row: int | None = None
    admit_source_file: str | None = None
    discharge_source_file: str | None = None
    admit_at: datetime | None = None
    discharge_at: datetime | None = None
    unclosed: bool = False

    @property
    def is_judgeable(self) -> bool:
        return self.days is not None and self.status == STATUS_OK


def split_by_day(start: datetime, end: datetime) -> list[DaySegment]:
    """把 ``[start, end)`` 按自然日切成日段。

    含开不含闭：区间起点算入，区间终点不算入。日界按批次参考时区切。
    零长度或负长度区间返回空列表（负时长是脏数据，不产生负天数）。
    """
    if start is None or end is None or end <= start:
        return []
    segments: list[DaySegment] = []
    cursor = start
    while cursor < end:
        next_midnight = datetime.combine(
            cursor.date() + timedelta(days=1), datetime.min.time(), tzinfo=BATCH_TZ
        )
        segment_end = min(next_midnight, end)
        segments.append(DaySegment(day=cursor.date(), start=cursor, end=segment_end))
        cursor = segment_end
    return segments


def occupied_dates(start: datetime, end: datetime) -> list[date]:
    """住院期间实际占到的日历日（入院日与出院日各算 1 天，对应口径 R3）。"""
    if start is None or end is None or end < start:
        return []
    day = start.date()
    last = end.date()
    out: list[date] = []
    while day <= last:
        out.append(day)
        day += timedelta(days=1)
    return out


def _first(events: list[OccupancyEvent], event_type: EventType) -> OccupancyEvent | None:
    candidates = [e for e in events if e.event_type is event_type]
    if not candidates:
        return None
    return min(candidates, key=lambda e: (e.occurred_at or datetime.max.replace(tzinfo=BATCH_TZ), e.row_no))


def _last(events: list[OccupancyEvent], event_type: EventType) -> OccupancyEvent | None:
    candidates = [e for e in events if e.event_type is event_type]
    if not candidates:
        return None
    return max(candidates, key=lambda e: (e.occurred_at or datetime.min.replace(tzinfo=BATCH_TZ), e.row_no))


def restore_days(
    encounter_no: str,
    events: list[OccupancyEvent],
    reference_time: datetime,
) -> RestoredDays:
    """由占床事件还原**占床天数**，证据不足或口径待定时拒判。

    拒判不是偷懒：外出请假的占床计费口径（T-2）尚未取得院内书面确认，
    此时任何「计费天数 > 实际住院天数」的结论都可能冤枉一个合规住院。
    """
    admit = _first(events, EventType.ADMIT)
    discharge = _last(events, EventType.DISCHARGE)
    leaves = [e for e in events if e.event_type in (EventType.LEAVE_START, EventType.LEAVE_RETURN)]

    reasons: list[str] = []

    if admit is None or admit.occurred_at is None:
        return RestoredDays(
            encounter_no=encounter_no,
            days=None,
            status=STATUS_PENDING_EVIDENCE,
            reasons=["缺入科记录，无法确定住院起始时刻"],
        )

    admit_at = admit.occurred_at
    discharge_at = discharge.occurred_at if discharge else None
    unclosed = False
    if discharge_at is None:
        # 末行未出院：按批次参考时点截断，结果是暂算，不进写回清单。
        unclosed = True
        discharge_at = reference_time
        reasons.append(f"未见出院记录，按批次参考时点 {reference_time:%Y-%m-%d %H:%M} 暂算")

    if discharge_at < admit_at:
        return RestoredDays(
            encounter_no=encounter_no,
            days=None,
            status=STATUS_PENDING_EVIDENCE,
            reasons=["出院时刻早于入科时刻（脏数据），不产生负天数"],
            admit_row=admit.row_no, admit_source_file=admit.source_file,
            discharge_row=discharge.row_no if discharge else None, discharge_source_file=discharge.source_file if discharge else None,
            admit_at=admit_at,
            discharge_at=discharge_at,
        )

    dates = occupied_dates(admit_at, discharge_at)
    segments = split_by_day(admit_at, discharge_at)

    if leaves:
        unparsed = [e for e in leaves if e.parse_status != "parsed"]
        if unparsed:
            reasons.append(
                "外出/归返记录含未解析的相对时间表述（"
                + "、".join(f"{e.relative_time_expr or ''}@第{e.row_no}行" for e in unparsed)
                + "），无法确定不在院时段"
            )
            return RestoredDays(
                encounter_no=encounter_no,
                days=None,
                status=STATUS_PENDING_EVIDENCE,
                reasons=reasons,
                occupied_dates=dates,
                segments=segments,
                admit_row=admit.row_no, admit_source_file=admit.source_file,
                discharge_row=discharge.row_no if discharge else None, discharge_source_file=discharge.source_file if discharge else None,
                admit_at=admit_at,
                discharge_at=discharge_at,
                unclosed=unclosed,
            )
        reasons.append(
            f"外出/归返记录（第 {leaves[0].row_no} 行起）涉及口径 T-2「{UNCONFIRMED_CONVENTIONS['T-2']}」，"
            "院内尚未书面确认，相关天数差异行不进写回清单"
        )
        return RestoredDays(
            encounter_no=encounter_no,
            days=None,
            status=STATUS_PENDING_CONVENTION,
            reasons=reasons,
            occupied_dates=dates,
            segments=segments,
            admit_row=admit.row_no, admit_source_file=admit.source_file,
            discharge_row=discharge.row_no if discharge else None, discharge_source_file=discharge.source_file if discharge else None,
            admit_at=admit_at,
            discharge_at=discharge_at,
            unclosed=unclosed,
        )

    if unclosed:
        return RestoredDays(
            encounter_no=encounter_no,
            days=None,
            status=STATUS_PENDING_EVIDENCE,
            reasons=reasons,
            occupied_dates=dates,
            segments=segments,
            admit_row=admit.row_no, admit_source_file=admit.source_file,
            discharge_row=discharge.row_no if discharge else None, discharge_source_file=discharge.source_file if discharge else None,
            admit_at=admit_at,
            discharge_at=discharge_at,
            unclosed=unclosed,
        )

    return RestoredDays(
        encounter_no=encounter_no,
        days=float(len(dates)),
        status=STATUS_OK,
        reasons=reasons,
        occupied_dates=dates,
        segments=segments,
        admit_row=admit.row_no, admit_source_file=admit.source_file,
        discharge_row=discharge.row_no if discharge else None, discharge_source_file=discharge.source_file if discharge else None,
        admit_at=admit_at,
        discharge_at=discharge_at,
        unclosed=unclosed,
    )


__all__ = [
    "DAY_CONVENTION",
    "POLICY_VERSION",
    "STATUS_OK",
    "STATUS_PENDING_CONVENTION",
    "STATUS_PENDING_EVIDENCE",
    "UNCONFIRMED_CONVENTIONS",
    "DaySegment",
    "RestoredDays",
    "occupied_dates",
    "restore_days",
    "split_by_day",
]
