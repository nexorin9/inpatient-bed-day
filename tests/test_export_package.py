"""task 50：导出包六类文件齐备 + 首页口径说明。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from inpatient_bed_day.config import CONVENTION_ITEMS
from inpatient_bed_day.export import PackageData, assemble_package

TZ = timezone(timedelta(hours=8))


def _data():
    return PackageData(
        batch_id="20260313-001",
        reference_time=datetime(2026, 3, 13, 23, 59, 59, tzinfo=TZ),
        verdicts=[{
            "行ID": "r1", "住院号": "ENC-001", "费用项目编码": "F1", "费用项目名称": "床位费",
            "账期起": "2026-03-01", "账期止": "2026-03-13", "计费天数": "13", "还原占床天数": "10",
            "差值天数": "3", "判定": "命中", "违规类型": "超标准收费",
            "依据条款": "第38条第3项", "判定状态": "已核算", "依据行号索引": "3 | 4 | 2",
            "口径版本": "policy-2026.11-r1",
        }],
        adjudications=[{"行ID": "r1", "住院号": "ENC-001"}],
        unparsed=[{"住院号": "ENC-002", "原文": "3月5日下午", "拒判原因": "无锚点"}],
        source_index=[{"行ID": "r1", "来源文件": "登记.xlsx", "行号": 3, "字段": "入科时刻"}],
        audit_events=[{"事件": "批次开始"}],
    )


def test_six_files_present(tmp_path):
    paths = assemble_package(_data(), tmp_path / "out")
    for key in ("口径说明", "差异表", "回填表", "unparsed", "出处索引", "运行审计"):
        assert paths[key].exists(), key


def test_csv_and_xlsx_pairs(tmp_path):
    assemble_package(_data(), tmp_path / "out")
    for stem in ("verdicts", "adjudication-sheet", "unparsed", "source-index"):
        assert (tmp_path / "out" / f"{stem}.csv").exists()
        assert (tmp_path / "out" / f"{stem}.xlsx").exists()


def test_cover_has_three_conventions(tmp_path):
    paths = assemble_package(_data(), tmp_path / "out")
    cover = paths["口径说明"].read_text(encoding="utf-8")
    assert "billed_days" in cover and "restored_days" in cover and "住院日历天数" in cover
    assert "不另立第四套" in cover


def test_cover_has_t1_t4(tmp_path):
    paths = assemble_package(_data(), tmp_path / "out")
    cover = paths["口径说明"].read_text(encoding="utf-8")
    for key in CONVENTION_ITEMS:
        assert key in cover


def test_cover_has_four_semantics(tmp_path):
    paths = assemble_package(_data(), tmp_path / "out")
    cover = paths["口径说明"].read_text(encoding="utf-8")
    for tag in ("命中", "未命中", "口径待定", "success", "warning", "danger", "info"):
        assert tag in cover


def test_audit_jsonl(tmp_path):
    paths = assemble_package(_data(), tmp_path / "out")
    lines = paths["运行审计"].read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1 and "批次开始" in lines[0]


def test_verdict_headers_fixed(tmp_path):
    from inpatient_bed_day.export.package import VERDICT_HEADERS
    assemble_package(_data(), tmp_path / "out")
    header = (tmp_path / "out" / "verdicts.csv").read_text(encoding="utf-8-sig").splitlines()[0]
    for col in ("住院号", "计费天数", "还原占床天数", "差值天数", "判定依据" if False else "判定", "依据行号索引"):
        assert col in header
    assert len(header.split(",")) == len(VERDICT_HEADERS)
