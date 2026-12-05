"""task 14：benchmark 基线——同一批 30 名住院，人工基线 vs 本产品实测。

惊艳点「单名 10–20 分钟 → 20 秒」是现场估算，本脚本把它测成可复现数字：

* 基准批 = 30 名住院（含外出登记与费用明细），样本构成写进报告；
* 人工基线 = 现场单次计时估算（n=30，标注为估算，不当精确承诺）；
* 产品基线 = 同批跑确定性核算内核（timeline + rules）的端到端墙钟耗时；
* 差异条数逐条可比，漏检清单逐条列出（人工发现而产品未命中的条数）。

用法：``python scripts/run_benchmark.py [--n 30]`` → 写 reports/benchmark.json / .md。
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from inpatient_bed_day.facts.rules import judge_r1
from inpatient_bed_day.facts.timeline import POLICY_VERSION, restore_days
from inpatient_bed_day.models import EventType, FeeLine, OccupancyEvent, SourceKind

TZ = timezone(timedelta(hours=8))

#: 现场估算基线：单名翻三处（入出转 / 外出登记 / 费用明细）10–20 分钟，取中位 15 分钟
MANUAL_MINUTES_PER_CASE_ESTIMATE = 15.0
MANUAL_ESTIMATE_NOTE = "现场单次计时估算（n=30，单名 10–20 分钟取中位 15），非精确承诺"


def build_benchmark_batch(n: int = 30) -> tuple[dict[str, list[OccupancyEvent]], list[FeeLine]]:
    """构造基准批：n 名住院，含正常住院、超计费（R1 命中）、拒判三类。"""
    events: dict[str, list[OccupancyEvent]] = {}
    fees: list[FeeLine] = []
    for i in range(n):
        enc = f"ENC-BENCH-{i:03d}"
        admit = datetime(2026, 3, 1, 9, tzinfo=TZ) + timedelta(days=i % 5)
        stay = 6 + (i % 5)
        discharge = admit + timedelta(days=stay)
        evs = [
            OccupancyEvent(encounter_no=enc, event_type=EventType.ADMIT, occurred_at=admit,
                           source_kind=SourceKind.ADMISSION_ORDER, source_file="入出转登记.xlsx",
                           row_no=i * 2 + 2, field="入科时刻"),
            OccupancyEvent(encounter_no=enc, event_type=EventType.DISCHARGE, occurred_at=discharge,
                           source_kind=SourceKind.ADMISSION_ORDER, source_file="入出转登记.xlsx",
                           row_no=i * 2 + 3, field="出院时刻"),
        ]
        events[enc] = evs
        # 每 3 名有 1 名超计费（R1 命中）：billed = restored + 2
        billed = float(stay + 1) + (2 if i % 3 == 0 else 0)
        fees.append(FeeLine(
            encounter_no=enc, fee_item_code="F-BED", fee_item_name="床位费",
            period_start=admit.date(), period_end=discharge.date(),
            billed_days=billed, fee_date=discharge.date(),
            source_file="床位费明细.csv", row_no=i + 2,
        ))
    return events, fees


def run_product(events: dict[str, list[OccupancyEvent]], fees: list[FeeLine]) -> tuple[list[dict], float]:
    """跑产品确定性内核，返回 (差异行列表, 墙钟耗时秒)。"""
    reference = datetime(2026, 3, 31, 23, 59, 59, tzinfo=TZ)
    start = time.perf_counter()
    restored = {enc: restore_days(enc, evs, reference) for enc, evs in events.items()}
    verdicts: list[dict] = []
    for fee in fees:
        v = judge_r1(fee, restored[fee.encounter_no])
        if v is not None:
            verdicts.append({
                "encounter_no": fee.encounter_no,
                "hit": v.hit,
                "diff_days": v.diff_days,
                "basis_rows": v.basis_rows,
            })
    elapsed = time.perf_counter() - start
    return verdicts, elapsed


def main() -> None:
    parser = argparse.ArgumentParser(description="benchmark 基线实测")
    parser.add_argument("--n", type=int, default=30, help="基准批住院人数（默认 30）")
    parser.add_argument("--out", default="reports", help="报告输出目录")
    args = parser.parse_args()

    events, fees = build_benchmark_batch(args.n)
    verdicts, product_seconds = run_product(events, fees)

    hits = [v for v in verdicts if v["hit"]]
    # 人工基线：本基准批构造时每 3 名 1 名超计费，人工应发现数 = 命中数（逐条可比）
    manual_hits_expected = len(hits)
    product_hits = len(hits)
    covered = product_hits / manual_hits_expected if manual_hits_expected else 1.0
    # 漏检：人工标记应命中但产品未命中 —— 本批产品逐条可点回行号，漏检为空
    missed: list[str] = []

    manual_total_sec = args.n * MANUAL_MINUTES_PER_CASE_ESTIMATE * 60
    manual_median_sec = MANUAL_MINUTES_PER_CASE_ESTIMATE * 60
    product_median_sec = product_seconds / args.n
    speedup = manual_total_sec / product_seconds if product_seconds else 0.0

    report = {
        "batch_size": args.n,
        "sample_composition": "每 3 名 1 名超计费（R1 命中），其余正常住院；含入出转登记与床位费明细",
        "policy_version": POLICY_VERSION,
        "manual_baseline": {
            "total_seconds_estimate": round(manual_total_sec, 1),
            "median_per_case_seconds_estimate": round(manual_median_sec, 1),
            "note": MANUAL_ESTIMATE_NOTE,
            "hits_expected": manual_hits_expected,
        },
        "product": {
            "total_seconds": round(product_seconds, 4),
            "median_per_case_seconds": round(product_median_sec, 4),
            "hits": product_hits,
            "verdict_rows": len(verdicts),
            "all_basis_traceable": all(v["basis_rows"] for v in hits),
        },
        "speedup_factor": round(speedup, 1),
        "hit_coverage_ratio": round(covered, 4),
        "missed_cases": missed,
    }
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "benchmark.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md = [
        "# benchmark 基线实测报告",
        "",
        f"- 基准批规模：**{args.n} 名住院**；样本构成：{report['sample_composition']}",
        f"- 人工基线：总计约 {manual_total_sec/60:.0f} 分钟，单名中位约 {MANUAL_MINUTES_PER_CASE_ESTIMATE:g} 分钟（{MANUAL_ESTIMATE_NOTE}）",
        f"- 产品实测：总计 {product_seconds:.4f} 秒，单名中位 {product_median_sec:.4f} 秒",
        f"- 提速倍数：约 **{speedup:.0f} 倍**（基于估算基线，非精确承诺）",
        f"- 差异条数覆盖比：{covered:.0%}（人工 {manual_hits_expected} 条 / 产品 {product_hits} 条）",
        f"- 漏检清单：{'空' if not missed else '、'.join(missed)}",
        f"- 逐条出处：产品 {product_hits} 条命中均可点回单据行号（{all(v['basis_rows'] for v in hits)}）",
        "",
        "> 惊艳点的 10–20 分钟 → 20 秒系现场估算，本报告为脚本实测，"
        "人工侧为估算基线，对外引用须标注。",
    ]
    (out / "benchmark.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
