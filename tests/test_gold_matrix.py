"""task 11/43：混淆矩阵三数达门槛 + 误判清单可回指 + 数据集隔离。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

MATRIX = Path("reports/gold-matrix.json")
MISJUDGED = Path("reports/gold-misjudged.json")


@pytest.fixture(scope="module")
def matrix():
    if not MATRIX.exists():
        pytest.skip("混淆矩阵报告尚未生成（先跑 scripts/build_gold_matrix.py）")
    return json.loads(MATRIX.read_text(encoding="utf-8"))


def test_three_numbers_present(matrix):
    assert "precision" in matrix and "recall" in matrix and "abstain_rate" in matrix


def test_precision_threshold(matrix):
    assert matrix["precision"] >= 0.90


def test_recall_threshold(matrix):
    assert matrix["recall"] >= 0.85


def test_abstain_rate_threshold(matrix):
    assert matrix["abstain_rate"] >= 0.15


def test_thresholds_passed(matrix):
    assert matrix["passed"] is True


def test_dataset_isolation(matrix):
    assert matrix["dataset"] == "gold"


def test_per_rule_breakdown(matrix):
    assert "R1" in matrix["per_rule"] and "R2" in matrix["per_rule"]


def test_rule_basis_has_clause(matrix):
    for rid in ("R1", "R2", "R5"):
        assert "clause" in matrix["rule_basis"][rid]
        assert "第38条" in matrix["rule_basis"][rid]["clause"]


def test_misjudged_traceable_to_case_id(matrix):
    for m in matrix["misjudged"]:
        assert m["case_id"].startswith("gold-")
        assert m["expected"] and m["actual"]


def test_misjudged_json_exists():
    if not MISJUDGED.exists():
        pytest.skip("误判清单尚未生成")
    data = json.loads(MISJUDGED.read_text(encoding="utf-8"))
    assert isinstance(data, list)
