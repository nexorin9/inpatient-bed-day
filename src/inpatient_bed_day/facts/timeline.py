"""时点事实内核：区间切分 / 重叠归并 / 开口区间 / 转科连续 / 外出叠加 / 还原天数。

这是本产品核心差异化模块。源产品（graphiti）做「按出账时点检索当时那版事实」，
院内形态就是「把护理登记与 HIS 事件流切成互不重叠的占床时段，再按出账日算天数」。

关键不变量（写进测试守死）：

* **跨零点按日切**：``[start, end)`` 含开不含闭，日界按批次参考时区切；
* **重叠只计一次**：归并结果与输入顺序无关（乱序到达也一致）；
* **开口区间按 reference_time 截断**：未出院的暂算结果不进写回清单；
* **转科不打断占床**：bed_no / ward_code 变化不切断连续性；
* **取事实是纯过滤**：``valid_at ≤ on < invalid_at``，不经模型；
* **口径待定拒判**：T-1…T-4 未书面确认时相关时段不计入天数结论。

天数口径（policy-2026.11-r1，对应 spec.md R3）：实际住院天数 = 出院日 − 入院日 + 1，
入院当日与出院当日各计 1 天。半天记 0.5 天分位，不四舍五入到整数。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from ..ingest_xlsx import BATCH_TZ  # 批次时区常量真源
from ..models import EventType, Fact, FactConflict, FeeLine, OccupancyEvent

# 口径版本与说明（与根模块共享同一字符串常量）
POLICY_VERSION = "policy-2026.11-r1"
DAY_CONVENTION = (
    "实际住院天数 = 出院日 − 入院日 + 1（入院当日与出院当日各计 1 天）；"
    "本产品口径「还原占床天数」在此基础上扣减已登记且可解析的不在院时段；"
    "半天记 0.5 天分位，不四舍五入。"
)

UNCONFIRMED_CONVENTIONS = {
    "T-1": "跨零点如何拆",
    "T-2": "外出请假是否占床计费",
    "T-3": "转科当日归属哪一科",
    "T-4": "借用床是否计费",
}

STATUS_OK = "已核算"
STATUS_PENDING_CONVENTION = "口径待定"
STATUS_PENDING_EVIDENCE = "证据不足"
STATUS_PENDING_CONFLICT = "待裁定"

_BORROW = "borrow_bed"  # 与 EventType.BORROW_BED.value 对齐（此处避免循环导入）


# --------------------------------------------------------------------------
# 基础数据结构
# --------------------------------------------------------------------------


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


@dataclass(frozen=True)
class Interval:
    """一个占床/不在院区间 ``[start, end)``，带出处。"""

    start: datetime
    end: datetime
    source_file: str = ""
    row_no: int = 0
    field: str = ""
    kind: str = "occupancy"  # occupancy / leave / borrow

    @property
    def days(self) -> float:
        return max(0.0, (self.end - self.start).total_seconds() / 86400.0)


@dataclass
class RestoredDays:
    """一名住院的还原占床天数结果。``days=None`` 表示拒判。"""

    encounter_no: str
    days: float | None
    status: str
    reasons: list[str] = field(default_factory=list)
    occupied_dates: list[date] = field(default_factory=list)
    segments: list[DaySegment] = field(default_factory=list)
    intervals: list[Interval] = field(default_factory=list)
    admit_row: int | None = None
    discharge_row: int | None = None
    admit_source_file: str | None = None
    discharge_source_file: str | None = None
    admit_at: datetime | None = None
    discharge_at: datetime | None = None
    unclosed: bool = False
    pending_conventions: list[str] = field(default_factory=list)

    @property
    def is_judgeable(self) -> bool:
        return self.days is not None and self.status == STATUS_OK


# --------------------------------------------------------------------------
# 跨零点切分（task 22）
# --------------------------------------------------------------------------


def _normalize_tz(dt: datetime, tz: timezone = BATCH_TZ) -> datetime:
    """统一到批次参考时区；同一 UTC 瞬间的不同偏移写法视为同一时刻。"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def split_by_day(start: datetime, end: datetime, tz: timezone = BATCH_TZ) -> list[DaySegment]:
    """把 ``[start, end)`` 按自然日切成日段（含开不含闭，日界按批次时区）。

    * 零长度 / 负长度区间返回空列表（负时长是脏数据，不产生负天数）；
    * 跨月 / 跨年 / 闰日由 ``timedelta(days=1)`` 自然进位；
    * 同一 UTC 瞬间的两种本地写法经 :func:`_normalize_tz` 归一，不重复计天。
    """
    if start is None or end is None:
        return []
    start, end = _normalize_tz(start, tz), _normalize_tz(end, tz)
    if end <= start:
        return []
    segments: list[DaySegment] = []
    cursor = start
    while cursor < end:
        next_midnight = datetime.combine(
            cursor.date() + timedelta(days=1), datetime.min.time(), tzinfo=tz
        )
        segment_end = min(next_midnight, end)
        segments.append(DaySegment(day=cursor.date(), start=cursor, end=segment_end))
        cursor = segment_end
    return segments


def occupied_dates(start: datetime, end: datetime) -> list[date]:
    """住院期间实际占到的日历日（入院日与出院日各算 1 天，对应口径 R3）。"""
    if start is None or end is None or end < start:
        return []
    day, last = start.date(), end.date()
    out: list[date] = []
    while day <= last:
        out.append(day)
        day += timedelta(days=1)
    return out


def calendar_days(admit_at: datetime, discharge_at: datetime) -> int:
    """住院日历天数 = 出院日 − 入院日 + 1（结算清单 R3「实际住院天数」口径）。

    与 :func:`restore_days` 的还原占床天数不同：本函数只按日历日计数，
    不扣减外出、不按分位折算，是三套口径换算表里的基准列。
    """
    return len(occupied_dates(admit_at, discharge_at))


# --------------------------------------------------------------------------
# 重叠归并（task 23）
# --------------------------------------------------------------------------


def merge_intervals(intervals: list[Interval]) -> list[Interval]:
    """归并重叠 / 相邻区间为并集，重叠部分只计一次；结果与输入顺序无关。

    保留双方出处：被合并区间的 source_file / row_no 以 ``;`` 串接，不丢证据。
    """
    valid = [i for i in intervals if i.end > i.start]
    if not valid:
        return []
    ordered = sorted(valid, key=lambda i: (i.start, i.end))
    merged: list[Interval] = []
    cur = ordered[0]
    for nxt in ordered[1:]:
        if nxt.start <= cur.end:  # 重叠或相邻（端点相接）
            new_end = max(cur.end, nxt.end)
            sources = ";".join(x for x in (cur.source_file, nxt.source_file) if x)
            rows = ";".join(str(x) for x in (cur.row_no, nxt.row_no) if x)
            fields = ";".join(x for x in (cur.field, nxt.field) if x)
            cur = Interval(
                start=cur.start, end=new_end,
                source_file=sources, row_no=int(rows.split(";")[0]) if rows else 0,
                field=fields, kind=cur.kind,
            )
        else:
            merged.append(cur)
            cur = nxt
    merged.append(cur)
    return merged


def _subtract_cuts(base: list[Interval], cuts: list[Interval]) -> list[Interval]:
    """从 ``base`` 区间集合里逐段扣除 ``cuts``，保留剩余段与原始出处。

    用于 T-2 口径确认「外出扣减」时把外出时段从占床区间里挖去；
    扣除后只保留正长度区间，绝不产生负天数段。
    """
    result: list[Interval] = []
    for b in base:
        pieces = [Interval(b.start, b.end, b.source_file, b.row_no, b.field, b.kind)]
        for cut in cuts:
            next_pieces: list[Interval] = []
            for piece in pieces:
                if cut.end <= piece.start or cut.start >= piece.end:
                    next_pieces.append(piece)
                    continue
                if cut.start > piece.start:
                    next_pieces.append(
                        Interval(piece.start, cut.start, piece.source_file, piece.row_no, piece.field, piece.kind)
                    )
                if cut.end < piece.end:
                    next_pieces.append(
                        Interval(cut.end, piece.end, piece.source_file, piece.row_no, piece.field, piece.kind)
                    )
            pieces = next_pieces
        result.extend(p for p in pieces if p.end > p.start)
    return result


# --------------------------------------------------------------------------
# 事件 → 区间（转入连续 / 外出叠加 / 借用床）
# --------------------------------------------------------------------------


def _first(events: list[OccupancyEvent], event_type: EventType) -> OccupancyEvent | None:
    candidates = [e for e in events if e.event_type is event_type and e.occurred_at is not None and e.parse_status == "parsed"]
    if not candidates:
        return None
    return min(candidates, key=lambda e: (e.occurred_at or datetime.max.replace(tzinfo=BATCH_TZ), e.row_no))


def _last(events: list[OccupancyEvent], event_type: EventType) -> OccupancyEvent | None:
    candidates = [e for e in events if e.event_type is event_type and e.occurred_at is not None and e.parse_status == "parsed"]
    if not candidates:
        return None
    return max(candidates, key=lambda e: (e.occurred_at or datetime.min.replace(tzinfo=BATCH_TZ), e.row_no))


def build_occupancy_intervals(
    events: list[OccupancyEvent], reference_time: datetime
) -> tuple[list[Interval], list[Interval], list[Interval], bool, datetime | None, datetime | None]:
    """从事件构造 (占床区间, 外出区间, 借用床区间, 未闭合, 入院时刻, 出院时刻)。

    * 入院 → 出院形成一个占床区间；transfer / bed_change / bed_change 不切断；
    * 开口区间（末行未出院）按 reference_time 截断并标未闭合；
    * 出院早于入院 → 不产生负区间（调用方转脏行）。
    """
    admit = _first(events, EventType.ADMIT)
    discharge = _last(events, EventType.DISCHARGE)
    if admit is None or admit.occurred_at is None:
        return [], [], [], False, None, None

    admit_at = _normalize_tz(admit.occurred_at)
    discharge_at = _normalize_tz(discharge.occurred_at) if (discharge and discharge.occurred_at) else None
    unclosed = False
    if discharge_at is None:
        unclosed = True
        discharge_at = _normalize_tz(reference_time)

    occupancy: list[Interval] = []
    if discharge_at > admit_at:
        occupancy.append(
            Interval(admit_at, discharge_at, admit.source_file, admit.row_no, "入科—出院", "occupancy")
        )

    leave_start = [e for e in events if e.event_type == EventType.LEAVE_START and e.occurred_at and e.parse_status == "parsed"]
    leave_return = [e for e in events if e.event_type == EventType.LEAVE_RETURN and e.occurred_at and e.parse_status == "parsed"]
    leaves: list[Interval] = []
    for start_ev in leave_start:
        s = _normalize_tz(start_ev.occurred_at)
        # 找该次外出之后的首次归返
        later = [e for e in leave_return if _normalize_tz(e.occurred_at) >= s]
        if later:
            e_end = _normalize_tz(min(later, key=lambda e: e.occurred_at).occurred_at)
            leaf_unclosed = False
        else:
            e_end = _normalize_tz(reference_time)
            leaf_unclosed = True
        if e_end > s:
            leaves.append(Interval(s, e_end, start_ev.source_file, start_ev.row_no, "外出—归返", "leave"))

    borrows: list[Interval] = []
    for e in events:
        if e.event_type == EventType.BORROW_BED and e.occurred_at and e.parse_status == "parsed":
            s = _normalize_tz(e.occurred_at)
            end = _normalize_tz(e.occurred_at_end) if e.occurred_at_end else _normalize_tz(reference_time)
            if end > s:
                borrows.append(Interval(s, end, e.source_file, e.row_no, "借用床", "borrow"))

    return merge_intervals(occupancy), merge_intervals(leaves), merge_intervals(borrows), unclosed, admit_at, discharge_at


# --------------------------------------------------------------------------
# 还原占床天数计算（task 8/9/26/27/28）
# --------------------------------------------------------------------------


def restore_days(
    encounter_no: str,
    events: list[OccupancyEvent],
    reference_time: datetime,
    *,
    divisor: float = 1.0,
    convention_leave_deduct: bool | None = None,
    for_verdict: bool = False,
) -> RestoredDays:
    """由占床事件还原还原占床天数，证据不足 / 口径待定 / 冲突时拒判。

    ``divisor=2`` 用于半日口径（下午 / 上午折 0.5 天）；默认整日。
    ``convention_leave_deduct``：T-2 院内口径（True 扣减外出、False 不扣、None 未确认→拒判）。

    ``for_verdict=True`` 用于**判定内核对拍**：T-1…T-4 未确认口径记入
    ``pending_conventions``（门禁层据此拦截写回），但**不拒判 hit/no_hit**——
    判定内核按确定性日历天数判 R1/R2（spec §4：数据可比对型 100% 规则引擎），
    「口径待定不进写回清单」由 workflow 前置校验独立执行，两者职责分离。
    """
    reasons: list[str] = []
    pending: list[str] = []

    unparsed = [e for e in events if e.parse_status != "parsed" and e.relative_time_expr]
    admit = _first(events, EventType.ADMIT)

    if admit is None or admit.occurred_at is None:
        return RestoredDays(encounter_no, None, STATUS_PENDING_EVIDENCE, ["缺入科记录，无法确定住院起始时刻"])

    occ, leaves, borrows, unclosed, admit_at, discharge_at = build_occupancy_intervals(events, reference_time)
    if not occ:
        reason = "出院时刻早于入科时刻（脏数据），不产生负天数"
        return RestoredDays(
            encounter_no, None, STATUS_PENDING_EVIDENCE, [reason],
            admit_row=admit.row_no, admit_source_file=admit.source_file, admit_at=admit_at,
        )

    if unclosed:
        reasons.append(f"未见出院记录，按批次参考时点 {reference_time:%Y-%m-%d %H:%M} 暂算")

    # 未解析相对时间 → 证据不足拒判（绝不按批次日臆测）
    if unparsed:
        reasons.append(
            "含未解析的相对时间表述（"
            + "、".join(f"{e.relative_time_expr}@第{e.row_no}行" for e in unparsed)
            + "），无法确定不在院时段"
        )
        return RestoredDays(
            encounter_no, None, STATUS_PENDING_EVIDENCE, reasons,
            occupied_dates=occupied_dates(admit_at, discharge_at),
            segments=split_by_day(admit_at, discharge_at),
            intervals=occ, admit_row=admit.row_no, discharge_row=_last(events, EventType.DISCHARGE).row_no if _last(events, EventType.DISCHARGE) else None,
            admit_source_file=admit.source_file,
            admit_at=admit_at, discharge_at=discharge_at, unclosed=unclosed,
        )

    dates = occupied_dates(admit_at, discharge_at)
    segments = split_by_day(admit_at, discharge_at)

    # 借用床（T-4）→ 口径待定
    if borrows:
        pending.append("T-4")

    # 转科 → 口径待定（T-3）；转科本身不打断占床，但当日归属未定
    event_types = {e.event_type.value for e in events}
    if EventType.TRANSFER.value in event_types:
        pending.append("T-3")

    # 外出（T-2）：口径确认后才可计数；未确认则口径待定拒判。
    # convention_leave_deduct=True 扣减外出时段、False 不扣减、None 未确认。
    if leaves:
        if convention_leave_deduct is True:
            occ = _subtract_cuts(occ, leaves)
            reasons.append("T-2 外出扣减口径已确认，按剩余占床时段计")
        elif convention_leave_deduct is False:
            reasons.append("T-2 外出不扣减口径已确认，按完整占床时段计")
        else:
            pending.append("T-2")

    # 未闭合 → 暂算，不得进写回清单
    if unclosed:
        return RestoredDays(
            encounter_no, None, STATUS_PENDING_EVIDENCE, reasons,
            occupied_dates=dates, segments=segments, intervals=occ + leaves + borrows,
            admit_row=admit.row_no, discharge_row=None, admit_source_file=admit.source_file,
            admit_at=admit_at, discharge_at=discharge_at, unclosed=True,
            pending_conventions=sorted(set(pending)),
        )

    # 口径待定：有外出且 T-2 未确认 → 拒判；其余口径待定项也挡在写回之外。
    # for_verdict=True（判定内核对拍）时不拒判：按确定性日历天数判 hit/no_hit，
    # 口径待定记入 pending_conventions 交门禁层拦截写回（职责分离）。
    if pending and not for_verdict:
        reasons.append(
            "涉未确认口径（" + "、".join(f"{k}「{UNCONFIRMED_CONVENTIONS[k]}」" for k in sorted(set(pending))) + "），相关差异行不进写回清单"
        )
        return RestoredDays(
            encounter_no, None, STATUS_PENDING_CONVENTION, reasons,
            occupied_dates=dates, segments=segments, intervals=occ + leaves + borrows,
            admit_row=admit.row_no,
            discharge_row=_last(events, EventType.DISCHARGE).row_no if _last(events, EventType.DISCHARGE) else None,
            admit_source_file=admit.source_file,
            admit_at=admit_at, discharge_at=discharge_at,
            pending_conventions=sorted(set(pending)),
        )
    if pending and for_verdict:
        reasons.append(
            "判定模式下按确定性日历天数核算；口径待定（"
            + "、".join(sorted(set(pending))) + "）记入 pending_conventions 由写回门禁拦截"
        )

    # 可判定：占床天数 = 占床区间日段数 / divisor（divisor=2 即半天 0.5 分位）。
    # divisor=1 沿用逐段累加；divisor≠1 按去重日段计，外出扣减后不会多算。
    segment_count = sum(len(split_by_day(i.start, i.end)) for i in occ)
    if divisor == 1.0:
        total_days = round(segment_count / divisor, 2)
    else:
        distinct_days = {seg.day for iv in occ for seg in split_by_day(iv.start, iv.end)}
        total_days = round(len(distinct_days) / divisor, 2)

    return RestoredDays(
        encounter_no, total_days, STATUS_OK, reasons,
        occupied_dates=dates, segments=segments, intervals=occ,
        admit_row=admit.row_no,
        discharge_row=_last(events, EventType.DISCHARGE).row_no if _last(events, EventType.DISCHARGE) else None,
        admit_source_file=admit.source_file,
        admit_at=admit_at, discharge_at=discharge_at,
        pending_conventions=sorted(set(pending)),
    )


def restore_days_by_fee_item(
    encounter_no: str,
    events: list[OccupancyEvent],
    fee_lines: list[FeeLine],
    reference_time: datetime,
    *,
    divisor: float = 1.0,
    convention_leave_deduct: bool | None = None,
) -> dict[str, RestoredDays]:
    """按 ``fee_item_code`` 分别还原占床天数：不同项目账期起止不同，逐项独立。

    同一住院的床位费与诊查费账期可能不同，不能共用一个住院天数。
    本函数先按整段事件跑 :func:`restore_days` 得到拒判状态与占床区间，
    再按每个项目的账期 ``[min(period_start), max(period_end)]`` 裁剪出
    落在账期内的实际占床日，逐项除以 ``divisor`` 得 0.5 分位天数。
    """
    base = restore_days(
        encounter_no, events, reference_time,
        divisor=divisor, convention_leave_deduct=convention_leave_deduct,
    )
    grouped: dict[str, list[FeeLine]] = {}
    for line in fee_lines:
        if line.encounter_no == encounter_no:
            grouped.setdefault(line.fee_item_code, []).append(line)

    out: dict[str, RestoredDays] = {}
    for code, lines in grouped.items():
        period_start = min(line.period_start for line in lines)
        period_end = max(line.period_end for line in lines)
        if base.days is None:
            out[code] = RestoredDays(
                encounter_no, None, base.status, list(base.reasons),
                occupied_dates=base.occupied_dates, segments=base.segments,
                intervals=base.intervals, admit_row=base.admit_row,
                discharge_row=base.discharge_row, admit_source_file=base.admit_source_file,
                admit_at=base.admit_at, discharge_at=base.discharge_at,
                unclosed=base.unclosed, pending_conventions=list(base.pending_conventions),
            )
            continue
        clipped: set[date] = set()
        for iv in base.intervals:
            if iv.kind != "occupancy":
                continue
            for seg in split_by_day(iv.start, iv.end):
                if period_start <= seg.day <= period_end:
                    clipped.add(seg.day)
        days = round(len(clipped) / divisor, 2) if divisor != 1.0 else float(len(clipped))
        out[code] = RestoredDays(
            encounter_no, days, STATUS_OK,
            [f"{code} 账期 {period_start}—{period_end} 内还原 {len(clipped)} 日"],
            occupied_dates=sorted(clipped),
            segments=[seg for iv in base.intervals if iv.kind == "occupancy"
                      for seg in split_by_day(iv.start, iv.end) if period_start <= seg.day <= period_end],
            intervals=base.intervals, admit_row=base.admit_row,
            discharge_row=base.discharge_row, admit_source_file=base.admit_source_file,
            admit_at=base.admit_at, discharge_at=base.discharge_at,
        )
    return out


def apply_conflicts(
    facts: list[Fact], conflicts: list[FactConflict]
) -> tuple[list[Fact], list[Fact]]:
    """冲突并列处理：未裁定的冲突对两版都不计入结论；已裁定只留被选中的一版。

    返回 ``(可计入结论的事实, 被排除的事实)``。旧事实的 ``expired_at``
    由调用方写入并保留在库中，本函数不删除任何事实。
    """
    excluded_ids: set[str] = set()
    for conflict in conflicts:
        if conflict.resolved and conflict.preferred_fact_id:
            excluded_ids.update(
                f.fact_id for f in (conflict.fact_a, conflict.fact_b)
                if f.fact_id != conflict.preferred_fact_id
            )
        else:
            excluded_ids.add(conflict.fact_a.fact_id)
            excluded_ids.add(conflict.fact_b.fact_id)
    included = [f for f in facts if f.fact_id not in excluded_ids]
    excluded = [f for f in facts if f.fact_id in excluded_ids]
    return included, excluded


__all__ = [
    "DAY_CONVENTION",
    "POLICY_VERSION",
    "STATUS_OK",
    "STATUS_PENDING_CONVENTION",
    "STATUS_PENDING_EVIDENCE",
    "STATUS_PENDING_CONFLICT",
    "UNCONFIRMED_CONVENTIONS",
    "DaySegment",
    "Interval",
    "RestoredDays",
    "apply_conflicts",
    "build_occupancy_intervals",
    "calendar_days",
    "merge_intervals",
    "occupied_dates",
    "restore_days",
    "restore_days_by_fee_item",
    "split_by_day",
]
