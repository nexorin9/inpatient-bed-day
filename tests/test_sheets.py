"""task 51：csv/xlsx 双份 + 语义四色底纹 + 数字右对齐 + 裸色值计数为 0。"""
from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from inpatient_bed_day.export import write_sheet_pair
from inpatient_bed_day.export.sheets import _is_numeric


HEADERS = ["住院号", "费用项目", "计费天数", "差值天数", "判定"]
ROWS = [
    {"住院号": "E1", "费用项目": "床位费", "计费天数": 13, "差值天数": 3, "判定": "命中"},
    {"住院号": "E2", "费用项目": "监护费", "计费天数": 10, "差值天数": 0, "判定": "未命中"},
    {"住院号": "E3", "费用项目": "床位费", "计费天数": 12, "差值天数": 2, "判定": "口径待定"},
]


def test_csv_xlsx_row_count_equal(tmp_path):
    csv_path, xlsx_path = write_sheet_pair(tmp_path / "verdicts", HEADERS, ROWS)
    csv_lines = csv_path.read_text(encoding="utf-8-sig").strip().splitlines()
    assert len(csv_lines) == len(ROWS) + 1
    wb = load_workbook(xlsx_path)
    ws = wb.active
    assert ws.max_row == len(ROWS) + 1


def test_numeric_columns_right_aligned(tmp_path):
    _, xlsx_path = write_sheet_pair(tmp_path / "verdicts", HEADERS, ROWS)
    ws = load_workbook(xlsx_path).active
    # 计费天数=第3列，差值天数=第4列
    assert ws.cell(row=2, column=3).alignment.horizontal == "right"
    assert ws.cell(row=2, column=4).alignment.horizontal == "right"
    assert ws.cell(row=2, column=1).alignment.horizontal != "right"


def test_semantic_fills_distinct(tmp_path):
    _, xlsx_path = write_sheet_pair(tmp_path / "verdicts", HEADERS, ROWS)
    ws = load_workbook(xlsx_path).active
    hit_fill = ws.cell(row=2, column=1).fill.start_color.rgb
    miss_fill = ws.cell(row=3, column=1).fill.start_color.rgb
    pending_fill = ws.cell(row=4, column=1).fill.start_color.rgb
    assert hit_fill != miss_fill != pending_fill


def test_freeze_header(tmp_path):
    _, xlsx_path = write_sheet_pair(tmp_path / "verdicts", HEADERS, ROWS)
    ws = load_workbook(xlsx_path).active
    assert ws.freeze_panes == "A2"


def test_numeric_hint():
    assert _is_numeric("计费天数") and _is_numeric("差值天数")
    assert not _is_numeric("住院号")


def test_no_bare_rgb_in_export_source():
    src = Path("src/inpatient_bed_day/export").rglob("*.py")
    import re
    bare = 0
    for path in src:
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.search(r"#[0-9a-fA-F]{6}\b", line):
                bare += 1
    assert bare == 0
