"""task45：裁定回填表生成、严格解析、提交清单过滤与裁定/签署分离。

替身说明：回填表落在 pytest 的 tmp_path 内，用的是真实 openpyxl 读写；
无 HTTP 替身，凭据替身只在 test_submit_client.py 的 tests/ 数据层。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import load_workbook

from inpatient_bed_day.workflow.adjudication import (
    BODY_HEADERS,
    CONCLUSIONS,
    FILL_COLUMNS,
    NOTE_SHEET_NAME,
    SHEET_NAME,
    AdjudicationSheetError,
    parse_adjudication_sheet,
    write_adjudication_sheet,
)

BATCH = "B20260314-01"


def _base_rows() -> list[dict]:
    return [
        {
            "行号": f"R{i:03d}",
            "住院号": f"ENC-D00{i}",
            "费用项目编码": "BED-DAY-A",
            "费用项目名称": "床位费",
            "账期起": "2026-03-01",
            "账期止": "2026-03-05",
            "计费天数": "5",
            "还原占床天数": "3.5",
            "差值天数": "1.5",
            "裁定人": "nurse_zhang",
            "结论": "认可差异",
            "说明": "核对入科单第 3 行",
            "签署": "supervisor_li",
        }
        for i in range(1, 5)
    ]


def _make(path: Path, rows: list[dict] | None = None, overrides: dict | None = None) -> Path:
    rows = rows if rows is not None else _base_rows()
    write_adjudication_sheet(path, rows)
    if overrides:
        workbook = load_workbook(path)
        sheet = workbook[SHEET_NAME]
        for row_no, changes in overrides.items():
            for header, value in changes.items():
                # openpyxl 的 cell(..., value=None) 不会清空单元格，须显式走 setter
                cell = sheet.cell(row=row_no, column=BODY_HEADERS.index(header) + 1)
                cell.value = value
        workbook.save(path)
    return path


def test_generated_sheet_has_four_fill_columns_and_enum_guide(tmp_path):
    path = _make(tmp_path / "adj.xlsx")
    workbook = load_workbook(path)
    assert SHEET_NAME in workbook.sheetnames and NOTE_SHEET_NAME in workbook.sheetnames
    headers = [cell.value for cell in workbook[SHEET_NAME][1]]
    assert all(column in headers for column in FILL_COLUMNS)
    assert len(FILL_COLUMNS) == 4
    guide_text = "\n".join(
        " | ".join(str(value) for value in row)
        for row in workbook[NOTE_SHEET_NAME].iter_rows(values_only=True)
    )
    assert "认可差异" in guide_text and "不认可" in guide_text
    assert "需补材料" in guide_text and "口径待定" in guide_text
    assert "提交规则" in guide_text


def test_conclusion_column_has_dropdown(tmp_path):
    path = _make(tmp_path / "adj.xlsx")
    workbook = load_workbook(path)
    validations = workbook[SHEET_NAME].data_validations.dataValidation
    assert any("认可差异" in getattr(item, "formula1", "") for item in validations)


def test_valid_filled_sheet_parses(tmp_path):
    path = _make(tmp_path / "adj.xlsx")
    result = parse_adjudication_sheet(path)
    assert result.issues == []
    assert len(result.adjudications) == 4
    first = result.adjudications[0]
    assert first.row_id == "R001"
    assert first.adjudicator == "nurse_zhang" and first.signer == "supervisor_li"
    assert first.signed is True and first.conclusion == "认可差异"


def test_invalid_conclusion_reports_exact_row(tmp_path):
    path = _make(tmp_path / "adj.xlsx", overrides={3: {"结论": "也许"}})
    with pytest.raises(AdjudicationSheetError) as exc:
        parse_adjudication_sheet(path)
    assert exc.value.code == "ADJ_SHEET_INVALID_CONCLUSION"
    assert any(issue.row == 3 for issue in exc.value.issues)
    assert "第 3 行" in str(exc.value)


def test_missing_signature_reports_row(tmp_path):
    path = _make(tmp_path / "adj.xlsx", overrides={2: {"签署": None}})
    with pytest.raises(AdjudicationSheetError) as exc:
        parse_adjudication_sheet(path)
    assert exc.value.code == "ADJ_SHEET_UNSIGNED"
    assert exc.value.issues[0].row == 2


def test_same_adjudicator_and_signer_reports_row(tmp_path):
    path = _make(tmp_path / "adj.xlsx", overrides={4: {"签署": "nurse_zhang"}})
    with pytest.raises(AdjudicationSheetError) as exc:
        parse_adjudication_sheet(path)
    assert exc.value.code == "ADJ_SHEET_SAME_PERSON"
    assert "第 4 行" in str(exc.value)


def test_supplement_conclusion_requires_note(tmp_path):
    path = _make(tmp_path / "adj.xlsx", overrides={2: {"结论": "需补材料", "说明": None}})
    with pytest.raises(AdjudicationSheetError) as exc:
        parse_adjudication_sheet(path)
    assert exc.value.code == "ADJ_SHEET_NOTE_REQUIRED"
    assert exc.value.issues[0].row == 2


def test_empty_sheet_parses_to_empty_without_issue(tmp_path):
    path = write_adjudication_sheet(tmp_path / "adj.xlsx", [])
    result = parse_adjudication_sheet(path)
    assert result.adjudications == [] and result.issues == []
    assert result.submit_rows == [] and result.pending_rows == []


def test_only_approved_and_signed_enters_submit_list(tmp_path):
    rows = _base_rows()
    rows[1]["结论"] = "不认可"
    rows[2]["结论"] = "需补材料"
    rows[3]["签署"] = ""
    path = _make(tmp_path / "adj.xlsx", rows=rows)
    # 分流断言用宽松模式：严格模式下未签署会先抛错（另有专门用例覆盖）
    result = parse_adjudication_sheet(path, strict=False)
    assert [item.row_id for item in result.submit_rows] == ["R001"]
    pending = dict((item.row_id, reason) for item, reason in result.pending_rows)
    assert set(pending) == {"R002", "R003", "R004"}
    assert "不认可" in pending["R002"]
    assert "需补材料" in pending["R003"]
    assert "未签署" in pending["R004"]


def test_missing_required_column_reports_header(tmp_path):
    path = _make(tmp_path / "adj.xlsx")
    workbook = load_workbook(path)
    sheet = workbook[SHEET_NAME]
    sheet.cell(row=1, column=BODY_HEADERS.index("签署") + 1, value="签名")
    workbook.save(path)
    with pytest.raises(AdjudicationSheetError) as exc:
        parse_adjudication_sheet(path)
    assert exc.value.code == "ADJ_SHEET_MISSING_COLUMN"
    assert "签署" in str(exc.value)


def test_non_strict_mode_returns_issues_without_raising(tmp_path):
    path = _make(tmp_path / "adj.xlsx", overrides={2: {"结论": "随便写"}})
    result = parse_adjudication_sheet(path, strict=False)
    assert len(result.issues) == 1
    assert result.issues[0].code == "ADJ_SHEET_INVALID_CONCLUSION"


def test_four_conclusions_are_shared_with_state_machine():
    assert set(CONCLUSIONS) == {"认可差异", "不认可", "需补材料", "口径待定"}
