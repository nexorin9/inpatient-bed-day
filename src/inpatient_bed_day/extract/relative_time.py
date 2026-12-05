"""相对时间表述的锚点解析（task 35）。

纪律（spec.md §5）：

* 锚点只有两个：**批次日**（reference_time 所在日）与**登记单抬头日期**；
* 有锚点才推算；**找不到锚点一律置空 occurred_at 并标 unparsed(reason=无锚点)**，
  绝不按批次日臆测一个日期出来；
* 跨年（12月28日出现在 1 月批次）按「离锚点最近的年份」解析；
  两个锚点给出不同年份且不可调和时报「歧义」并置空；
* 上午 / 下午折到 0.5 天分位（与 facts.timeline 的 divisor=2 口径一致）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal

from ..ingest_xlsx import BATCH_TZ

__all__ = [
    "TimeAnchors",
    "RelativeTimeResolution",
    "resolve_relative_time",
    "half_day_divisor",
    "ANCHOR_REFERENCE",
    "ANCHOR_HEADER",
    "REASON_NO_ANCHOR",
    "REASON_AMBIGUOUS",
]


ANCHOR_REFERENCE = "批次日"
ANCHOR_HEADER = "登记单抬头日期"
REASON_NO_ANCHOR = "无锚点"
REASON_AMBIGUOUS = "歧义"

_ISO_RE = re.compile(
    r"(?P<y>\d{4})\s*[-/.]\s*(?P<m>\d{1,2})\s*[-/.]\s*(?P<d>\d{1,2})"
    r"(?:\s+(?P<h>\d{1,2}):(?P<minute>\d{2}))?"
)
_MONTH_DAY_RE = re.compile(r"(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*日")
_POSTOP_RE = re.compile(r"术后第\s*(?P<n>\d+)\s*天")
_NEXT_DAY_RE = re.compile(r"(次日|翌日|隔日|第二天|第2天)")
_HALF_RE = re.compile(r"(?P<half>上午|下午)")


@dataclass(frozen=True)
class TimeAnchors:
    """解析可用的两个锚点；两者都可为空。"""

    reference_time: datetime | None = None
    registry_header_date: date | None = None

    def has_any(self) -> bool:
        return self.reference_time is not None or self.registry_header_date is not None

    def primary_date(self) -> date | None:
        """日级锚点：优先登记单抬头日期，其次批次日。"""
        if self.registry_header_date is not None:
            return self.registry_header_date
        if self.reference_time is not None:
            return self.reference_time.date()
        return None

    def anchor_years(self) -> list[int]:
        """可用于「M月D日」补年份的候选年份（去重、保序）。"""
        years: list[int] = []
        for anchor in (self.registry_header_date, self.reference_time.date() if self.reference_time else None):
            if anchor is not None and anchor.year not in years:
                years.append(anchor.year)
        return years


@dataclass
class RelativeTimeResolution:
    """解析结果。

    ``status=unparsed`` 时 ``start/end`` 必为 None，``reason`` 说明原因；
    ``half_day=True`` 时 ``day_fraction=0.5``、``day_divisor=2.0``。
    """

    expr: str | None
    start: datetime | None = None
    end: datetime | None = None
    status: Literal["parsed", "unparsed"] = "unparsed"
    reason: str = ""
    half_day: bool = False
    day_fraction: float = 1.0
    day_divisor: float = 1.0
    ambiguous: bool = False
    anchor_used: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "parsed" and self.start is not None


def half_day_divisor(half_day: bool) -> float:
    """半日口径的除数：半天 2、整日 1（对齐 facts.timeline.divisor）。"""
    return 2.0 if half_day else 1.0


def _unparsed(expr: str | None, reason: str, *, ambiguous: bool = False) -> RelativeTimeResolution:
    return RelativeTimeResolution(expr=expr, status="unparsed", reason=reason, ambiguous=ambiguous)


def _combine_half(expr: str, day: date, anchors: TimeAnchors) -> tuple[datetime, bool, float, float]:
    """把日期 + 上下午折成带时区的时刻与 0.5 天分位参数。"""
    match = _HALF_RE.search(expr)
    if match:
        half = match.group("half")
        hour = 12 if half == "下午" else 0
        return datetime.combine(day, time(hour=hour), tzinfo=BATCH_TZ), True, 0.5, 2.0
    return datetime.combine(day, time(hour=0), tzinfo=BATCH_TZ), False, 1.0, 1.0


def _resolve_month_day(expr: str, anchors: TimeAnchors, m: int, d: int) -> RelativeTimeResolution:
    years = anchors.anchor_years()
    if not years:
        return _unparsed(expr, REASON_NO_ANCHOR)

    # 候选年份覆盖锚点年 ±1：12月28日出现在 1 月批次须落到上一年
    candidates: set[date] = set()
    for year in years:
        for offset in (-1, 0, 1):
            try:
                candidates.add(date(year + offset, m, d))
            except ValueError:
                continue
    if not candidates:
        return _unparsed(expr, "歧义：无效日期")

    available_anchors = [
        (ANCHOR_HEADER, anchors.registry_header_date),
        (ANCHOR_REFERENCE, anchors.reference_time.date() if anchors.reference_time else None),
    ]
    available_anchors = [(name, value) for name, value in available_anchors if value is not None]

    # 每个锚点各自取离它最近的一年；两锚点给出不同年份则报歧义、置空
    picks: list[tuple[str, date]] = [
        (name, min(candidates, key=lambda c: (abs((c - value).days), c)))
        for name, value in available_anchors
    ]
    distinct = {picked for _, picked in picks}
    if len(distinct) > 1:
        return _unparsed(expr, f"{REASON_AMBIGUOUS}：抬头日期与批次日给出不同年份", ambiguous=True)
    chosen = picks[0][1]
    used = "+".join(name for name, _ in picks)

    start, half, fraction, divisor = _combine_half(expr, chosen, anchors)
    return RelativeTimeResolution(
        expr=expr, start=start, status="parsed", reason="", half_day=half,
        day_fraction=fraction, day_divisor=divisor, anchor_used=used,
    )


def resolve_relative_time(expr: str | None, anchors: TimeAnchors) -> RelativeTimeResolution:
    """把相对 / 半绝对时间表述解析为绝对时刻。

    返回 :class:`RelativeTimeResolution`；无锚点或歧义时 ``start=None``、
    ``status=unparsed``，调用方据此标 unparsed，不得自行补日期。
    """
    text = (expr or "").strip()
    if not text:
        return _unparsed(expr, "无时间表述")

    # 绝对时刻（ISO 风格）不需要锚点
    iso = _ISO_RE.search(text)
    if iso:
        try:
            day = date(int(iso.group("y")), int(iso.group("m")), int(iso.group("d")))
        except ValueError:
            return _unparsed(expr, "歧义：无效日期")
        start, half, fraction, divisor = _combine_half(text, day, anchors)
        if iso.group("h") is not None:
            # 原文自带时刻：优先采用，不按上下午覆盖
            hour, minute = int(iso.group("h")), int(iso.group("minute"))
            if hour > 23 or minute > 59:
                return _unparsed(expr, "歧义：无效时刻")
            start = datetime.combine(day, time(hour=hour, minute=minute), tzinfo=BATCH_TZ)
            half, fraction, divisor = False, 1.0, 1.0
        return RelativeTimeResolution(
            expr=expr, start=start, status="parsed", half_day=half,
            day_fraction=fraction, day_divisor=divisor, anchor_used="绝对日期",
        )

    # 术后第 N 天：只认登记单抬头日期作手术 / 入科锚点
    postop = _POSTOP_RE.search(text)
    if postop:
        header = anchors.registry_header_date
        if header is None:
            return _unparsed(expr, f"{REASON_NO_ANCHOR}：缺登记单抬头日期")
        n = int(postop.group("n"))
        if n < 1:
            return _unparsed(expr, "歧义：术后天数须 ≥ 1")
        day = header + timedelta(days=n - 1)
        start, half, fraction, divisor = _combine_half(text, day, anchors)
        return RelativeTimeResolution(
            expr=expr, start=start, status="parsed", half_day=half,
            day_fraction=fraction, day_divisor=divisor, anchor_used=ANCHOR_HEADER,
        )

    # 次日 / 隔日 / 第二天：日级锚点
    if _NEXT_DAY_RE.search(text):
        base = anchors.primary_date()
        if base is None:
            return _unparsed(expr, REASON_NO_ANCHOR)
        offset = 2 if "隔日" in text else 1
        day = base + timedelta(days=offset)
        start, half, fraction, divisor = _combine_half(text, day, anchors)
        return RelativeTimeResolution(
            expr=expr, start=start, status="parsed", half_day=half,
            day_fraction=fraction, day_divisor=divisor,
            anchor_used=ANCHOR_HEADER if anchors.registry_header_date else ANCHOR_REFERENCE,
        )

    if "当天" in text or "今日" in text:
        base = anchors.primary_date()
        if base is None:
            return _unparsed(expr, REASON_NO_ANCHOR)
        start, half, fraction, divisor = _combine_half(text, base, anchors)
        return RelativeTimeResolution(
            expr=expr, start=start, status="parsed", half_day=half,
            day_fraction=fraction, day_divisor=divisor,
            anchor_used=ANCHOR_HEADER if anchors.registry_header_date else ANCHOR_REFERENCE,
        )

    # 数日后：无法确定具体天数，按歧义拒判
    if "数日后" in text or "数天" in text:
        return _unparsed(expr, f"{REASON_AMBIGUOUS}：数日后无法确定具体天数", ambiguous=True)

    # M月D日（可带上下午）
    md = _MONTH_DAY_RE.search(text)
    if md:
        return _resolve_month_day(text, anchors, int(md.group("m")), int(md.group("d")))

    # 剩下无法识别：宁可置空，不猜测
    return _unparsed(expr, f"{REASON_AMBIGUOUS}：无法识别的时间表述", ambiguous=True)
