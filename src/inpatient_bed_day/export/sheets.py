"""csv / xlsx 双份导出：csv 供下游脚本消费，xlsx 供人工回填。

底纹与字体**只从 theme 令牌取**（源码无裸 RGB）；数字列右对齐并设
tabular-nums 数字格式；四类语义（命中 / 不命中 / 待确认 / 数据不可得）
与终端同一套色，含义一致。
"""

from __future__ import annotations

import csv
from pathlib import Path

from ..theme import status_semantic, xlsx_fill, xlsx_font

__all__ = [
    "NUMERIC_HINT",
    "SEMANTIC_COLUMN",
    "write_csv",
    "write_xlsx",
    "write_sheet_pair",
]

#: 列名含这些字样即视为数字列 → 右对齐 + tabular-nums
NUMERIC_HINT = ("天数", "差值", "计费", "还原", "人数", "条数", "占比", "金额")

#: 状态列名（该列的值决定整行语义底纹）
SEMANTIC_COLUMN = "判定"

#: tabular-nums 的数字格式（等宽对齐，小数点成列）
_NUMBER_FORMAT = "0.00"


def _is_numeric(header: str) -> bool:
    return any(hint in header for hint in NUMERIC_HINT)


def write_csv(path: Path, headers: list[str], rows: list[dict]) -> Path:
    """写 UTF-8-BOM csv（Excel 直接打开不乱码）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def write_xlsx(path: Path, headers: list[str], rows: list[dict], *, title: str = "") -> Path:
    """写 xlsx：表头粘性（freeze_panes）、状态行语义底纹、数字列右对齐。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = (title or path.stem)[:31]
    ws.append(headers)
    ws.freeze_panes = "A2"  # 表头粘性

    # 表头样式走 primary 令牌
    header_fill: PatternFill = xlsx_fill("neutral")
    header_font: Font = xlsx_font("primary", bold=True)
    for col, _ in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center", wrap_text=True)

    for r_idx, row in enumerate(rows, start=2):
        status = str(row.get(SEMANTIC_COLUMN, ""))
        semantic = status_semantic(status)
        row_fill: PatternFill | None = None
        # 命中 / 未命中 / 口径待定 / 证据不足 四类语义底纹
        if any(tag in status for tag in ("命中", "未命中", "口径待定", "证据不足", "待确认", "数据不可得")):
            row_fill = xlsx_fill(semantic)
        for c_idx, header in enumerate(headers, start=1):
            cell = ws.cell(row=r_idx, column=c_idx, value=row.get(header, ""))
            if row_fill is not None:
                cell.fill = row_fill
            if _is_numeric(header):
                cell.alignment = Alignment(horizontal="right", vertical="center")
                cell.number_format = _NUMBER_FORMAT
            else:
                cell.alignment = Alignment(vertical="center", wrap_text=True)

    # 列宽：按表头与内容估算，长文本设上限
    for c_idx, header in enumerate(headers, start=1):
        width = max([len(str(header))] + [len(str(r.get(header, ""))) for r in rows]) + 2
        ws.column_dimensions[get_column_letter(c_idx)].width = min(max(width, 10), 48)

    wb.save(path)
    return path


def write_sheet_pair(
    stem: Path,
    headers: list[str],
    rows: list[dict],
    *,
    title: str = "",
) -> tuple[Path, Path]:
    """同时写 ``<stem>.csv`` 与 ``<stem>.xlsx``，返回两者路径。"""
    return (
        write_csv(stem.with_suffix(".csv"), headers, rows),
        write_xlsx(stem.with_suffix(".xlsx"), headers, rows, title=title),
    )
