"""无色纯文本渲染：三屏 + 三态容器。

``--plain`` / ``NO_COLOR`` / 非 TTY 时走这里：只有文字与文本符号，
**没有任何 ANSI 转义序列**，排班机与 CI 里跑批不会喷一屏控制码。
状态仍带符号与文字，信息不丢（终端降级等价于 Web 的 prefers-reduced-motion）。

中文是全角字符，按字符数补空格会错位，因此这里按**显示宽度**
（East Asian Wide / Fullwidth 记 2 列）补空格，表格才对得齐。
"""

from __future__ import annotations

import unicodedata
from typing import Sequence

from ..theme import TERMINAL, status_symbol
from .screens import (
    MODEL_STATE_SYMBOL,
    DiffTableScreen,
    EvidenceScreen,
    SummaryScreen,
    format_days,
    format_diff,
    paginate,
)
from .states import StateSlot, screen_title

__all__ = [
    "display_width",
    "pad",
    "render_evidence_plain",
    "render_state_plain",
    "render_summary_plain",
    "render_diff_table_plain",
]

#: 焦点行标记（几何符号，非 emoji）
FOCUS_MARK = "▸"

#: 表格列之间的间隔
COLUMN_GAP = "  "


def display_width(text: str) -> int:
    """文本在等宽终端里占几列（全角字符记 2 列）。"""
    width = 0
    for char in text:
        if unicodedata.east_asian_width(char) in ("W", "F"):
            width += 2
        else:
            width += 1
    return width


def pad(text: str, width: int, *, align: str = "left") -> str:
    """按显示宽度补空格；``align="right"`` 右对齐（数字列用）。"""
    gap = max(0, width - display_width(text))
    if align == "right":
        return " " * gap + text
    return text + " " * gap


def _rule(title: str, width: int = 72) -> str:
    """屏标题分隔行（纯文本，用 ASCII 线，不依赖任何控制码）。"""
    head = f"-- {title} "
    return head + "-" * max(0, width - display_width(head))


def _field(label: str, value: str, width: int = 14) -> str:
    """键值行：标签定宽，值紧随其后。"""
    return f"{pad(label, width)}{value}"


def _table(
    header: Sequence[str],
    rows: Sequence[Sequence[str]],
    aligns: Sequence[str],
) -> list[str]:
    """按显示宽度对齐的纯文本表格：表头 + 分隔线 + 数据行。"""
    widths = [display_width(name) for name in header]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], display_width(cell))
    lines = [
        COLUMN_GAP.join(
            pad(name, widths[index], align=aligns[index]) for index, name in enumerate(header)
        ).rstrip()
    ]
    lines.append(COLUMN_GAP.join("-" * size for size in widths))
    for row in rows:
        lines.append(
            COLUMN_GAP.join(
                pad(cell, widths[index], align=aligns[index]) for index, cell in enumerate(row)
            ).rstrip()
        )
    return lines


def render_state_plain(slot: StateSlot) -> list[str]:
    """三态容器的纯文本渲染：状态 + 现状 + 下一步。"""
    return [
        _rule(f"{screen_title(slot.screen)} · {slot.headline}"),
        f"{slot.symbol} {slot.headline}",
        f"  {slot.hint}",
        f"  下一步：{slot.action}",
    ]


def render_summary_plain(screen: SummaryScreen, slot: StateSlot | None = None) -> list[str]:
    """批次摘要屏（纯文本）。"""
    if slot is not None:
        return render_state_plain(slot)

    lines = [_rule(screen.title)]
    lines.append(_field("批次标识", screen.batch_id))
    lines.append(_field("批次参考时点", screen.reference_time))
    lines.append(_field("口径版本", screen.policy_version))
    lines.append(
        _field(
            "模型状态",
            f"{MODEL_STATE_SYMBOL.get(screen.model_state, TERMINAL['symbol-note'])} "
            f"{screen.model_state}（{screen.model_state_note}）",
        )
    )
    lines.append("")
    # 差异条数是这一屏唯一被强调的数字，单独成块；其余指标同权重并列。
    for metric in screen.metrics:
        if metric.emphasis:
            lines.append(_field(metric.label, str(metric.value), width=12))
            lines.append("")
    for metric in screen.metrics:
        if not metric.emphasis:
            lines.append(_field(metric.label, str(metric.value), width=12))
    return lines


def render_diff_table_plain(
    screen: DiffTableScreen,
    slot: StateSlot | None = None,
    rows_per_page: int = 12,
) -> list[str]:
    """差异表屏（纯文本）：粘性表头随分页重复，数字列右对齐。"""
    if slot is not None:
        return render_state_plain(slot)

    lines = [_rule(screen.title)]
    aligns = ["left", "left", "left", "right", "right", "right", "left", "left"]
    pages = paginate(screen.rows, rows_per_page)
    global_index = 0
    for page_index, page in enumerate(pages, start=1):
        if len(pages) > 1:
            lines.append(f"第 {page_index} / {len(pages)} 页")
        body: list[list[str]] = []
        for row in page:
            marker = FOCUS_MARK if global_index == screen.focus_index else ""
            global_index += 1
            body.append(
                [
                    f"{marker} {row.encounter_no}".strip(),
                    row.fee_item_name,
                    row.period,
                    format_days(row.billed_days),
                    format_days(row.restored_days),
                    format_diff(row.diff_days),
                    f"{status_symbol(row.verdict)} {row.verdict}",
                    row.basis_rows,
                ]
            )
        lines.extend(_table(screen.columns, body, aligns))
    return lines


def render_evidence_plain(screen: EvidenceScreen, slot: StateSlot | None = None) -> list[str]:
    """依据片段屏（纯文本）：判定依据 + 出处链 + 当时那版事实的四时间窗。"""
    if slot is not None:
        return render_state_plain(slot)

    lines = [_rule(screen.title)]
    lines.append(_field("判定规则", f"{screen.rule_id}　{screen.clause}"))
    lines.append(_field("依据原文", f"「{screen.quote}」"))
    lines.append("")
    lines.append("出处链：")
    for step in screen.steps:
        lines.append(f"  {step.index}. {step.label}　{step.ref}")
        lines.append(f"     原文：{step.excerpt}")
    lines.append("")
    lines.append("当时那版事实的时间窗：")
    for name, value in screen.windows:
        lines.append(_field(name, value, width=16))
    lines.append(_field("口径版本", screen.policy_version))
    return lines
