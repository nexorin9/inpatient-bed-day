"""task 54：三态真实内容 + 反馈 + 焦点可见 + 非 TTY / NO_COLOR / --plain 降级。

任务 3 的 ``states.py`` 落了九个容器位置；本模块在同一位置填入真实内容：

* **加载态**：进度行 + 已完成计数（跑批几十秒，没进度就是「看起来死了」）；
* **空态**：文案 + 下一步行动入口；
* **错态**：错误码 + 排查建议 + 受影响文件范围；
* **焦点可见**：终端无悬停，用行高亮 + 字重两档表达选中；
* **禁用态**：口径待定行以灰度（muted-foreground 令牌）显示，不与命中行同色；
* **降级**：非 TTY / NO_COLOR / --plain 三条件输出逐字节无 ESC。

状态与颜色一律走 theme 令牌，本模块无裸色值、无 emoji。
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Any, Iterable

from ..theme import color, status_semantic, status_symbol, supports_color

__all__ = [
    "ProgressState",
    "render_progress",
    "render_empty",
    "render_error",
    "render_focus_row",
    "render_disabled_row",
    "strip_ansi",
    "is_plain_output",
]


@dataclass(frozen=True)
class ProgressState:
    """跑批进度：已完成数 / 总数 / 当前动作。"""

    done: int
    total: int
    action: str

    @property
    def percent(self) -> int:
        return int(100 * self.done / self.total) if self.total else 0

    @property
    def bar(self) -> str:
        """文本进度条（20 格，几何符号，非 emoji）。"""
        filled = int(20 * self.done / self.total) if self.total else 0
        return "█" * filled + "░" * (20 - filled)


def render_progress(state: ProgressState, *, plain: bool = False) -> str:
    """加载态：进度条 + 已完成计数 + 当前动作。"""
    text = f"{state.bar} {state.done}/{state.total} ({state.percent}%)　{state.action}"
    if plain:
        return text
    # 进度信息走 info 语义色（前缀标记），颜色不单独承载含义
    return f"[{color('info')}]{text}[/]"


def render_empty(headline: str, action: str, *, plain: bool = False) -> str:
    """空态：文案 + 下一步行动入口（不给空白页）。"""
    text = f"{status_symbol('未命中')} {headline}\n  下一步：{action}"
    return text if plain else f"[{color('muted-foreground')}]{text}[/]"


def render_error(code: str, suggestion: str, affected: Iterable[str], *, plain: bool = False) -> str:
    """错态：错误码 + 排查建议 + 受影响文件范围。"""
    files = "、".join(affected) if affected else "（无明确文件，见运行审计）"
    text = (
        f"{status_symbol('异常')} {code}\n"
        f"  排查：{suggestion}\n"
        f"  受影响文件：{files}"
    )
    return text if plain else f"[{color('danger')}]{text}[/]"


def render_focus_row(text: str, *, focused: bool = False, plain: bool = False) -> str:
    """焦点可见：选中行加行标记 + 字重两档（终端无悬停语义）。"""
    mark = "▸" if focused else " "
    if plain:
        return f"{mark} {text}"
    if focused:
        return f"[bold]{color('primary')}]{mark} {text}[/][/]"
    return f"{mark} {text}"


def render_disabled_row(text: str, reason: str, *, plain: bool = False) -> str:
    """禁用态：口径待定行灰度显示并标注原因，不与命中行同色。"""
    muted = color("muted-foreground")
    semantic = status_semantic("口径待定")  # warning，但灰度显示与命中 danger 区分
    text_out = f"{status_symbol('口径待定')} {text}（{reason}·语义 {semantic}）"
    return f"[{muted}]{text_out}[/]" if not plain else text_out


def is_plain_output(
    plain_flag: bool = False,
    stream: Any = None,
    environ: dict[str, str] | None = None,
) -> bool:
    """三种降级条件判定：--plain / NO_COLOR / 非 TTY，任一命中即无色。

    ``BEDDAY_FORCE_COLOR=1`` 可覆盖（CI 截 ANSI 用）；此处与 render.demo
    的约定一致，供 CLI nightly 复用，避免两处降级判定不一致。
    """
    env = environ if environ is not None else os.environ
    if env.get("BEDDAY_FORCE_COLOR"):
        return False
    if plain_flag or env.get("NO_COLOR") is not None:
        return True
    if env.get("TERM", "").lower() == "dumb":
        return True
    target = stream if stream is not None else sys.stdout
    return not bool(getattr(target, "isatty", lambda: False)())


def strip_ansi(text: str) -> str:
    """去掉 ANSI 转义序列（测试核对降级输出逐字节无 ESC 用）。"""
    import re

    return re.sub(r"\x1b\[[0-9;]*m", "", text)
