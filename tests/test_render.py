"""终端三屏灰度骨架的回归：信息架构、降级、着色与三态容器。

覆盖本任务必须成立的几件事：

1. ``render-demo`` 三屏各打印一次（批次摘要 / 差异表 / 依据片段）；
2. ``--plain`` 与非 TTY 都走无色纯文本，**输出里没有 ANSI 转义序列**；
3. 着色模式按令牌语义上色：正差值走错误色，零与负差值走正常色；
4. 焦点行有标记、粘性表头随分页重复、数字列右对齐；
5. 三态（加载 / 空 / 错）容器位置三屏各有一个，且带下一步动作；
6. 渲染层代码里没有裸色值，颜色只来自令牌。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from inpatient_bed_day.cli import render_demo_cmd
from inpatient_bed_day.render import plain
from inpatient_bed_day.render.states import STATES

ANSI_RE = re.compile(r"\x1b\[")

RENDER_DIR = Path(__file__).parent.parent / "src" / "inpatient_bed_day" / "render"


def _run(*args: str) -> str:
    result = CliRunner().invoke(render_demo_cmd, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def _end_column(line: str, needle: str) -> int:
    """某段文字在行内结束于第几列（按显示宽度算）。"""
    index = line.rindex(needle)
    return plain.display_width(line[: index + len(needle)])


def test_三屏各打印一次() -> None:
    output = _run("--plain")
    assert output.count("住院按日计费天数核算 · 批次摘要") == 1
    assert output.count("差异表 · 本批按日计费项目天数差异") == 1
    assert output.count("依据片段 · ENC-DEMO-001 床位费（按日）") == 1


def test_plain模式无ANSI转义序列() -> None:
    output = _run("--plain")
    assert ANSI_RE.search(output) is None


def test_非TTY自动降级为无色纯文本() -> None:
    """不加 --plain 也不带强制着色开关时，管道输出必须已经降级。"""
    output = _run()
    assert ANSI_RE.search(output) is None
    assert "批次摘要" in output


def test_着色模式按令牌上色(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BEDDAY_FORCE_COLOR", "1")
    output = _run()
    assert ANSI_RE.search(output) is not None
    # 正差值 = 错误色（#B42318 → 180,35,24）；零与负差值 = 正常色（#067647 → 6,118,71）
    assert "38;2;180;35;24" in output
    assert "38;2;6;118;71" in output
    # 表头走主色（#1E3A5F → 30,58,95）
    assert "38;2;30;58;95" in output


def test_焦点行有标记且只有一行有() -> None:
    output = _run("--plain")
    marked = [line for line in output.splitlines() if "▸" in line]
    assert len(marked) == 1
    assert "ENC-DEMO-001" in marked[0]


def test_粘性表头随分页重复() -> None:
    output = _run("--plain", "--rows-per-page", "2")
    # 4 行样例 / 每页 2 行 = 2 页，表头各出现一次
    assert output.count("住院号") == 2
    assert "第 1 / 2 页" in output and "第 2 / 2 页" in output


def test_数字列右对齐() -> None:
    output = _run("--plain")
    header = next(line for line in output.splitlines() if line.startswith("住院号"))
    row = next(
        line
        for line in output.splitlines()
        if "床位费（按日）" in line and "ENC-DEMO-001" in line
    )
    # 「计费天数」表头与该行数值右边缘同列
    assert _end_column(header, "计费天数") == _end_column(row, "13")
    # 「差值天数」同理
    assert _end_column(header, "差值天数") == _end_column(row, "+3")


@pytest.mark.parametrize("state", ["loading", "empty", "error"])
def test_三态容器三屏各占一位(state: str) -> None:
    output = _run("--plain", "--state", state)
    # 三屏各自的容器都在，且都带下一步动作
    for title in ("批次摘要", "差异表", "依据片段"):
        assert f"{title} · " in output
    assert output.count("下一步：") == 3
    # 有数据的内容此时不该出现（三态容器占位，不是空屏）
    assert "ENC-DEMO-001" not in output


def test_ready态三屏都有数据() -> None:
    output = _run("--plain", "--state", "ready")
    assert "ENC-DEMO-001" in output
    assert "外出请假与借用床登记.xlsx#3" in output
    assert output.count("下一步：") == 0


def test_状态容器九格齐备() -> None:
    """三屏 × 三态 = 9 个容器位置，一个都不能少。"""
    from inpatient_bed_day.render.states import state_slot

    for screen in ("summary", "diff_table", "evidence"):
        for state in ("loading", "empty", "error"):
            slot = state_slot(screen, state)
            assert slot is not None
            assert slot.headline and slot.hint and slot.action


def test_渲染层无裸色值() -> None:
    """颜色只能来自令牌，渲染层代码里不得出现裸 hex 色值。"""
    hex_re = re.compile(r"#[0-9a-fA-F]{6}\b")
    for path in sorted(RENDER_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert not hex_re.search(text), f"{path.name} 里有裸色值"


def test_渲染层无emoji图标() -> None:
    """终端图标用文本符号，emoji 一律不用。"""
    emoji_re = re.compile(
        "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U00002B00-\U00002BFF]"
    )
    for path in sorted(RENDER_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert not emoji_re.search(text), f"{path.name} 里有 emoji"


def test_状态取值都合法() -> None:
    assert STATES == ("ready", "loading", "empty", "error")
