"""竖切回归：真实形态投递文件 → 带依据的天数差异 → 落盘产物。

覆盖本轮竖切必须成立的四件事：

1. 护理站登记本（两行合并表头 / 合并单元格 / 相对时间 / 脏行 / 重复行）能被读进来；
2. 费用明细 csv 以 GB18030 编码也能读进来，生僻字不乱码；
3. ENC-DEMO-001 出两条带依据的 R1 判定，依据能指回单据行号；
4. ENC-DEMO-002 因外出时间未解析而**拒判**进待确认清单，不进差异表。
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from click.testing import CliRunner

from inpatient_bed_day.cli import nightly
from inpatient_bed_day.ingest_xlsx import read_registry_workbook, read_text_with_fallback
from inpatient_bed_day.timeline import split_by_day

SAMPLE_DIR = Path(__file__).parent / "samples" / "bed-inbox" / "demo-day"
REGISTRY = SAMPLE_DIR / "外出请假与借用床登记.xlsx"
FEE_DETAIL = SAMPLE_DIR / "床位费明细.csv"


@pytest.fixture(scope="module")
def batch(tmp_path_factory) -> Path:
    """跑一遍 nightly，返回导出包目录。"""
    out_dir = tmp_path_factory.mktemp("out")
    result = CliRunner().invoke(
        nightly, ["--inbox", str(SAMPLE_DIR), "--out", str(out_dir), "--plain"]
    )
    assert result.exit_code == 0, result.output
    return out_dir


def _rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def test_编码回退_费用明细能读出生僻字() -> None:
    text, encoding = read_text_with_fallback(FEE_DETAIL)
    assert encoding == "gb18030"
    assert "陆䶮" in text  # 生僻字不乱码、不丢字


def test_登记本_两行表头合并单元格脏行重复行都处理对() -> None:
    events, dirty = read_registry_workbook(REGISTRY)
    # 脏行两条：住院号漏填 + 与入科行重复
    assert {row.reason for row in dirty} == {"缺关键列", "重复导出行"}
    # 有效事件 7 条（9 行数据 - 1 缺列 - 1 重复）
    assert len(events) == 7
    # 合并单元格：骨科三区连续三行只填一次，后两行靠继承拿到病区码
    ward_codes = {e.ward_code for e in events if e.encounter_no == "ENC-DEMO-002"}
    assert ward_codes == {"骨科三区"}
    # 相对时间表述不臆测绝对日期：原文留档，时刻置空
    leave = next(e for e in events if e.event_type.value == "leave_start")
    assert leave.occurred_at is None
    assert leave.relative_time_expr == "3月5日下午"
    assert leave.parse_status == "unparsed"


def test_按零点切分_跨零点区间切成日段() -> None:
    from datetime import datetime

    from inpatient_bed_day.ingest_xlsx import BATCH_TZ

    start = datetime(2026, 3, 1, 22, 0, tzinfo=BATCH_TZ)
    end = datetime(2026, 3, 3, 6, 0, tzinfo=BATCH_TZ)
    segments = split_by_day(start, end)
    assert [s.day.isoformat() for s in segments] == ["2026-03-01", "2026-03-02", "2026-03-03"]
    # 22:00 → 次日 06:00 共 32 小时 = 1.3333 天
    assert round(sum(s.days for s in segments), 4) == 1.3333


def test_差异表_出两条带依据的判定(batch: Path) -> None:
    rows = _rows(batch / "verdicts.csv")
    assert len(rows) == 2
    for row in rows:
        # 四列齐备：计费天数 / 还原占床天数 / 差值天数 / 依据行号
        assert row["计费天数"]
        assert row["还原占床天数"]
        assert row["差值天数"]
        assert row["依据行号"]
        assert row["判定"] == "命中"
        assert row["违规类型"] == "超标准收费"
        # 依据可溯源：带文号与条款
        assert "第38条第3项" in row["判定依据"]
        assert "按日计费项目收费数量大于实际住院天数" in row["判定依据"]
    bed = next(r for r in rows if r["费用项目编码"] == "FI-DEMO-BED")
    assert (bed["计费天数"], bed["还原占床天数"], bed["差值天数"]) == ("13", "10", "3")
    # 依据行号指回原始单据行
    assert bed["依据行号"] == "3 | 4 | 2"
    assert "外出请假与借用床登记.xlsx#3" in bed["依据出处"]
    assert "床位费明细.csv#2" in bed["依据出处"]


def test_拒判_外出时间未解析的行不进差异表(batch: Path) -> None:
    verdict_encounters = {r["住院号"] for r in _rows(batch / "verdicts.csv")}
    assert "ENC-DEMO-002" not in verdict_encounters

    pending = _rows(batch / "pending.csv")
    assert len(pending) == 1
    row = pending[0]
    assert row["住院号"] == "ENC-DEMO-002"
    assert row["数据状态"] == "证据不足"
    assert "3月5日下午" in row["拒判原因"]


def test_脏行清单_缺列与重复行各自留痕(batch: Path) -> None:
    dirty = _rows(batch / "dirty-rows.csv")
    assert len(dirty) == 2
    assert {d["原因"] for d in dirty} == {"缺关键列", "重复导出行"}
    assert {int(d["行号"]) for d in dirty} == {9, 10}


def test_运行审计_含输入清单sha256与依据(batch: Path) -> None:
    import json

    entries = [json.loads(line) for line in (batch / "run-audit.jsonl").read_text("utf-8").splitlines()]
    kinds = {entry["事件"] for entry in entries}
    assert {"批次开始", "输入清单", "判定", "拒判", "脏行", "批次结束"} <= kinds
    manifest = [e for e in entries if e["事件"] == "输入清单"]
    assert len(manifest) == 2
    assert all(len(e["sha256"]) == 64 for e in manifest)
