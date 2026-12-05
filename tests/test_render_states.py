"""task 54：三态真实内容 + 焦点 + 禁用 + 三种降级（≥10 用例）。"""
from __future__ import annotations

import io
import os

from inpatient_bed_day.render import demo as render_demo
from inpatient_bed_day.render.enhance import (
    ProgressState, is_plain_output, render_disabled_row, render_empty,
    render_error, render_focus_row, render_progress, strip_ansi,
)


def _capture(*, plain=False, state="ready", env=None):
    stream = io.StringIO()
    old = dict(os.environ)
    try:
        if env:
            os.environ.update(env)
        render_demo.render_demo(plain=plain, stream=stream, state=state)
    finally:
        os.environ.clear()
        os.environ.update(old)
    return stream.getvalue()


def test_loading_state_has_progress():
    out = _capture(plain=True, state="loading")
    assert "下一步" in out and ("正在" in out or "等" in out)


def test_loading_state_three_screens():
    out = _capture(plain=True, state="loading")
    assert out.count("下一步") >= 3


def test_empty_state_has_action():
    out = _capture(plain=True, state="empty")
    assert "下一步" in out


def test_error_state_has_suggestion():
    out = _capture(plain=True, state="error")
    assert "下一步" in out and ("审计" in out or "重跑" in out or "原始" in out)


def test_progress_bar_counts():
    p = ProgressState(done=7, total=10, action="还原占床天数")
    rendered = render_progress(p, plain=True)
    assert "7/10" in rendered and "70%" in rendered and "还原" in rendered
    assert "█" in rendered and "░" in rendered


def test_focus_row_unique_marker():
    focused = render_focus_row("ENC-001 床位费", focused=True, plain=True)
    unfocused = render_focus_row("ENC-002 监护费", focused=False, plain=True)
    assert focused.startswith("▸") and unfocused.startswith(" ")


def test_disabled_row_differs_from_hit():
    disabled = render_disabled_row("ENC-003", "T-2 口径待定", plain=True)
    assert "口径待定" in disabled and "T-2" in disabled
    assert "×" not in disabled  # 不与命中行同符号


def test_empty_renderer_has_next_step():
    assert "下一步" in render_empty("没有差异", "先跑 ingest", plain=True)


def test_error_renderer_has_code_and_files():
    out = render_error("ADAPTER_UNREACHABLE", "检查 HIS 连接", ["a.xlsx"], plain=True)
    assert "ADAPTER_UNREACHABLE" in out and "a.xlsx" in out and "排查" in out


def test_plain_flag_no_esc():
    out = _capture(plain=True)
    assert "\x1b" not in out


def test_no_color_no_esc():
    out = _capture(plain=False, env={"NO_COLOR": "1"})
    assert "\x1b" not in out


def test_non_tty_no_esc():
    # StringIO 非 TTY → 自动降级
    stream = io.StringIO()
    render_demo.render_demo(plain=False, stream=stream)
    assert "\x1b" not in stream.getvalue()


def test_force_color_has_esc():
    out = _capture(plain=False, env={"BEDDAY_FORCE_COLOR": "1"})
    assert "\x1b" in out


def test_is_plain_output_matrix():
    stream = io.StringIO()
    assert is_plain_output(plain_flag=True, stream=stream, environ={})
    assert is_plain_output(plain_flag=False, stream=stream, environ={"NO_COLOR": "1"})
    assert is_plain_output(plain_flag=False, stream=stream, environ={})
    assert not is_plain_output(plain_flag=False, stream=stream, environ={"BEDDAY_FORCE_COLOR": "1"})


def test_no_emoji_in_render_source():
    import re
    from pathlib import Path
    src = Path("src/inpatient_bed_day/render").rglob("*.py")
    emoji = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]")
    violations = []
    for path in src:
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if emoji.search(line):
                violations.append(f"{path}:{i}")
    # 勾号落在符号段但项目已换成纯文本符号；这里只断言无典型 emoji 图片段
    assert not violations, violations
