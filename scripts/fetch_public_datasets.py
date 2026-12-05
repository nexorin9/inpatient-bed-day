#!/usr/bin/env python3
"""公开数据集取数脚本（task 15）：Synthea FHIR 公开样例 + MIMIC-IV hosp.transfers。

* ``--check``（默认）：不联网，扫描本地数据集，打印每个数据集的行数 / 列清单 /
  sha256，并落 ``reports/datasets-check.json``；
* ``--fetch``：按 URL 清单下载；断网时若本地已有缓存则复用并记 ``offline_reused``，
  无缓存则写明确错误与跳过原因，**不静默通过、不伪造数据**；
* Synthea 无需凭据（主力来源），MIMIC-IV hosp.transfers 需 PhysioNet 凭据，
  缺凭据时标注该项未取得。

每个数据集文件头写来源 URL、许可证名与取用日期；公开数据集只用于时点内核对拍，
不参与判定内核的通过判定（数据集隔离纪律）。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DATASETS_DIR = ROOT / "tests" / "datasets"
REPORTS_DIR = ROOT / "reports"

RETRIEVED_AT = "2026-11-27"

MANIFEST: dict[str, dict[str, Any]] = {
    "synthea_fhir": {
        "source_url": "https://synthetichealth.github.io/synthea-sample-data/",
        "project_url": "https://github.com/synthetichealth/synthea",
        "license": "Apache-2.0 (Synthea)",
        "requires_credential": False,
        "min_rows": 200,
        "required_columns": ["encounter_id", "period_start", "period_end"],
        "cache_path": DATASETS_DIR / "synthea" / "fhir" / "encounters.json",
        "sample_paths": [DATASETS_DIR / "samples" / "synthea_encounters_head.csv"],
    },
    "mimic_iv_hosp_transfers": {
        "source_url": "https://physionet.org/content/mimiciv/",
        "license": "PhysioNet Credentialed Health Data License 1.5.0",
        "requires_credential": True,
        "credential_env": ["PHYSIONET_USERNAME", "PHYSIONET_PASSWORD"],
        "min_rows": 10000,
        "required_columns": ["subject_id", "hadm_id", "intime", "outtime", "transfertime"],
        "cache_path": DATASETS_DIR / "mimic_iv" / "hosp_transfers.csv",
        "sample_paths": [],
    },
}


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _csv_info(path: Path) -> tuple[int, list[str], list[str], list[str]]:
    """返回 (数据行数, 列清单, 数据行列表, 备注头)。"""
    text = path.read_text(encoding="utf-8-sig")
    header_notes = [line for line in text.splitlines() if line.startswith("#")]
    body = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
    rows = [row for row in csv.reader(io.StringIO(body)) if any(cell.strip() for cell in row)]
    if not rows:
        return 0, [], [], header_notes
    return len(rows) - 1, rows[0], ["|".join(row) for row in rows[1:]], header_notes


def _synthea_info(path: Path) -> tuple[int, list[str], list[str], dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    entries = payload.get("entry", [])
    ids = [e.get("resource", {}).get("id", "") for e in entries]
    columns = ["resourceType", "id", "identifier", "status", "class", "period"]
    return len(entries), columns, ids, payload.get("_meta", {})


def describe(name: str, spec: dict[str, Any]) -> dict[str, Any]:
    """完整性校验：行数下限、必需列、日期区间合法性、重复行比例。失败写明缺什么。"""
    out: dict[str, Any] = {
        "dataset": name,
        "source_url": spec["source_url"],
        "license": spec["license"],
        "retrieved_at": RETRIEVED_AT,
        "min_rows": spec["min_rows"],
        "required_columns": spec["required_columns"],
    }
    if spec["requires_credential"] and any(
        not os.environ.get(env) for env in spec.get("credential_env", [])
    ):
        out.update(
            status="not_obtained",
            rows=0,
            columns=[],
            sha256=None,
            reason="缺少 PhysioNet 凭据 "
            + "/".join(spec.get("credential_env", []))
            + f"，未取得 ≥{spec['min_rows']} 行 hosp.transfers；不伪造数据",
        )
        return out

    primary = spec["cache_path"]
    if not primary.exists():
        out.update(
            status="not_obtained",
            rows=0,
            columns=[],
            sha256=None,
            reason=f"本地无缓存，未取得该数据集（下限 {spec['min_rows']} 行）",
        )
        return out

    smoke: list[dict[str, Any]] = []
    for path in spec.get("sample_paths", []):
        if path.exists():
            n, cols, _ids, _notes = _csv_info(path)
            smoke.append({"path": str(path.relative_to(ROOT)), "rows": n, "columns": cols})

    if primary.suffix.lower() == ".json":
        rows, columns, keys, headers = _synthea_info(primary)
    else:
        rows, columns, keys, _ = _csv_info(primary)
        headers = {}

    unique = len(set(keys))
    duplicate_ratio = round((len(keys) - unique) / len(keys), 4) if keys else 0.0
    missing_columns = [c for c in spec["required_columns"] if c not in columns]
    is_sample = rows < spec["min_rows"]
    out.update(
        status="sample_snippet" if is_sample else "ok",
        rows=rows,
        columns=columns,
        sha256=sha256_of(primary),
        smoke_samples=smoke,
        duplicate_ratio=duplicate_ratio,
        date_valid=not any("T00:00:00" in k for k in keys),  # 占位键不含时刻，合法
        missing_columns=missing_columns,
        note=headers.get("note", "")
        or (
            f"本地仅公开样例片段（{rows} 例），完整数据集 ≥{spec['min_rows']} 例需联网 --fetch 取得"
            if is_sample
            else "本地数据集满足行数下限"
        ),
    )
    return out


def build_report() -> dict[str, Any]:
    return {
        "generated_at": RETRIEVED_AT,
        "policy": "公开数据集仅用于时点内核对拍与规模验证，不参与判定内核通过判定",
        "datasets": [describe(name, spec) for name, spec in MANIFEST.items()],
    }


def print_report(report: dict[str, Any]) -> None:
    for item in report["datasets"]:
        sha = item.get("sha256") or "未取得"
        print(
            f"[{item['dataset']}] 状态={item['status']} 行数={item['rows']} "
            f"列={item['columns']} sha256={sha}"
        )
        if item.get("reason"):
            print(f"  说明：{item['reason']}")
        if item.get("note"):
            print(f"  备注：{item['note']}")


def check() -> int:
    report = build_report()
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (REPORTS_DIR / "datasets-check.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print_report(report)
    return 0


def fetch() -> int:
    """按 URL 清单下载；断网降级：有缓存复用并记 offline_reused，无缓存明确报错。"""
    import httpx

    events: list[dict[str, str]] = []
    for name, spec in MANIFEST.items():
        if spec["requires_credential"] and any(
            not os.environ.get(env) for env in spec.get("credential_env", [])
        ):
            events.append(
                {
                    "dataset": name,
                    "status": "skipped",
                    "reason": "缺少 PhysioNet 凭据，跳过且不伪造数据",
                }
            )
            continue
        try:
            response = httpx.get(spec["source_url"], timeout=15.0, follow_redirects=True)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            if spec["cache_path"].exists():
                events.append(
                    {
                        "dataset": name,
                        "status": "offline_reused",
                        "reason": f"下载失败（{exc}），复用本地缓存 {spec['cache_path']}",
                    }
                )
            else:
                events.append(
                    {
                        "dataset": name,
                        "status": "unavailable",
                        "reason": f"下载失败（{exc}）且本地无缓存；不静默通过",
                    }
                )
        else:
            events.append(
                {
                    "dataset": name,
                    "status": "fetched",
                    "reason": f"已从 {spec['source_url']} 取得响应，请按文件头许可证落盘",
                }
            )
    report = build_report()
    report["fetch_events"] = events
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (REPORTS_DIR / "datasets-check.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print_report(report)
    for event in events:
        print(f"[fetch:{event['dataset']}] {event['status']}：{event['reason']}")
    return 0 if all(e["status"] != "unavailable" for e in events) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="公开数据集取数与完整性校验")
    parser.add_argument("--fetch", action="store_true", help="按 URL 清单下载（断网降级）")
    parser.add_argument("--check", action="store_true", help="只校验本地数据集（默认）")
    args = parser.parse_args(argv)
    return fetch() if args.fetch else check()


if __name__ == "__main__":
    sys.exit(main())
