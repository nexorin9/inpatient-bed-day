"""令牌契约测试：令牌文件是唯一色值来源，终端与导出包共用同一套语义四色。

这些断言守住三条不变量：
1. ``design-system/default/tokens.json`` 存在且含基线要求的五组令牌；
2. 语义四色齐全、浅底一整套，xlsx 底纹与终端色值出自同一份令牌；
3. ``src/`` 下不出现裸色值（色值只许在令牌文件里）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from inpatient_bed_day import theme

PROJECT_ROOT = Path(theme.TOKEN_PATH).parents[2]
SRC_DIR = PROJECT_ROOT / "src"

HEX_RE = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b")


def test_tokens_json_exists_and_has_baseline_groups() -> None:
    assert theme.TOKEN_PATH.is_file()
    payload = json.loads(theme.TOKEN_PATH.read_text(encoding="utf-8"))
    for group in ("color", "tint", "font", "text", "space", "radius", "shadow", "duration"):
        assert group in payload, f"令牌缺 {group} 组"


def test_semantic_four_colors_present() -> None:
    for role in ("success", "warning", "danger", "info"):
        assert role in theme.COLOR
        assert role in theme.TINT, f"{role} 缺浅底令牌（导出 xlsx 底纹要用）"
        assert HEX_RE.fullmatch(theme.color(role))
        assert HEX_RE.fullmatch(theme.tint(role))


def test_motion_durations_are_four_tiers() -> None:
    assert set(theme.DURATION) == {"1", "2", "3", "4"}
    assert [theme.DURATION[key] for key in ("1", "2", "3", "4")] == [
        "120ms",
        "180ms",
        "240ms",
        "320ms",
    ]


def test_font_stack_is_chinese_system_stack() -> None:
    stack = theme.font_stack()
    assert "PingFang SC" in stack
    assert "Microsoft YaHei" in stack
    assert "http" not in stack, "院内网出不去，不加载联网字体"
    assert theme.FONT["mono"]


def test_status_encodes_text_symbol_and_color() -> None:
    """状态必须三重编码：颜色不单独承载含义（WCAG 1.4.1）。"""
    for status in ("命中", "未命中", "口径待定", "证据不足", "暂算"):
        label = theme.status_label(status)
        assert status in label
        assert theme.status_symbol(status) in label
        assert theme.status_semantic(status) in theme.SEMANTIC_ROLES


def test_unknown_color_raises_instead_of_silently_defaulting() -> None:
    with pytest.raises(theme.ThemeError):
        theme.color("no-such-token")
    with pytest.raises(theme.ThemeError):
        theme.tint("no-such-token")


def test_xlsx_fill_and_font_come_from_same_tokens() -> None:
    fill = theme.xlsx_fill("danger")
    font = theme.xlsx_font("danger")
    assert fill.start_color.rgb.endswith(theme.tint("danger").lstrip("#").upper())
    assert font.color.rgb.endswith(theme.color("danger").lstrip("#").upper())


def test_no_color_env_disables_terminal_color(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    assert theme.supports_color() is False


def test_src_has_no_bare_color_values() -> None:
    """色值只许存在于令牌文件，业务代码一律走 theme。"""
    offenders: list[str] = []
    for path in SRC_DIR.rglob("*.py"):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if HEX_RE.search(line):
                offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{lineno}")
    assert not offenders, f"src/ 出现裸色值：{offenders}"


def test_tokens_css_and_json_agree_on_palette() -> None:
    """css 与 json 是同一套令牌的两种表述，不允许各说各话。"""
    css = (PROJECT_ROOT / "design-system" / "default" / "tokens.css").read_text(
        encoding="utf-8"
    )
    for name in ("primary", "danger", "warning", "success", "info"):
        token = theme.color(name)
        assert f"--color-{name}: {token};" in css, f"tokens.css 缺 --color-{name}"
