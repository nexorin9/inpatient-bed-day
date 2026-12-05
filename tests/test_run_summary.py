"""task 51：运行摘要六数与导出包内容一致。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from inpatient_bed_day.export import PackageData
from inpatient_bed_day.export.package import run_summary

TZ = timezone(timedelta(hours=8))


def test_six_numbers_present():
    data = PackageData(
        batch_id="b1", reference_time=datetime(2026, 3, 13, tzinfo=TZ),
        verdicts=[
            {"住院号": "E1", "判定": "命中", "判定状态": "已核算"},
            {"住院号": "E1", "判定": "未命中", "判定状态": "已核算"},
            {"住院号": "E2", "判定": "待确认", "判定状态": "口径待定"},
        ],
        unparsed=[{"住院号": "E3", "原文": "术后第2天"}],
        model_state="OK", submitted_count=2,
    )
    s = run_summary(data)
    assert set(s) == {"住院人数", "差异条数", "口径待定数", "unparsed数", "模型状态", "提交条数"}
    assert s["住院人数"] == 2  # E1, E2 去重
    assert s["差异条数"] == 3
    assert s["口径待定数"] == 1
    assert s["unparsed数"] == 1
    assert s["模型状态"] == "OK"
    assert s["提交条数"] == 2


def test_empty_batch():
    data = PackageData(batch_id="b0", reference_time=datetime(2026, 3, 13, tzinfo=TZ))
    s = run_summary(data)
    assert s["住院人数"] == 0 and s["差异条数"] == 0 and s["模型状态"] == "OK"
