"""着色渲染（rich）：三屏 + 三态容器。

颜色、符号、层级一律走 ``theme`` 令牌，本模块**不写裸色值**：

* 差值列按正负着色（正数 = 错误色，零与负数 = 正常色）；
* 判定列「文字 + 符号 + 颜色」三重编码，颜色不单独承载含义；
* 数字列右对齐（终端用等宽列承载 tabular-nums），表头随分页重复。

一屏一个主角：批次摘要里只有「差异条数」带边框强调，其余指标同权重。
"""

from __future__ import annotations

from typing import Any

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from ..theme import rich_markup, rich_style, status_label, status_semantic
from .screens import (
    MODEL_STATE_SEMANTIC,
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
    "FOCUS_MARK",
    "make_console",
    "render_diff_table_rich",
    "render_evidence_rich",
    "render_state_rich",
    "render_summary_rich",
]

#: 焦点行标记（几何符号，非 emoji）
FOCUS_MARK = "▸"


def make_console(stream: Any = None, *, force_terminal: bool = False) -> Console:
    """建一个终端控制台：高亮关闭（不让 rich 擅自上色），宽字符正常。"""
    return Console(
        file=stream,
        highlight=False,
        force_terminal=force_terminal,
        soft_wrap=False,
        # 令牌里存的是精确 6 位 hex，终端着色必须输出对应的 24 位真彩序列
        # （38;2;r;g;b），不能让 rich 在捕获流下自动降级成 256 色近似值——
        # 那样终端看到的颜色就和令牌不再一致，违背「令牌唯一真源」。
        color_system="truecolor",
    )


def render_state_rich(console: Console, slot: StateSlot) -> None:
    """三态容器的着色渲染：状态 + 现状 + 下一步。"""
    body = Table.grid(padding=(0, 1))
    body.add_column()
    body.add_row(f"[{rich_style(slot.semantic, bold=True)}]{slot.symbol} {slot.headline}[/]")
    body.add_row(f"[{rich_style('muted-foreground')}]{slot.hint}[/]")
    body.add_row(
        f"[{rich_style('info')}]下一步：[/][{rich_style('muted-foreground')}]{slot.action}[/]"
    )
    console.print(
        Panel(
            body,
            title=f"[{rich_style('primary', bold=True)}]{screen_title(slot.screen)}[/]",
            border_style=rich_style(slot.semantic),
            padding=(1, 2),
        )
    )


def render_summary_rich(
    console: Console,
    screen: SummaryScreen,
    slot: StateSlot | None = None,
) -> None:
    """批次摘要屏（着色）。"""
    if slot is not None:
        render_state_rich(console, slot)
        return

    console.print(f"[{rich_style('primary', bold=True)}]{screen.title}[/]")

    fields = Table.grid(padding=(0, 2))
    fields.add_column(style=rich_style("muted-foreground"))
    fields.add_column()
    fields.add_row("批次标识", screen.batch_id)
    fields.add_row("批次参考时点", screen.reference_time)
    fields.add_row("口径版本", screen.policy_version)
    fields.add_row(
        "模型状态",
        f"[{rich_style(MODEL_STATE_SEMANTIC.get(screen.model_state, 'info'))}]"
        f"{MODEL_STATE_SYMBOL.get(screen.model_state, '■')} {screen.model_state}[/]"
        f"[{rich_style('muted-foreground')}]（{screen.model_state_note}）[/]",
    )
    console.print(fields)

    focus = screen.focus_metric
    others = [metric for metric in screen.metrics if not metric.emphasis]
    if focus is not None:
        # 这一屏唯一的主角：单独一块、带边框、值加粗上主色。
        console.print(
            Panel(
                f"[{rich_style('primary', bold=True)}]{focus.value}[/]"
                f"[{rich_style('muted-foreground')}]　{focus.label}[/]",
                border_style=rich_style("primary"),
                padding=(0, 2),
                expand=False,
            )
        )
    if others:
        row = Table.grid(padding=(0, 3))
        for _ in others:
            row.add_column()
        cells: list[str] = []
        for metric in others:
            cells.append(
                f"[{rich_style('muted-foreground')}]{metric.label}[/]\n{metric.value}"
            )
        row.add_row(*cells)
        console.print(row)


def render_diff_table_rich(
    console: Console,
    screen: DiffTableScreen,
    slot: StateSlot | None = None,
    rows_per_page: int = 12,
) -> None:
    """差异表屏（着色）：粘性表头随分页重复，焦点行前置标记并加粗。"""
    if slot is not None:
        render_state_rich(console, slot)
        return

    console.print(f"[{rich_style('primary', bold=True)}]{screen.title}[/]")
    pages = paginate(screen.rows, rows_per_page)
    global_index = 0
    for page_index, page in enumerate(pages, start=1):
        if len(pages) > 1:
            console.print(
                f"[{rich_style('muted-foreground')}]{screen.title}　第 {page_index} / {len(pages)} 页[/]"
            )
        table = Table(
            box=box.SIMPLE_HEAD,
            show_header=True,
            header_style=rich_style("primary", bold=True),
            pad_edge=False,
        )
        table.add_column("住院号")
        table.add_column("费用项目")
        table.add_column("账期")
        table.add_column("计费天数", justify="right")
        table.add_column("还原占床天数", justify="right")
        table.add_column("差值天数", justify="right")
        table.add_column("判定")
        table.add_column("依据行号")
        for row in page:
            focused = global_index == screen.focus_index
            global_index += 1
            marker = f"{FOCUS_MARK} " if focused else ""
            row_style = rich_style("primary", bold=True) if focused else ""
            diff_semantic = "danger" if row.diff_days > 0 else "success"
            table.add_row(
                f"{marker}{row.encounter_no}",
                row.fee_item_name,
                row.period,
                format_days(row.billed_days),
                format_days(row.restored_days),
                rich_markup(format_diff(row.diff_days), diff_semantic, bold=row.diff_days > 0),
                rich_markup(status_label(row.verdict), status_semantic(row.verdict)),
                row.basis_rows,
                style=row_style,
            )
        console.print(table)


def render_evidence_rich(
    console: Console,
    screen: EvidenceScreen,
    slot: StateSlot | None = None,
) -> None:
    """依据片段屏（着色）：判定依据 + 出处链 + 当时那版事实的四时间窗。"""
    if slot is not None:
        render_state_rich(console, slot)
        return

    body = Table.grid(padding=(0, 1))
    body.add_column(style=rich_style("muted-foreground"))
    body.add_column()
    body.add_row(
        "判定规则",
        f"[{rich_style('primary', bold=True)}]{screen.rule_id}[/]　{screen.clause}",
    )
    body.add_row("依据原文", f"「{screen.quote}」")
    body.add_row("口径版本", screen.policy_version)

    chain = Table(box=box.SIMPLE_HEAD, show_header=True, header_style=rich_style("primary", bold=True))
    chain.add_column("步骤")
    chain.add_column("位置")
    chain.add_column("出处")
    chain.add_column("原文片段")
    for step in screen.steps:
        chain.add_row(
            str(step.index),
            step.label,
            f"[{rich_style('info')}]{step.ref}[/]",
            f"[{rich_style('muted-foreground')}]{step.excerpt}[/]",
        )

    windows = Table(box=box.SIMPLE_HEAD, show_header=True, header_style=rich_style("primary", bold=True))
    for name, _ in screen.windows:
        windows.add_column(name)
    windows.add_row(*[value for _, value in screen.windows])

    console.print(
        Panel(
            body,
            title=f"[{rich_style('primary', bold=True)}]{screen.title}[/]",
            border_style=rich_style("primary"),
            padding=(1, 2),
        )
    )
    console.print(
        Panel(
            chain,
            title=f"[{rich_style('primary', bold=True)}]出处链[/]",
            border_style=rich_style("border-strong"),
            padding=(1, 2),
        )
    )
    console.print(
        Panel(
            windows,
            title=f"[{rich_style('primary', bold=True)}]当时那版事实的时间窗[/]",
            border_style=rich_style("border-strong"),
            padding=(1, 2),
        )
    )
