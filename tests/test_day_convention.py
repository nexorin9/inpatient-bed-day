"""task 28：三套天数口径对齐换算表（账单天数 / 还原占床天数 / 住院日历天数）。

换算表落在 tests/day-convention.json（含 R3 字段对齐与三条差异来源），
本测试逐项断言三套口径换算结果与表内人工核算值相等。
产品不另立第四套天数口径，只做「还原 vs 计费」的差。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from inpatient_bed_day.facts.timeline import calendar_days, restore_days
from inpatient_bed_day.ingest_xlsx import BATCH_TZ
from inpatient_bed_day.models import EventType, OccupancyEvent, SourceKind

TABLE = json.loads((Path(__file__).parent / "day-convention.json").read_text(encoding="utf-8"))
REF = datetime(2026, 12, 31, 0, 0, tzinfo=BATCH_TZ)


def parse(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=BATCH_TZ)


def events(admit_text: str, discharge_text: str) -> list[OccupancyEvent]:
    def one(t, event_type, row):
        return OccupancyEvent(
            encounter_no="ENC-D1", event_type=event_type, occurred_at=parse(t),
            source_kind=SourceKind.HIS_EVENT, source_file="his.xlsx",
            row_no=row, field="发生时点",
        )
    return [one(admit_text, EventType.ADMIT, 1), one(discharge_text, EventType.DISCHARGE, 2)]


def test_table_declares_three_conventions():
    """三套口径定义齐全：账单 / 还原占床 / 住院日历，各有来源与内部字段。"""
    conv = TABLE["conventions"]
    assert set(conv) == {"billed_days", "restored_days", "calendar_days"}
    assert conv["billed_days"]["source"].startswith("HIS")
    assert "本产品" in conv["restored_days"]["source"]
    assert "结算清单" in conv["calendar_days"]["source"]


def test_r3_field_alignment_with_settlement_spec():
    """R3 字段口径逐项对齐：入院/出院/转科科别/实际住院天数四个字段。"""
    aligned = TABLE["r3_field_alignment"]
    assert aligned["结算清单.住院诊疗信息.入院时间"] == "internal.admit_at"
    assert aligned["结算清单.住院诊疗信息.出院时间"] == "internal.discharge_at"
    assert aligned["结算清单.住院诊疗信息.转科科别"] == "internal.transfer_ward_codes"
    assert aligned["结算清单.住院诊疗信息.实际住院天数"] == "internal.calendar_days"
    assert "医保办发〔2021〕34号" in TABLE["source"]


def test_three_difference_sources_declared():
    """三条差异来源各出一行：入院当日、出院当日、半日住院。"""
    sources = TABLE["difference_sources"]
    assert len(sources) == 3
    assert [s["id"] for s in sources] == ["D1", "D2", "D3"]
    assert "入院当日" in sources[0]["name"]
    assert "出院当日" in sources[1]["name"]
    assert "半日" in sources[2]["name"]


def test_product_does_not_create_fourth_convention():
    """产品只做还原与计费之差，不另立第四套对外天数。"""
    assert TABLE["product_rule"] == "只做「还原 vs 计费」的差，不另立第四套对外天数"
    assert TABLE["diff_rule"] == "diff = billed_days − restored_days"


def test_calendar_days_is_integer_and_independent_of_divisor():
    """日历天数恒为整数，不受半天分位影响。"""
    assert calendar_days(parse("2026-03-01 08:00"), parse("2026-03-03 08:00")) == 3
    assert isinstance(calendar_days(parse("2026-03-01 08:00"), parse("2026-03-03 08:00")), int)


@pytest.mark.parametrize("case", TABLE["conversion_cases"], ids=lambda c: c["id"])
def test_conversion_case_matches_table(case):
    """换算表逐项相等：日历天数、还原天数、diff 三列都与人工核算值一致。"""
    evs = events(case["admit"], case["discharge"])
    r = restore_days("ENC-D1", evs, REF, divisor=case["divisor"])
    assert r.status == "已核算"
    assert calendar_days(parse(case["admit"]), parse(case["discharge"])) == case["calendar_days"]
    assert r.days == case["restored_days"]
    diff = round(case["billed_days"] - r.days, 2)
    assert diff == case["diff"]


@pytest.mark.parametrize("case", TABLE["conversion_cases"], ids=lambda c: c["id"])
def test_billed_days_column_is_the_audited_object(case):
    """账单天数列取自费用明细（被核对对象），不被还原结果改写。"""
    assert isinstance(case["billed_days"], float)
    assert case["billed_days"] > 0
    assert case["diff"] == round(case["billed_days"] - case["restored_days"], 2)


def test_half_day_case_keeps_fraction_not_rounded():
    """半天分位：C4 的 1.5 天不被四舍五入到 2 天，diff 2.5 同样保留分位。"""
    case = next(c for c in TABLE["conversion_cases"] if c["id"] == "C4")
    assert case["restored_days"] == 1.5
    assert case["calendar_days"] == 3
    assert case["diff"] == 2.5


def test_leap_and_cross_year_cases_in_table():
    """闰日与跨年用例都在换算表内，历法进位正确。"""
    leap = next(c for c in TABLE["conversion_cases"] if c["id"] == "C5")
    year = next(c for c in TABLE["conversion_cases"] if c["id"] == "C6")
    assert leap["calendar_days"] == 3 and "2024-02-28" in leap["admit"]
    assert year["calendar_days"] == 2 and "2025-12-31" in year["admit"]
