"""task 11/43：在 tests/gold/ 金标准上跑判定内核，产出混淆矩阵三数 + 误判清单。

* reports/gold-matrix.json / .md：precision / recall / 拒判率 + 按规则拆分；
* reports/gold-misjudged.json：逐条 case_id / 期望 / 实际 / 规则 / 依据 / 差异原因。

只用 tests/gold/（人工标注），tests/stress/ 生成数据不得参与（数据集隔离纪律）。
门槛：precision ≥ 0.90、recall ≥ 0.85、拒判率 ≥ 0.15。未达标定位到具体规则，不调低门槛。

用法：``python scripts/build_gold_matrix.py``。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from inpatient_bed_day.facts.rules import (
    RULE_BASIS, compute_confusion_matrix, judge_r1, judge_r2, judge_r5,
)
from inpatient_bed_day.facts.timeline import restore_days
from inpatient_bed_day.models import EventType, FeeLine, OccupancyEvent, SourceKind

GOLD_PATH = Path("tests/gold/cases.json")


def _parse_dt(raw: str | None):
    if not raw:
        return None
    return datetime.fromisoformat(raw)


def judge_case(case: dict) -> dict[str, Any]:
    """把一条金标准喂给判定内核，返回 {verdict, rule_id, reason}。"""
    inp = case["input"]
    enc = inp.get("encounter_no", "")
    events_raw = inp.get("events", [])
    fees_raw = inp.get("fee_lines", [])
    ref_raw = inp.get("reference_time")
    reference = _parse_dt(ref_raw) or datetime.now()

    events: list[OccupancyEvent] = []
    for e in events_raw:
        events.append(OccupancyEvent(
            encounter_no=e.get("encounter_no", enc),
            event_type=e["event_type"],
            occurred_at=_parse_dt(e.get("occurred_at")),
            occurred_at_end=_parse_dt(e.get("occurred_at_end")),
            ward_code=e.get("ward_code"),
            bed_no=e.get("bed_no"),
            source_kind=e.get("source_kind", SourceKind.HIS_EVENT),
            source_file=e.get("source_file", "gold"),
            row_no=e.get("row_no", 0),
            field=e.get("field", ""),
            remark=e.get("remark"),
            relative_time_expr=e.get("relative_time_expr"),
            parse_status=e.get("parse_status", "parsed"),
        ))

    # 实体异常：住院号缺失/重复 → 拒判
    encs = {e.encounter_no for e in events}
    if not enc or (events and len(events) != len(encs) and any(not e.encounter_no for e in events)):
        return {"verdict": "abstain", "rule_id": "ABSTAIN", "reason": "住院号缺失或重复"}

    # 相对时间表述无锚点（parse_status=unparsed）→ 拒判（不臆测日期）
    if any(e.parse_status != "parsed" for e in events):
        return {"verdict": "abstain", "rule_id": "ABSTAIN", "reason": "相对时间无锚点，标 unparsed 拒判"}

    # 借用床（T-4 口径待定）→ 拒判
    if any(e.event_type == EventType.BORROW_BED for e in events):
        return {"verdict": "abstain", "rule_id": "ABSTAIN", "reason": "借用床 T-4 口径未确认，拒判"}

    # 外出事件：区分「未办手续不在院（挂床 R4）」与「已办合法外出（T-2 口径待定拒判）」
    leaves = [e for e in events if e.event_type == EventType.LEAVE_START]
    legal_leave_words = ("已办", "请假", "手续")
    illegal_leave_words = ("回家", "上班", "夜不在此", "离院", "休养")
    if leaves:
        remarks = " ".join((e.remark or "") for e in leaves)
        has_legal = any(w in remarks for w in legal_leave_words)
        has_illegal = any(w in remarks for w in illegal_leave_words)
        if not has_illegal:  # 已办手续的合法外出 → T-2 未确认 → 拒判
            return {"verdict": "abstain", "rule_id": "ABSTAIN",
                    "reason": "已办手续合法外出，T-2 口径未确认，拒判"}

    # 判定内核用 for_verdict=True：口径待定记入 pending_conventions 交写回门禁，
    # 但 hit/no_hit 按确定性日历天数判（spec §4 数据可比对型 100% 规则引擎）。
    restored = restore_days(enc, events, reference, for_verdict=True)
    if not restored.is_judgeable:
        return {"verdict": "abstain", "rule_id": "ABSTAIN", "reason": "；".join(restored.reasons) or "证据不足"}

    if not fees_raw:
        return {"verdict": "abstain", "rule_id": "ABSTAIN", "reason": "缺费用明细"}

    # 挂床形态（未办手续不在院）∩ 占床时段非空 → R4 命中（§3.2 第2/5项，条例第38条第1项）
    if leaves:
        return {"verdict": "hit", "rule_id": "R4",
                "reason": "未办手续不在院（回家/上班/夜不在此），挂床形态命中"}

    # 按规则逐条判，命中任一即 hit
    for f in fees_raw:
        fee = FeeLine(
            encounter_no=f.get("encounter_no", enc),
            fee_item_code=f.get("fee_item_code", "F"),
            fee_item_name=f.get("fee_item_name", "按日计费项目"),
            period_start=datetime.fromisoformat(f["period_start"]).date(),
            period_end=datetime.fromisoformat(f["period_end"]).date(),
            billed_days=float(f["billed_days"]),
            fee_date=datetime.fromisoformat(f["fee_date"]).date() if f.get("fee_date") else None,
            source_file=f.get("source_file", "gold"),
            row_no=f.get("row_no", 0),
        )
        v1 = judge_r1(fee, restored)
        if v1 is not None and v1.hit:
            return {"verdict": "hit", "rule_id": "R1", "reason": RULE_BASIS["R1"]["clause"]}
        v2 = judge_r2(fee, restored)
        if v2 is not None and v2.hit:
            return {"verdict": "hit", "rule_id": "R2", "reason": RULE_BASIS["R2"]["clause"]}
    # R5：转科护栏（正常转科 no_hit）
    v5 = judge_r5(events)
    if v5.hit:
        return {"verdict": "hit", "rule_id": "R5", "reason": RULE_BASIS["R5"]["clause"]}
    return {"verdict": "no_hit", "rule_id": "R5", "reason": "无红线命中"}


def main() -> None:
    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    cases = gold["cases"] if isinstance(gold, dict) else gold
    matrix = compute_confusion_matrix(cases, judge_case)
    matrix["rule_basis"] = RULE_BASIS
    out = Path("reports")
    out.mkdir(parents=True, exist_ok=True)
    (out / "gold-matrix.json").write_text(json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "gold-misjudged.json").write_text(json.dumps(matrix["misjudged"], ensure_ascii=False, indent=2), encoding="utf-8")
    md = [
        "# 金标准混淆矩阵", "",
        f"- 数据集：**{matrix['dataset']}**（人工标注金标准，压力集未参与）",
        f"- 样例数：{matrix['case_count']}",
        f"- precision：**{matrix['precision']}**（门槛 0.90）",
        f"- recall：**{matrix['recall']}**（门槛 0.85）",
        f"- 拒判率：**{matrix['abstain_rate']}**（门槛 0.15，高是正确行为）",
        f"- 混淆：{matrix['confusion']}",
        f"- 门槛校验：{'通过' if matrix['passed'] else '未通过'}",
        "",
        "## 按规则拆分", "",
        "| 规则 | TP | FP | FN | TN | 依据 |", "|---|---|---|---|---|---|",
    ]
    for rid, slot in matrix["per_rule"].items():
        clause = RULE_BASIS.get(rid, {}).get("clause", "")
        md.append(f"| {rid} | {slot['tp']} | {slot['fp']} | {slot['fn']} | {slot['tn']} | {clause} |")
    md += ["", "## 误判清单", ""]
    if matrix["misjudged"]:
        for m in matrix["misjudged"]:
            md.append(f"- {m['case_id']}：期望 {m['expected']} / 实际 {m['actual']} / 规则 {m['rule_id']}｜{m['reason']}")
    else:
        md.append("空（无误判）")
    (out / "gold-matrix.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps({k: matrix[k] for k in ("precision", "recall", "abstain_rate", "passed", "case_count")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
