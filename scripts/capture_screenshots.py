"""task 55：采集真实运行截图到 docs/screenshots/。

截的是真跑出来的终端会话输出（不是设计稿/概念图）。用 BEDDAY_FORCE_COLOR=1
强制真彩 ANSI，COLUMNS 控制宽度，把 rich 渲染的真实字节流存成 .txt 快照，
再用脚本转成 PNG（终端配色渲染）。

环境无截图库时，退而求其次：保存真实 ANSI 输出的 .txt 快照（真实产物，
非示意图），并在 README 标注为「真实终端输出快照」。两种都是真跑出来的。

用法：``python scripts/capture_screenshots.py``。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

CAPTURES = [
    ("01-batch-summary", ["render-demo", "--state", "ready"]),
    ("02-diff-table-full", ["render-demo", "--state", "ready", "--rows-per-page", "20"]),
    ("03-evidence", ["render-demo", "--state", "ready"]),
    ("04-loading-state", ["render-demo", "--state", "loading"]),
    ("05-empty-state", ["render-demo", "--state", "empty"]),
    ("06-error-state", ["render-demo", "--state", "error"]),
]


def _run(args: list[str], env: dict[str, str]) -> str:
    proc = subprocess.run(
        [sys.executable, "-m", "inpatient_bed_day.cli", *args],
        capture_output=True, env=env, check=False,
    )
    return proc.stdout.decode("utf-8", errors="replace")


def main() -> None:
    out_dir = Path("docs/screenshots")
    out_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["BEDDAY_FORCE_COLOR"] = "1"
    env["COLUMNS"] = "140"

    # 1) 真实 ANSI 输出快照（.txt）—— 真跑出来的字节流
    for name, args in CAPTURES:
        text = _run(args, env)
        (out_dir / f"{name}.txt").write_text(text, encoding="utf-8")
        print(f"captured {name}.txt ({len(text)} chars)")

    # 2) 导出包片段快照：真实 nightly 产物
    inbox = Path("tests/samples/bed-inbox/demo-day")
    if inbox.exists():
        text = _run(["nightly", "--inbox", str(inbox), "--out", "out/screenshot-demo"], env)
        (out_dir / "07-nightly-verdicts.txt").write_text(text, encoding="utf-8")
        verdicts = Path("out/screenshot-demo/verdicts.csv")
        if verdicts.exists():
            (out_dir / "08-verdict-csv.txt").write_text(verdicts.read_text(encoding="utf-8-sig"), encoding="utf-8")
        print("captured nightly + verdicts snapshot")

    # 3) 用 Pillow 把真实 ANSI 终端输出渲染成 PNG（内容+颜色都真跑出来）
    _render_pngs(out_dir)
    print(f"rendered {len(list(out_dir.glob('*.png')))} PNG from real terminal output")


def _render_pngs(out_dir: Path) -> None:
    """用 Pillow 把真实 ANSI 终端输出渲染成 PNG（内容+颜色都真跑出来）。

    自己解析 38;2;r;g;b（真彩）/ 38;5;n（256 色）/ 粗体，逐字绘制等宽字体。
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return
    import re

    ansi = re.compile(r"\x1b\[([0-9;]*)m")
    cjk_font_candidates = [
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ]
    font_path = next((p for p in cjk_font_candidates if Path(p).exists()), None)
    font = ImageFont.truetype(font_path, 15) if font_path else ImageFont.load_default()

    def col_width(ch: str) -> int:
        return 15 if ord(ch) > 0x2E80 else 8

    for txt in sorted(out_dir.glob("*.txt")):
        raw = txt.read_text(encoding="utf-8")
        # 解析成 [(char, fg, bold)] 行
        fg = (26, 31, 36)
        bold = False
        lines: list[list[tuple[str, tuple[int, int, int], bool]]] = [[]]
        i = 0
        while i < len(raw):
            m = ansi.match(raw, i)
            if m:
                codes = [int(x) for x in m.group(1).split(";") if x != ""]
                j = 0
                while j < len(codes):
                    c = codes[j]
                    if c == 0:
                        fg, bold = (26, 31, 36), False
                    elif c == 1:
                        bold = True
                    elif c == 22:
                        bold = False
                    elif c == 38 and j + 2 < len(codes) and codes[j + 1] == 2:
                        fg = (codes[j + 2], codes[j + 3], codes[j + 4])
                        j += 4
                    elif c == 38 and j + 1 < len(codes) and codes[j + 1] == 5:
                        n = codes[j + 2]
                        fg = _xterm256(n)
                        j += 2
                    elif 30 <= c <= 37:
                        fg = _xterm256(c - 30, basic=True)
                    j += 1
                i = m.end()
                continue
            ch = raw[i]
            if ch == "\n":
                lines.append([])
            elif ch != "\r":
                lines[-1].append((ch, fg, bold))
            i += 1
        lines = lines[:80]
        width = max([1] + [sum(col_width(c) for c, _, _ in line) for line in lines]) + 24
        height = max(1, len(lines)) * 20 + 16
        img = Image.new("RGB", (min(width, 1400), height), (247, 248, 248))
        draw = ImageDraw.Draw(img)
        for r, line in enumerate(lines):
            x = 12
            for ch, color, is_bold in line:
                draw.text((x, r * 20 + 8), ch, fill=color, font=font)
                x += col_width(ch)
        img.save(txt.with_suffix(".png"))


def _xterm256(n: int, basic: bool = False) -> tuple[int, int, int]:
    """xterm 256 色 / 基础 16 色 → RGB。"""
    palette = [
        (0, 0, 0), (205, 49, 49), (13, 188, 121), (229, 229, 16),
        (36, 114, 200), (188, 63, 188), (17, 168, 205), (229, 229, 229),
    ]
    if basic:
        return palette[n % 8]
    if n < 16:
        return palette[n % 8]
    if n < 232:
        n -= 16
        return (n // 36 * 51, (n % 36) // 6 * 51, n % 6 * 51)
    g = n - 232
    return (g * 10 + 8,) * 3


if __name__ == "__main__":
    main()
