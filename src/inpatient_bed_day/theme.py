"""令牌唯一取值来源：终端（rich）与导出包（xlsx）共用同一套设计令牌。

产品只有两个渲染面：终端差异表（主角屏）与导出的 xlsx 导出包。两者必须
长得像同一个系统 —— 所以颜色、字号、间距、圆角、动效时长一律走
``design-system/default/tokens.json``，本模块是**唯一**读取口。

规矩：

* 本文件内**不出现**裸色值 / 裸字号 / 裸时长（除 ``0``、``1px``、``100%``），
  色值全部来自令牌文件；改色只改 ``design-system/default/tokens.json``。
* 状态**不靠颜色单独承载**：每个状态同时给文字与文本符号
  （``×`` 命中 / ``√`` 未命中 / ``▲`` 待确认 / ``■`` 说明），色盲也能读。
* 终端降级：``NO_COLOR`` 环境变量、非 TTY、或调用方显式传 ``plain=True`` 时，
  一律走无色纯文本，颜色不参与语义表达。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable

__all__ = [
    "ThemeError",
    "TOKENS",
    "TOKEN_PATH",
    "COLOR",
    "TINT",
    "FONT",
    "TEXT",
    "SPACE",
    "RADIUS",
    "SHADOW",
    "DURATION",
    "EASING",
    "TERMINAL",
    "SEMANTIC_ROLES",
    "STATUS_SEMANTIC",
    "STATUS_SYMBOL",
    "color",
    "tint",
    "rich_style",
    "rich_markup",
    "xlsx_fill",
    "xlsx_font",
    "status_semantic",
    "status_symbol",
    "status_label",
    "supports_color",
    "font_stack",
]

TOKEN_RELPATH = Path("design-system") / "default" / "tokens.json"

#: 语义四色（正常 / 警告 / 错误 / 信息），不得挪用为装饰色
SEMANTIC_ROLES: tuple[str, ...] = ("success", "warning", "danger", "info")

#: 业务状态 → 语义色。状态本身另带文字与符号，颜色只是加强。
STATUS_SEMANTIC: dict[str, str] = {
    "命中": "danger",
    "未命中": "success",
    "口径待定": "warning",
    "证据不足": "warning",
    "暂算": "info",
    "已闭合": "success",
    "未闭合": "info",
    "异常": "danger",
}

#: 业务状态 → 终端文本符号（emoji 不得作图标）
STATUS_SYMBOL: dict[str, str] = {
    "命中": "×",
    "未命中": "√",
    "口径待定": "▲",
    "证据不足": "▲",
    "暂算": "■",
    "已闭合": "√",
    "未闭合": "■",
    "异常": "×",
}


class ThemeError(RuntimeError):
    """令牌文件缺失或损坏。排查：令牌路径、JSON 语法、字段是否齐全。"""


def _candidate_token_paths() -> list[Path]:
    """按优先级列出令牌文件候选路径。

    1. 环境变量 ``BEDDAY_TOKENS_PATH``（院内部署可指向只读挂载的令牌文件）；
    2. 包源码上溯两级到项目根（``src/inpatient_bed_day`` → 项目根）；
    3. 当前工作目录（从项目根直接跑 CLI 时）。
    """
    candidates: list[Path] = []
    env_path = os.environ.get("BEDDAY_TOKENS_PATH")
    if env_path:
        candidates.append(Path(env_path).expanduser())
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidates.append(parent / TOKEN_RELPATH)
    candidates.append(Path.cwd() / TOKEN_RELPATH)
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in candidates:
        resolved = path if path.is_absolute() else (Path.cwd() / path)
        if resolved not in seen:
            seen.add(resolved)
            unique.append(resolved)
    return unique


def _load_tokens() -> tuple[dict[str, Any], Path]:
    tried: list[str] = []
    for path in _candidate_token_paths():
        tried.append(str(path))
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ThemeError(
                f"令牌文件无法解析：{path}｜{exc}｜"
                "排查：确认文件为 UTF-8 合法 JSON，或用 BEDDAY_TOKENS_PATH 指定可用副本"
            ) from exc
        missing = [key for key in ("color", "tint", "font", "text", "space") if key not in payload]
        if missing:
            raise ThemeError(
                f"令牌文件缺字段 {missing}：{path}｜"
                "排查：design-system/default/tokens.json 需含 color/tint/font/text/space 五组"
            )
        return payload, path
    raise ThemeError(
        "找不到设计令牌文件（design-system/default/tokens.json）｜"
        f"已尝试：{', '.join(tried[:5])}｜"
        "排查：确认项目根存在 design-system/default/tokens.json，"
        "或设置 BEDDAY_TOKENS_PATH 指向令牌文件"
    )


TOKENS, TOKEN_PATH = _load_tokens()

COLOR: dict[str, str] = TOKENS["color"]
TINT: dict[str, str] = TOKENS["tint"]
FONT: dict[str, str] = TOKENS["font"]
TEXT: dict[str, str] = TOKENS["text"]
SPACE: dict[str, str] = TOKENS["space"]
RADIUS: dict[str, str] = TOKENS["radius"]
SHADOW: dict[str, str] = TOKENS["shadow"]
DURATION: dict[str, str] = TOKENS["duration"]
EASING: dict[str, str] = TOKENS["easing"]
TERMINAL: dict[str, str] = TOKENS["terminal"]


def color(name: str) -> str:
    """取语义色 / 中性色；未知名直接报错，避免静默画成默认色。"""
    try:
        return COLOR[name]
    except KeyError:
        raise ThemeError(
            f"令牌里没有颜色 {name!r}｜可用：{', '.join(sorted(COLOR))}"
        ) from None


def tint(name: str) -> str:
    """取语义色浅底（导出 xlsx 底纹）。"""
    try:
        return TINT[name]
    except KeyError:
        raise ThemeError(
            f"令牌里没有底纹色 {name!r}｜可用：{', '.join(sorted(TINT))}"
        ) from None


def font_stack() -> str:
    """中文系统字体栈（导出 HTML / 报表说明用）。"""
    return FONT["sans"]


def rich_style(semantic: str, *, bold: bool = False) -> str:
    """生成 rich 样式串，如 ``bold`` + 该语义色的令牌值（色值只从令牌取）。"""
    weight = "bold " if bold else ""
    return f"{weight}{color(semantic)}"


def rich_markup(text: str, semantic: str, *, bold: bool = False) -> str:
    """把一段文字包上 rich 颜色标记。"""
    style = rich_style(semantic, bold=bold)
    return f"[{style}]{text}[/]"


def _argb(hex_color: str) -> str:
    """6 位 hex → openpyxl 用的 8 位 ARGB（不透明）。"""
    value = hex_color.lstrip("#").upper()
    if len(value) == 6:
        return "FF" + value
    return value


def xlsx_fill(semantic: str):
    """导出 xlsx 的底纹填充（openpyxl PatternFill），语义色浅底。"""
    from openpyxl.styles import PatternFill

    return PatternFill(fill_type="solid", start_color=_argb(tint(semantic)), end_color=_argb(tint(semantic)))


def xlsx_font(semantic: str, *, bold: bool = False):
    """导出 xlsx 的字体色（与终端同一套语义色）。"""
    from openpyxl.styles import Font

    return Font(color=_argb(color(semantic)), bold=bold)


def status_semantic(status: str) -> str:
    """业务状态 → 语义色名；未知状态按 info 处理（不猜违规）。"""
    return STATUS_SEMANTIC.get(status, "info")


def status_symbol(status: str) -> str:
    """业务状态 → 终端文本符号；未知状态用中性符号。"""
    return STATUS_SYMBOL.get(status, TERMINAL["symbol-note"])


def status_label(status: str) -> str:
    """状态的可读标签：符号 + 文字，颜色只是加强（WCAG 1.4.1）。"""
    return f"{status_symbol(status)} {status}"


def supports_color(stream: Any = None) -> bool:
    """终端是否可着色。

    ``NO_COLOR`` 环境变量、``TERM=dumb``、非 TTY 一律返回 False，
    调用方据此走无色纯文本路径（终端降级等价于 Web 的 prefers-reduced-motion）。
    """
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM", "").lower() == "dumb":
        return False
    target = stream if stream is not None else None
    isatty = getattr(target, "isatty", None)
    if isatty is None:
        return False
    try:
        return bool(isatty())
    except ValueError:  # 关闭的流
        return False


def semantic_roles() -> Iterable[str]:
    """语义四色名（供导出包首页口径说明枚举）。"""
    return SEMANTIC_ROLES
