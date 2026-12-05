"""task 5：金标准夹具自检。

断言样例数 ≥60、负样本 ≥30（占比 ≥50%）、每条字段格式严格符合约定、
来源仅人工标注/真实脱敏，并锚定 fraud-004 / fraud-002 / fraud-010 / qc-004。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

GOLD_DIR = Path(__file__).parent / "gold"
CASES_PATH = GOLD_DIR / "cases.json"
RULES_PATH = GOLD_DIR / "rules.json"

CASE_KEYS = {"case_id", "input", "expected_verdict", "expected_rule", "expected_basis", "is_negative", "source"}
INPUT_KEYS = {"encounter_no", "fee_lines", "events", "reference_time"}
FEE_KEYS = {"encounter_no", "fee_item_code", "fee_item_name", "period_start", "period_end",
            "billed_days", "fee_date", "source_file", "row_no"}
EVENT_KEYS = {"encounter_no", "event_type", "occurred_at", "occurred_at_end", "ward_code",
              "bed_no", "source_kind", "source_file", "row_no", "field", "remark",
              "relative_time_expr", "parse_status"}
EVENT_TYPES = {"admit", "transfer", "bed_change", "leave_start", "leave_return", "discharge", "borrow_bed"}
SOURCE_KINDS = {"admission_order", "transfer_order", "leave_registry", "fee_detail", "his_event"}


@pytest.fixture(scope="module")
def cases() -> list[dict]:
    return json.loads(CASES_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def rules() -> dict:
    return json.loads(RULES_PATH.read_text(encoding="utf-8"))


def test_样例数与负样本占比达标(cases: list[dict]) -> None:
    assert len(cases) >= 60
    negatives = [c for c in cases if c["is_negative"]]
    assert len(negatives) >= 30
    assert len(negatives) / len(cases) >= 0.5
    assert {"hit", "no_hit", "abstain"} <= {c["expected_verdict"] for c in cases}


def test_每条夹具字段格式严格合规(cases: list[dict]) -> None:
    ids: set[str] = set()
    for case in cases:
        assert set(case) == CASE_KEYS, case["case_id"]
        assert re.fullmatch(r"gold-\d{3}", case["case_id"])
        assert case["case_id"] not in ids
        ids.add(case["case_id"])
        assert case["expected_verdict"] in {"hit", "no_hit", "abstain"}
        assert case["expected_rule"] in {"R1", "R2", "R5", None}
        assert isinstance(case["expected_basis"], str) and case["expected_basis"].strip()
        assert isinstance(case["is_negative"], bool)
        assert case["source"] in {"人工标注", "真实脱敏"}

        data = case["input"]
        assert set(data) == INPUT_KEYS
        if data["encounter_no"].strip():  # 全空格是故意构造的实体锚缺失用例
            assert data["encounter_no"] == data["encounter_no"].strip()
        datetime.fromisoformat(data["reference_time"])  # 必须可解析 ISO8601
        assert "+08:00" in data["reference_time"]

        for line in data["fee_lines"]:
            assert set(line) == FEE_KEYS
            assert line["encounter_no"] == data["encounter_no"]
            assert isinstance(line["billed_days"], float)
            for key in ("period_start", "period_end"):
                datetime.strptime(line[key], "%Y-%m-%d")
            if line["fee_date"] is not None:
                datetime.strptime(line["fee_date"], "%Y-%m-%d")
            assert isinstance(line["row_no"], int) and line["row_no"] >= 1

        for event in data["events"]:
            assert set(event) == EVENT_KEYS
            assert event["encounter_no"] == data["encounter_no"]
            assert event["event_type"] in EVENT_TYPES
            assert event["source_kind"] in SOURCE_KINDS
            assert event["parse_status"] in {"parsed", "unparsed"}
            assert isinstance(event["row_no"], int) and event["row_no"] >= 1
            assert isinstance(event["field"], str) and event["field"]
            for key in ("occurred_at", "occurred_at_end"):
                value = event[key]
                if value is not None:
                    parsed = datetime.fromisoformat(value)
                    assert parsed.utcoffset() is not None, f"{case['case_id']} {key} 缺时区偏移"
            if event["parse_status"] == "unparsed":
                assert event["occurred_at"] is None
                assert event["relative_time_expr"]


def test_锚定真实案例的期望值写死(cases: list[dict]) -> None:
    by_id = {c["case_id"]: c for c in cases}
    # fraud-004：按日计费天数大于实际住院天数 → R1 命中
    assert by_id["gold-001"]["expected_verdict"] == "hit"
    assert by_id["gold-001"]["expected_rule"] == "R1"
    assert "按日计费" in by_id["gold-001"]["expected_basis"]
    # fraud-002：转科不构成分解住院 → 未命中（负样本）
    assert by_id["gold-002"]["expected_verdict"] == "no_hit"
    assert by_id["gold-002"]["expected_rule"] == "R5"
    assert by_id["gold-002"]["is_negative"] is True
    # fraud-010：挂床形态（R4 不在期望规则枚举内，expected_rule=null）
    assert by_id["gold-003"]["expected_verdict"] == "hit"
    assert by_id["gold-003"]["expected_rule"] is None
    assert "挂床" in by_id["gold-003"]["expected_basis"]
    # qc-004：费用日期超出住院范围 → R2 命中
    assert by_id["gold-004"]["expected_verdict"] == "hit"
    assert by_id["gold-004"]["expected_rule"] == "R2"


def test_负样本覆盖应判不出应拒绝应判错字段缺失编码异常(cases: list[dict]) -> None:
    negatives = [c for c in cases if c["is_negative"]]
    basis_text = "\n".join(c["expected_basis"] for c in negatives)
    # 应判不出：口径未定 T-1…T-4
    for item in ("T-1", "T-2", "T-3", "T-4"):
        assert item in basis_text
    # 应拒绝：实体锚
    assert "拒绝合并" in basis_text
    # 应判错：转科不构成分解住院
    assert "不构成分解住院" in basis_text
    # 字段缺失
    assert "缺入科事件" in basis_text
    # 编码异常 / 相对时间未解析
    assert "U+FFFD" in basis_text or "替换字符" in basis_text
    assert any(c["expected_verdict"] == "abstain" for c in negatives)


def test_规则表与spec规则表逐条对齐(rules: dict) -> None:
    assert set(rules) == {"R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R9"}
    required = {"依据文件", "文号", "条款", "判定算子"}
    for rule_id, rule in rules.items():
        assert required <= set(rule), rule_id
        assert rule["依据文件"] and rule["条款"] and rule["判定算子"]
    for rule_id in ("R1", "R2", "R5"):
        assert rules[rule_id]["依据类别"] == "官方"
        assert rules[rule_id]["文号"] != "无"
    for rule_id in ("R6", "R7", "R8", "R9"):
        assert rules[rule_id]["依据类别"] == "经验推断"
        assert rules[rule_id]["可判定性"] == "不可判定"
    assert rules["R1"]["判定算子"] == "billed_days > restored_days"
    assert rules["R4"]["可判定性"].startswith("半可判定")
