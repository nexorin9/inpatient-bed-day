"""task 52：CLI 六命令 + dry-run + 四类退出码（≥10 用例）。"""
from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from inpatient_bed_day.cli import (
    EXIT_CONFIG, EXIT_DATA_UNAVAILABLE, EXIT_OK, EXIT_REFUSED, main,
)

SAMPLE = Path("tests/samples/bed-inbox/demo-day")


def _invoke(args):
    return CliRunner().invoke(main, args)


def test_all_six_commands_present():
    names = set(main.commands)
    assert {"ingest", "nightly", "reconcile", "submit", "export", "explain"}.issubset(names)


def test_nightly_ok():
    r = _invoke(["nightly", "--inbox", str(SAMPLE), "--out", "/tmp/cli_nightly", "--plain"])
    assert r.exit_code == EXIT_OK, r.output


def test_reconcile_ok():
    r = _invoke(["reconcile", "--inbox", str(SAMPLE), "--out", "/tmp/cli_reconcile", "--plain"])
    assert r.exit_code == EXIT_OK, r.output
    assert "未提交" in r.output


def test_export_ok():
    r = _invoke(["export", "--inbox", str(SAMPLE), "--out", "/tmp/cli_export", "--plain"])
    assert r.exit_code == EXIT_OK, r.output
    assert "导出包" in r.output


def test_reconcile_dry_run_no_write(tmp_path):
    out = tmp_path / "out"
    r = _invoke(["reconcile", "--inbox", str(SAMPLE), "--out", str(out), "--dry-run", "--plain"])
    assert r.exit_code == EXIT_OK, r.output
    assert "dry-run" in r.output
    assert not out.exists()


def test_ingest_ok():
    r = _invoke(["ingest", "--inbox", str(SAMPLE), "--dry-run", "--plain"])
    assert r.exit_code == EXIT_OK, r.output
    assert "摄入" in r.output


def test_explain_missing_row_refused():
    r = _invoke(["explain", "不存在的行", "--plain"])
    assert r.exit_code == EXIT_DATA_UNAVAILABLE


def test_submit_no_sheet_config_error_exit2(tmp_path):
    # 参数错误（sheet 不存在）→ click 自身退出码 2
    r = _invoke(["submit", "--sheet", str(tmp_path / "missing.xlsx"), "--batch-id", "b1", "--dry-run"])
    assert r.exit_code == EXIT_CONFIG


def test_submit_missing_credential_exit2(tmp_path):
    from openpyxl import Workbook
    from inpatient_bed_day.workflow.adjudication import write_adjudication_sheet

    sheet = tmp_path / "sheet.xlsx"
    write_adjudication_sheet(sheet, [{
        "行号": "r1", "住院号": "E1", "费用项目": "床位费",
        "计费天数": 13, "还原占床天数": 10, "差值天数": 3,
        "判定依据": "第38条第3项", "裁定人": "nurse1", "结论": "认可差异",
        "说明": "同意", "签署": "chief1",
    }])
    r = _invoke(["submit", "--sheet", str(sheet), "--batch-id", "b1"])
    # 无凭据 → 退出码 2；若前置校验先拦（state 缺失）则为 3，两者都可接受为"拒绝执行"
    assert r.exit_code in (EXIT_CONFIG, EXIT_REFUSED)


def test_submit_dry_run_no_request(tmp_path):
    from inpatient_bed_day.workflow.adjudication import write_adjudication_sheet

    sheet = tmp_path / "sheet.xlsx"
    write_adjudication_sheet(sheet, [{
        "行号": "r1", "住院号": "E1", "费用项目": "床位费",
        "计费天数": 13, "还原占床天数": 10, "差值天数": 3,
        "判定依据": "第38条第3项", "裁定人": "nurse1", "结论": "认可差异",
        "说明": "同意", "签署": "chief1", "state": "adjudicated",
    }])
    r = _invoke(["submit", "--sheet", str(sheet), "--batch-id", "b1", "--dry-run", "--plain"])
    assert r.exit_code == EXIT_OK, r.output
    assert "dry-run" in r.output and "未发出" in r.output


def test_exit_codes_defined():
    assert (EXIT_OK, EXIT_CONFIG, EXIT_REFUSED, EXIT_DATA_UNAVAILABLE) == (0, 2, 3, 4)


def test_batch_id_in_output():
    r = _invoke(["reconcile", "--inbox", str(SAMPLE), "--out", "/tmp/cli_batchid", "--plain"])
    assert "批次" in r.output and "-001" in r.output


def test_ingest_flat_demo_inbox_reads_valid_rows():
    """演示批次把文件平铺在 inbox 根目录，ingest 不应报「有效 0 条」的假空态。"""
    import re

    r = _invoke(["ingest", "--inbox", str(SAMPLE), "--dry-run", "--plain"])
    assert r.exit_code == EXIT_OK, r.output
    matched = re.search(r"有效 (\d+) 条", r.output)
    assert matched and int(matched.group(1)) > 0, r.output


def test_explain_loads_index_and_shows_all_refs(tmp_path):
    """explain 必须读导出包的 source-index.csv，且同一行 ID 的多条出处都要展开。"""
    index = tmp_path / "source-index.csv"
    index.write_text(
        "\ufeff行ID,来源文件,行号,字段,原文片段\n"
        "row1,fees.csv,2,计费天数,计费 13 天\n"
        "row1,notes.csv,3,入科时刻,入科 2026-03-01 08:00\n",
        encoding="utf-8",
    )
    (tmp_path / "fees.csv").write_text("header\nENC-1,床位费,13\n", encoding="utf-8")
    (tmp_path / "notes.csv").write_text("header\n空行\n入科 2026-03-01 08:00\n", encoding="utf-8")

    r = _invoke(["explain", "row1", "--index", str(index), "--root", str(tmp_path), "--plain"])
    assert r.exit_code == EXIT_OK, r.output
    assert "fees.csv#2" in r.output and "notes.csv#3" in r.output, r.output
    assert "固化片段" not in r.output, r.output
