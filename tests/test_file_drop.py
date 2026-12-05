"""task 6/18：文件投递适配器的六类真实脏数据加固。

覆盖 GB18030 混编 / 两行合并表头 / 合并单元格 / 超长备注 / 缺列脏行 /
单份坏表隔离，逐条断言错误码、脏行清单与批次摘要数字。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from openpyxl import Workbook

from inpatient_bed_day.adapters.base import (
    ADAPTER_ENCODING_UNKNOWN,
    ADAPTER_MISSING_COLUMN,
    ADAPTER_WORKBOOK_INVALID,
    PARTIAL_SUCCESS,
    FetchWindow,
)
from inpatient_bed_day.adapters.file_drop import (
    MAX_REMARK_LEN,
    FileDropAdapter,
    decode_text_with_fallback,
)
from inpatient_bed_day.ingest_xlsx import IngestError

WINDOW = FetchWindow(date(2026, 3, 1), date(2026, 3, 5))
HEADER = ["住院号", "登记类型", "发生时间", "归返时间", "病区", "床号", "备注"]


def write_xlsx(path: Path, rows: list[list[object]], *, merge_ranges: tuple[str, ...] = (),
               title: str | None = "外出请假与借用床登记") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    matrix: list[list[object]] = []
    if title is not None:
        matrix.append([title] + [""] * (len(HEADER) - 1))
    matrix.append(HEADER)
    matrix.extend(rows)
    for r, row in enumerate(matrix, start=1):
        for c, value in enumerate(row, start=1):
            ws.cell(row=r, column=c, value=value)
    for rng in merge_ranges:
        ws.merge_cells(rng)
    wb.save(path)
    wb.close()
    return path


def make_inbox(tmp_path: Path, files: dict[str, Path]) -> Path:
    inbox = tmp_path / "bed-inbox" / "2026-03-01"
    inbox.mkdir(parents=True, exist_ok=True)
    for name, src in files.items():
        (inbox / name).write_bytes(src.read_bytes())
    return tmp_path / "bed-inbox"


def standard_rows() -> list[list[object]]:
    return [
        ["ENC-FD-001", "入科", "2026-03-01 09:00:00+08:00", "", "普外一区", "P01", ""],
        ["ENC-FD-001", "外出", "2026-03-02 10:00:00+08:00", "2026-03-02 14:00:00+08:00", "普外一区", "P01", "复查"],
        ["ENC-FD-001", "归返", "2026-03-02 14:00:00+08:00", "", "普外一区", "P01", ""],
        ["ENC-FD-001", "出院", "2026-03-05 10:00:00+08:00", "", "普外一区", "P01", ""],
    ]


# --------------------------------------------------------------------------
# 1. GB18030 / GBK 三层编码探测
# --------------------------------------------------------------------------


def test_GB18030混编_生僻字不乱码(tmp_path: Path) -> None:
    raw = (
        "住院号,登记类型,发生时间,归返时间,病区,床号,备注\n"
        "ENC-FD-002,入科,2026-03-01 09:00:00+08:00,,神内一区,N01,患者陆䶮入院\n"
    ).encode("gb18030")
    text, encoding = decode_text_with_fallback(raw, "床位费明细.csv")
    assert encoding == "gb18030"
    assert "陆䶮" in text and "\ufffd" not in text

    csv_file = tmp_path / "登记.csv"
    csv_file.write_bytes(raw)
    inbox = make_inbox(tmp_path, {"登记.csv": csv_file})
    report = FileDropAdapter(inbox).fetch_batch("ENC-FD-002", WINDOW)
    assert report.summary["valid_rows"] == 1
    assert report.events[0].remark == "患者陆䶮入院"


def test_三层编码全失败_报编码未知(tmp_path: Path) -> None:
    bad = bytes([0xFF, 0xFE, 0x81, 0x30, 0xFF])
    with pytest.raises(IngestError) as exc:
        decode_text_with_fallback(bad, "坏编码.csv")
    assert exc.value.code == ADAPTER_ENCODING_UNKNOWN

    csv_file = tmp_path / "坏编码.csv"
    csv_file.write_bytes(bad)
    inbox = make_inbox(tmp_path, {"坏编码.csv": csv_file})
    adapter = FileDropAdapter(inbox)
    report = adapter.fetch_batch("ENC-FD-003", WINDOW)
    assert report.summary["files_failed"] == 1
    assert report.failed_files[0]["code"] == ADAPTER_ENCODING_UNKNOWN
    assert report.summary["status"] == PARTIAL_SUCCESS


# --------------------------------------------------------------------------
# 2/3. 两行合并表头 + 合并单元格向上继承
# --------------------------------------------------------------------------


def test_两行表头与合并单元格_病区床号向上继承(tmp_path: Path) -> None:
    xlsx = write_xlsx(
        tmp_path / "登记.xlsx",
        standard_rows(),
        merge_ranges=("E3:E6", "F3:F6"),  # 病区 / 床号跨四行合并，只填首行
        title="外出请假与借用床登记",
    )
    inbox = make_inbox(tmp_path, {"登记.xlsx": xlsx})
    events = FileDropAdapter(inbox).fetch("ENC-FD-001", WINDOW)
    assert len(events) == 4
    assert {e.ward_code for e in events} == {"普外一区"}
    assert {e.bed_no for e in events} == {"P01"}
    assert [e.row_no for e in events] == [3, 4, 5, 6]


def test_首行全空也自适应跳过(tmp_path: Path) -> None:
    path = tmp_path / "登记.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append([""] * len(HEADER))  # 第一行全空
    ws.append(HEADER)  # 第二行才是列名
    ws.append(standard_rows()[0])
    wb.save(path)
    wb.close()
    inbox = make_inbox(tmp_path, {"登记.xlsx": path})
    events = FileDropAdapter(inbox).fetch("ENC-FD-001", WINDOW)
    assert len(events) == 1
    assert events[0].event_type.value == "admit"
    assert events[0].row_no == 3


# --------------------------------------------------------------------------
# 4. 超长备注截断 + 审计警告
# --------------------------------------------------------------------------


def test_超长备注截断并记审计警告(tmp_path: Path) -> None:
    long_remark = "外出" * 1500  # 3000 字符
    rows = [["ENC-FD-004", "外出", "2026-03-02 10:00:00+08:00", "", "骨科", "O01", long_remark]]
    xlsx = write_xlsx(tmp_path / "登记.xlsx", rows)
    inbox = make_inbox(tmp_path, {"登记.xlsx": xlsx})
    report = FileDropAdapter(inbox).fetch_batch("ENC-FD-004", WINDOW)
    assert len(report.events) == 1
    assert len(report.events[0].remark) == MAX_REMARK_LEN
    assert report.summary["warnings"] == 1
    assert "超长" in report.warnings[0]


# --------------------------------------------------------------------------
# 5. 缺列脏行不进主表
# --------------------------------------------------------------------------


def test_缺关键列的脏行进清单不进主表(tmp_path: Path) -> None:
    rows = standard_rows() + [
        ["", "入科", "2026-03-01 09:00:00+08:00", "", "", "", ""],  # 缺住院号
        ["ENC-FD-001", "会诊", "2026-03-03 10:00:00+08:00", "", "", "", ""],  # 登记类型不支持
    ]
    xlsx = write_xlsx(tmp_path / "登记.xlsx", rows)
    inbox = make_inbox(tmp_path, {"登记.xlsx": xlsx})
    report = FileDropAdapter(inbox).fetch_batch("ENC-FD-001", WINDOW)
    assert report.summary["valid_rows"] == 4
    assert report.summary["dirty_rows"] == 2
    assert all(row.reason == "缺关键列" for row in report.dirty_rows)
    assert {row.row_no for row in report.dirty_rows} == {7, 8}


def test_重复导出去重按出处与内容(tmp_path: Path) -> None:
    rows = standard_rows() + [standard_rows()[0]]  # 第 5 条与第 1 条内容重复
    xlsx = write_xlsx(tmp_path / "登记.xlsx", rows)
    inbox = make_inbox(tmp_path, {"登记.xlsx": xlsx})
    report = FileDropAdapter(inbox).fetch_batch("ENC-FD-001", WINDOW)
    assert report.summary["valid_rows"] == 4
    assert report.summary["dirty_rows"] == 1
    assert report.dirty_rows[0].reason == "重复导出行"
    assert "出处键" in report.dirty_rows[0].detail


def test_整表缺列_严格模式报错_非严格模式记失败文件(tmp_path: Path) -> None:
    path = tmp_path / "缺列.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["住院号", "登记类型"])  # 故意缺发生时间列
    ws.append(["ENC-FD-005", "入科"])
    wb.save(path)
    wb.close()
    inbox = make_inbox(tmp_path, {"缺列.xlsx": path})
    with pytest.raises(IngestError) as exc:
        FileDropAdapter(inbox, strict=True).fetch_batch("ENC-FD-005", WINDOW)
    assert exc.value.code == ADAPTER_MISSING_COLUMN
    report = FileDropAdapter(inbox).fetch_batch("ENC-FD-005", WINDOW)
    assert report.failed_files[0]["code"] == ADAPTER_MISSING_COLUMN
    assert "发生时间" in report.failed_files[0]["hint"]


# --------------------------------------------------------------------------
# 6. 逐文件失败隔离
# --------------------------------------------------------------------------


def test_单份坏表不中断同批(tmp_path: Path) -> None:
    good = write_xlsx(tmp_path / "好表.xlsx", standard_rows())
    bad = tmp_path / "坏表.xlsx"
    bad.write_bytes(b"this is not a zip file")
    inbox = make_inbox(tmp_path, {"好表.xlsx": good, "坏表.xlsx": bad})
    report = FileDropAdapter(inbox).fetch_batch("ENC-FD-001", WINDOW)
    assert report.summary["files_scanned"] == 2
    assert report.summary["files_ok"] == 1
    assert report.summary["files_failed"] == 1
    assert report.summary["valid_rows"] == 4
    assert report.failed_files[0]["source_file"] == "坏表.xlsx"
    assert report.failed_files[0]["code"] == ADAPTER_WORKBOOK_INVALID
    assert report.summary["status"] == PARTIAL_SUCCESS


# --------------------------------------------------------------------------
# 7. 相对时间表述
# --------------------------------------------------------------------------


def test_相对时间保留原文并标未解析(tmp_path: Path) -> None:
    rows = [["ENC-FD-006", "外出", "3月5日下午", "", "骨科", "O01", "术后第2天回"]]
    xlsx = write_xlsx(tmp_path / "登记.xlsx", rows)
    inbox = make_inbox(tmp_path, {"登记.xlsx": xlsx})
    events = FileDropAdapter(inbox).fetch("ENC-FD-006", WINDOW)
    assert len(events) == 1
    assert events[0].occurred_at is None
    assert events[0].relative_time_expr == "3月5日下午"
    assert events[0].parse_status == "unparsed"
