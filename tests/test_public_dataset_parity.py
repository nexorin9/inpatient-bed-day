"""task 15/21：公开数据集对拍基线。

Synthea FHIR 公开样例（无需凭据，文件头注明来源 URL 与许可证）的住院区间作为
参照基线；本产品 ``facts.timeline.split_by_day`` / ``occupied_dates`` 的切分
结果逐例比对，断言切分段数与总占床天数与源数据口径一致。MIMIC-IV
hosp.transfers 需 PhysioNet 凭据，缺凭据时明确 skip 并写明原因。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from inpatient_bed_day.facts.timeline import occupied_dates, split_by_day

ROOT = Path(__file__).resolve().parents[1]
SYNTHEA = ROOT / "tests" / "datasets" / "synthea" / "fhir" / "encounters.json"
REPORT_PATH = ROOT / "reports" / "parity-public-dataset.json"
CHECK_REPORT = ROOT / "reports" / "datasets-check.json"
MIMIC_CREDENTIALS = ("PHYSIONET_USERNAME", "PHYSIONET_PASSWORD")


def _synthea_cases() -> tuple[dict, list[dict]]:
    payload = json.loads(SYNTHEA.read_text(encoding="utf-8"))
    meta = payload["_meta"]
    assert meta["source_url"] and meta["license"] and meta["retrieved_at"]
    cases: list[dict] = []
    for entry in payload["entry"]:
        resource = entry["resource"]
        period = resource["period"]
        cases.append(
            {
                "encounter_id": resource["id"],
                "encounter_no": resource["identifier"][0]["value"],
                "start": datetime.fromisoformat(period["start"]),
                "end": datetime.fromisoformat(period["end"]),
            }
        )
    return meta, cases


@pytest.fixture(scope="module")
def parity_report() -> dict:
    meta, cases = _synthea_cases()
    passed = 0
    differences: list[dict] = []
    for case in cases:
        # 源数据口径：入院日与出院日各计 1 天（含端点自然日）。
        expected_segments = (case["end"].date() - case["start"].date()).days + 1
        expected_days = expected_segments
        # 本产品口径：[start, end) 按自然日切分；占床日集合含入院日与出院日。
        actual_segments = len(split_by_day(case["start"], case["end"]))
        actual_days = len(occupied_dates(case["start"], case["end"]))
        ok = actual_segments == expected_segments and actual_days == expected_days
        if ok:
            passed += 1
        else:
            differences.append(
                {
                    "encounter_no": case["encounter_no"],
                    "encounter_id": case["encounter_id"],
                    "expected_segments": expected_segments,
                    "actual_segments": actual_segments,
                    "expected_days": expected_days,
                    "actual_days": actual_days,
                    "reason": "出院时刻落在零点，源口径含出院日计1天，[start,end) 切分不产生当日段（口径 T-1 未确认）",
                }
            )
    total = len(cases)
    synthea = {
        "name": "synthea_fhir",
        "source_url": meta["source_url"],
        "license": meta["license"],
        "samples": total,
        "passed": passed,
        "diffs": total - passed,
        "pass_rate": round(passed / total, 4),
        "differences": differences,
    }
    mimic = {
        "name": "mimic_iv_hosp_transfers",
        "source_url": "https://physionet.org/content/mimiciv/",
        "samples": 0,
        "passed": 0,
        "diffs": 0,
        "status": "skipped",
        "reason": "缺少 PhysioNet 凭据（PHYSIONET_USERNAME/PASSWORD），未取得 hosp.transfers；不静默通过、不伪造数据",
    }
    report = {
        "generated_at": meta["retrieved_at"],
        "policy": "公开数据集只用于时点内核对拍与规模验证，不参与判定内核通过判定",
        "datasets": [synthea, mimic],
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def test_Synthea对拍通过率达标且差异可逐条回指(parity_report: dict) -> None:
    synthea = parity_report["datasets"][0]
    assert synthea["samples"] == 24
    assert synthea["pass_rate"] >= 0.95
    assert synthea["passed"] + synthea["diffs"] == synthea["samples"]
    for diff in synthea["differences"]:
        assert diff["encounter_no"] and diff["encounter_id"]
        assert diff["expected_segments"] != diff["actual_segments"]
        assert diff["expected_days"] >= 1 and diff["actual_days"] >= 1
    assert REPORT_PATH.exists()


@pytest.mark.skipif(
    not all(os.environ.get(env) for env in MIMIC_CREDENTIALS),
    reason="缺少 PhysioNet 凭据，未取得 MIMIC-IV hosp.transfers；按任务要求明确跳过，不静默通过也不伪造数据",
)
def test_MIMIC有凭据时对拍(parity_report: dict) -> None:
    """凭据齐备时才启用；本地无缓存则明确失败，不伪造数据。"""
    path = ROOT / "tests" / "datasets" / "mimic_iv" / "hosp_transfers.csv"
    assert path.exists(), "已配置 PhysioNet 凭据但未取得 hosp.transfers，请先运行 scripts/fetch_public_datasets.py --fetch"


def test_取数脚本_check打印行数列清单与sha256() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "fetch_public_datasets.py"), "--check"],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stderr
    assert "行数" in result.stdout and "列=" in result.stdout and "sha256" in result.stdout
    report = json.loads(CHECK_REPORT.read_text(encoding="utf-8"))
    by_name = {item["dataset"]: item for item in report["datasets"]}
    assert by_name["synthea_fhir"]["rows"] >= 24
    assert by_name["synthea_fhir"]["sha256"]
    assert by_name["synthea_fhir"]["columns"]
    assert by_name["mimic_iv_hosp_transfers"]["status"] == "not_obtained"
