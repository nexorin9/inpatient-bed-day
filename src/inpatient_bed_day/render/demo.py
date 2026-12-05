"""三屏灰度骨架的编排：模式判定 + 逐屏渲染。

**模式判定（终端降级）**：``--plain`` 显式指定、``NO_COLOR``、``TERM=dumb``、非 TTY
一律走无色纯文本；``BEDDAY_FORCE_COLOR=1`` 可强制着色（CI 里截终端输出、
核对 ANSI 码时用）。着色与否只影响**怎么画**，不影响**画什么**——
三屏的信息架构在两种模式下完全一致。

三态容器由 ``--state`` 触发（加载 / 空 / 错）：三屏各占一个容器位置，
文案与下一步动作见 ``states.py``。
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Any

from ..theme import rich_style, supports_color
from . import plain as plain_view
from . import rich_view
from .samples import SAMPLE_BANNER, demo_diff_table, demo_evidence, demo_summary
from .states import READY, state_slot

__all__ = [
    "RenderMode",
    "render_demo",
    "resolve_mode",
]

#: 强制着色开关（CI 截终端输出 / 核对 ANSI 码时用）
FORCE_COLOR_ENV = "BEDDAY_FORCE_COLOR"


@dataclass(frozen=True)
class RenderMode:
    """渲染模式：``kind`` 是 ``rich`` 或 ``plain``。"""

    kind: str
    force_terminal: bool = False

    @property
    def is_rich(self) -> bool:
        return self.kind == "rich"


def resolve_mode(plain: bool = False, stream: Any = None) -> RenderMode:
    """判定本次渲染走着色还是无色。"""
    if plain:
        return RenderMode(kind="plain")
    if os.environ.get(FORCE_COLOR_ENV):
        return RenderMode(kind="rich", force_terminal=True)
    target = stream if stream is not None else sys.stdout
    if supports_color(target):
        return RenderMode(kind="rich")
    return RenderMode(kind="plain")


def render_demo(
    *,
    plain: bool = False,
    stream: Any = None,
    state: str = READY,
    rows_per_page: int = 12,
) -> RenderMode:
    """打印三屏灰度骨架：批次摘要 → 差异表 → 依据片段。

    ``state`` 为 ``ready`` 时三屏各按自身信息架构渲染；
    为加载 / 空 / 错时，三屏各落自己的三态容器位置。
    返回实际使用的渲染模式，便于调用方与测试核对。
    """
    target = stream if stream is not None else sys.stdout
    mode = resolve_mode(plain=plain, stream=target)

    summary = demo_summary()
    diff_table = demo_diff_table()
    evidence = demo_evidence()

    summary_slot = state_slot("summary", state)
    table_slot = state_slot("diff_table", state)
    evidence_slot = state_slot("evidence", state)

    if mode.is_rich:
        console = rich_view.make_console(target, force_terminal=mode.force_terminal)
        console.print(f"[{rich_style('muted-foreground')}]{SAMPLE_BANNER}[/]")
        rich_view.render_summary_rich(console, summary, summary_slot)
        rich_view.render_diff_table_rich(console, diff_table, table_slot, rows_per_page)
        rich_view.render_evidence_rich(console, evidence, evidence_slot)
        return mode

    blocks: list[str] = [SAMPLE_BANNER, ""]
    blocks.extend(plain_view.render_summary_plain(summary, summary_slot))
    blocks.append("")
    blocks.extend(plain_view.render_diff_table_plain(diff_table, table_slot, rows_per_page))
    blocks.append("")
    blocks.extend(plain_view.render_evidence_plain(evidence, evidence_slot))
    print("\n".join(blocks), file=target)
    return mode
