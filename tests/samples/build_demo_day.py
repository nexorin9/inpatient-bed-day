"""生成演示批次的真实形态样例（可重跑，产物确定）。

产出一份护理站登记本 xlsx 与一份 HIS 费用明细 csv，落在
``tests/samples/bed-inbox/demo-day/``，覆盖现场真实形态：

* **两行表头**：第一行是合并的标题，第二行才是列名；
* **合并单元格**：同一病区连续三行只填一次病区码；
* **GB18030**：csv 以 GB18030 编码写出，内含 GBK 覆盖不到的生僻字（登记人「陆䶮」）；
* **相对时间表述**：外出 / 归返两行写成「3月5日下午」「3月6日上午」，没有锚点；
* **缺列脏行**：一行住院号漏填；
* **重复导出行**：一行与入科行内容完全重复。

住院号一律用占位串（``ENC-DEMO-001``），不写拟真的住院号、批号或日期。

用法：``python tests/samples/build_demo_day.py``（在项目根目录执行）
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

SAMPLE_DIR = Path(__file__).resolve().parent / "bed-inbox" / "demo-day"

HEADERS = ["序号", "住院号", "病区", "床号", "登记类型", "发生时间", "归返时间", "备注", "登记人"]

# 系统导出行（真 datetime 单元格）与手写登记行（文本单元格）混合，还原真实台账的样子
DATA_ROWS: list[list[object]] = [
    [1, "ENC-DEMO-001", "心内二区", "12", "入科", datetime(2026, 3, 1, 8, 0), "", "入院", "陆䶮"],
    [2, "ENC-DEMO-001", "心内二区", "12", "出院", datetime(2026, 3, 10, 10, 0), "", "转归", "陆䶮"],
    [3, "ENC-DEMO-002", "骨科三区", "08", "入科", datetime(2026, 3, 2, 9, 30), "", "择期手术入院", "王护士"],
    [4, "ENC-DEMO-002", "骨科三区", "08", "外出", "3月5日下午", "", "外出办事，当日不返", "王护士"],
    [5, "ENC-DEMO-002", "骨科三区", "08", "归返", "3月6日上午", "", "归返", "王护士"],
    [6, "ENC-DEMO-002", "骨科三区", "08", "出院", datetime(2026, 3, 9, 16, 0), "", "出院", "王护士"],
    [7, "", "普外一区", "21", "入科", datetime(2026, 3, 4, 10, 0), "", "住院号漏填，待补", "陆䶮"],
    [8, "ENC-DEMO-001", "心内二区", "12", "入科", datetime(2026, 3, 1, 8, 0), "", "入院", "陆䶮"],
    [9, "ENC-DEMO-003", "呼吸一区", "05", "借用床", datetime(2026, 3, 6, 14, 0), "", "借用他科空床观察", "陆䶮"],
]

# HIS 导出的按日计费费用明细（GB18030 编码，含生僻字登记人）
FEE_DETAIL_ROWS = [
    ["住院号", "费用项目编码", "费用项目名称", "账期起", "账期止", "计费天数", "费用发生日期", "登记人"],
    ["ENC-DEMO-001", "FI-DEMO-BED", "床位费（按日）", "2026-03-01", "2026-03-13", "13", "2026-03-13", "收费员甲"],
    ["ENC-DEMO-001", "FI-DEMO-MON", "监护费（按日）", "2026-03-01", "2026-03-11", "11", "2026-03-11", "陆䶮"],
    ["ENC-DEMO-002", "FI-DEMO-MON", "监护费（按日）", "2026-03-02", "2026-03-08", "7", "2026-03-08", "收费员甲"],
]


def build_registry(path: Path) -> None:
    """写护理站登记本 xlsx：两行合并表头 + 合并单元格 + 脏行 + 重复行。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "外出请假与借用床登记"

    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(HEADERS))
    title = sheet.cell(row=1, column=1, value="住院病人外出请假与借用床登记（护理站）")
    title.font = Font(bold=True, size=12)
    title.alignment = Alignment(horizontal="center")

    for col_idx, name in enumerate(HEADERS, start=1):
        cell = sheet.cell(row=2, column=col_idx, value=name)
        cell.font = Font(bold=True)

    for offset, values in enumerate(DATA_ROWS):
        row_idx = 3 + offset
        for col_idx, value in enumerate(values, start=1):
            sheet.cell(row=row_idx, column=col_idx, value=value)

    # 骨科三区连续三行只填一次病区码（真实登记本的写法），其余两行靠合并单元格继承
    sheet.merge_cells(start_row=6, start_column=3, end_row=8, end_column=3)

    widths = [6, 16, 12, 8, 10, 20, 14, 24, 12]
    for col_idx, width in enumerate(widths, start=1):
        sheet.column_dimensions[chr(ord("A") + col_idx - 1)].width = width

    workbook.save(path)


def build_fee_detail(path: Path) -> None:
    """写 HIS 费用明细 csv（GB18030 编码）。"""
    lines = [",".join(row) for row in FEE_DETAIL_ROWS]
    path.write_bytes(("\n".join(lines) + "\n").encode("gb18030"))


def main() -> None:
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
    build_registry(SAMPLE_DIR / "外出请假与借用床登记.xlsx")
    build_fee_detail(SAMPLE_DIR / "床位费明细.csv")
    for item in sorted(SAMPLE_DIR.iterdir()):
        print(f"已生成 {item.relative_to(SAMPLE_DIR.parent.parent.parent)} （{item.stat().st_size} 字节）")


if __name__ == "__main__":
    main()
