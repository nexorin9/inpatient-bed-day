"""红线判定内核：R1 / R2 / R5 + 拒判分类 + 混淆矩阵。

判定必须可溯源：每条规则的结论都带回 **文件 + 文号 + 条款 + 原文**，
不是只给一个标签。R1/R2/R5 属负面清单 §5「数据可比对型」，100% 确定性规则引擎，
模型不参与定性；R6–R9 无官方依据（经验推断），进待确认清单。

依据原文（domain/rules/医保违规负面清单.md）：

* §3.3 超标准收费：「按日计费项目收费数量大于实际住院天数」（上位依据
  国务院令第735号《医疗保障基金使用监督管理条例》第38条第3项）；
* §4 第6项：「费用发生日期超出住院日期范围，或一次性补传费用明细」；
* §3.1 第1项：「同一医院以转科治疗形式重新办理出入院手续」（分解住院，防误判护栏）。

拒判（abstain）是正确行为：口径未定、证据不足、字段缺失、实体异常四类一律
不进写回清单，也**不得**降级成「没问题」。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from ..models import BasisRef, EventType, FeeLine, OccupancyEvent
from .timeline import POLICY_VERSION, RestoredDays

# --------------------------------------------------------------------------
# 依据常量（逐字引用，测试逐字断言）
# --------------------------------------------------------------------------

ORDINANCE = "《医疗保障基金使用监督管理条例》（国务院令第735号）第38条"
NEGATIVE_LIST = "domain/rules/医保违规负面清单.md"

R1_RULE_ID = "R1"
R1_VIOLATION = "超标准收费"
R1_CLAUSE = f"{ORDINANCE}第3项"
R1_SOURCE = f"{NEGATIVE_LIST} §3.3（超标准收费表现形式）"
R1_QUOTE = "按日计费项目收费数量大于实际住院天数"
R1_CASE = "domain/cases/fraud_review_cases.json fraud-004"
R1_BASIS_TEXT = f"依据：{R1_CLAUSE}；医保违规负面清单 §3.3「{R1_QUOTE}」"

R2_RULE_ID = "R2"
R2_VIOLATION = "费用发生日期不在住院期间"
R2_CLAUSE = f"{ORDINANCE}；{NEGATIVE_LIST} §4 第6项"
R2_QUOTE = "费用发生日期超出住院日期范围，或一次性补传费用明细"
R2_CASE = "domain/cases/settlement_qc_cases.json qc-004"
R2_BASIS_TEXT = f"依据：{R2_CLAUSE}「{R2_QUOTE}」"

R5_RULE_ID = "R5"
R5_VIOLATION = "分解住院"
R5_CLAUSE = f"{ORDINANCE}；{NEGATIVE_LIST} §3.1 第1项"
R5_QUOTE = "同一医院以转科治疗形式重新办理出入院手续"
R5_CASE = "domain/cases/fraud_review_cases.json fraud-002"
R5_BASIS_TEXT = f"依据：{R5_CLAUSE}「{R5_QUOTE}」（正常转科不构成分解住院，防误判护栏）"

#: 规则依据表（与 tests/gold/rules.json、spec.md §4 对齐）
RULE_BASIS: dict[str, dict[str, str]] = {
    "R1": {"rule_id": "R1", "operator": "billed_days > restored_days", "clause": R1_CLAUSE,
           "source": R1_SOURCE, "quote": R1_QUOTE, "judgeable": "可判定", "case": R1_CASE},
    "R2": {"rule_id": "R2", "operator": "fee_date ∉ [admit, discharge]", "clause": R2_CLAUSE,
           "source": f"{NEGATIVE_LIST} §4 第6项", "quote": R2_QUOTE, "judgeable": "可判定", "case": R2_CASE},
    "R3": {"rule_id": "R3", "operator": "字段名口径对齐", "clause": "医保办发〔2021〕34号 §2 实际住院天数",
           "source": "domain/dictionaries/医保结算清单字段规范.md §2", "quote": "实际住院天数",
           "judgeable": "可判定（字段级）", "case": ""},
    "R4": {"rule_id": "R4", "operator": "外出时段 ∩ 占床时段", "clause": f"{ORDINANCE}第1项（挂床住院）",
           "source": f"{NEGATIVE_LIST} §3.2", "quote": "住院期间在单位上班或回家休养",
           "judgeable": "半可判定（T-2 口径待定）", "case": "domain/cases/fraud_review_cases.json fraud-010"},
    "R5": {"rule_id": "R5", "operator": "transfer vs 重新出入院", "clause": R5_CLAUSE,
           "source": f"{NEGATIVE_LIST} §3.1 第1项", "quote": R5_QUOTE,
           "judgeable": "可判定（防误判护栏）", "case": R5_CASE},
    "R6": {"rule_id": "R6", "operator": "—", "clause": "无官方条款", "source": "—", "quote": "跨零点如何拆",
           "judgeable": "经验推断（T-1）", "case": ""},
    "R7": {"rule_id": "R7", "operator": "—", "clause": "无官方条款", "source": "—", "quote": "外出请假是否占床计费",
           "judgeable": "经验推断（T-2）", "case": ""},
    "R8": {"rule_id": "R8", "operator": "—", "clause": "无", "source": "—", "quote": "转科当日归属哪一科",
           "judgeable": "经验推断（T-3）", "case": ""},
    "R9": {"rule_id": "R9", "operator": "—", "clause": "无", "source": "—", "quote": "借用床是否计费",
           "judgeable": "经验推断（T-4）", "case": ""},
}


# --------------------------------------------------------------------------
# 判定结果
# --------------------------------------------------------------------------


@dataclass
class Verdict:
    """一条判定结论（命中 / 未命中 / 拒判）。"""

    rule_id: str
    hit: bool
    violation: str | None
    diff_days: float
    billed_days: float
    restored_days: float
    fee_item_code: str
    fee_item_name: str
    encounter_no: str
    period_start: date
    period_end: date
    basis: list[BasisRef] = field(default_factory=list)
    basis_text: str = R1_BASIS_TEXT
    basis_clause: str = R1_CLAUSE
    policy_version: str = POLICY_VERSION
    abstain: bool = False
    abstain_code: str = ""
    reason: str = ""

    @property
    def basis_refs(self) -> str:
        return "; ".join(f"{b.source_file}#{b.row_no}({b.field})" for b in self.basis)

    @property
    def basis_rows(self) -> str:
        return " | ".join(str(b.row_no) for b in self.basis)

    @property
    def basis_files(self) -> str:
        return " | ".join(b.source_file for b in self.basis)


def _excerpt(text: str, limit: int = 60) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


# --------------------------------------------------------------------------
# R1：按日计费天数 > 还原占床天数
# --------------------------------------------------------------------------


def judge_r1(fee: FeeLine, restored: RestoredDays) -> Verdict | None:
    """R1：计费天数大于还原占床天数 → 超标准收费。

    还原天数为暂算（未闭合住院）或处于口径待定 / 证据不足 / 待裁定状态时
    **不出结论**（返回 None，进待确认清单）。
    """
    if not restored.is_judgeable or restored.days is None:
        return None
    diff = round(fee.billed_days - restored.days, 2)
    basis: list[BasisRef] = []
    if restored.admit_row is not None:
        basis.append(BasisRef(
            source_file=restored.admit_source_file or "登记本", row_no=restored.admit_row,
            field="入科时刻", excerpt=_excerpt(f"入科 {restored.admit_at:%Y-%m-%d %H:%M}" if restored.admit_at else ""),
        ))
    if restored.discharge_row is not None:
        basis.append(BasisRef(
            source_file=restored.discharge_source_file or "登记本", row_no=restored.discharge_row,
            field="出院时刻", excerpt=_excerpt(f"出院 {restored.discharge_at:%Y-%m-%d %H:%M}" if restored.discharge_at else ""),
        ))
    basis.append(BasisRef(
        source_file=fee.source_file, row_no=fee.row_no, field="计费天数",
        excerpt=_excerpt(f"{fee.fee_item_name} 账期 {fee.period_start} ~ {fee.period_end} 计费 {fee.billed_days:g} 天"),
    ))
    return Verdict(
        rule_id=R1_RULE_ID, hit=diff > 0, violation=R1_VIOLATION if diff > 0 else None,
        diff_days=diff, billed_days=fee.billed_days, restored_days=restored.days,
        fee_item_code=fee.fee_item_code, fee_item_name=fee.fee_item_name,
        encounter_no=fee.encounter_no, period_start=fee.period_start, period_end=fee.period_end,
        basis=basis, basis_text=R1_BASIS_TEXT, basis_clause=R1_CLAUSE,
    )


# --------------------------------------------------------------------------
# R2：费用发生日期不在住院期间
# --------------------------------------------------------------------------


def judge_r2(
    fee: FeeLine,
    restored: RestoredDays,
    *,
    admission_date: date | None = None,
    discharge_date: date | None = None,
    bulk_reupload: bool = False,
) -> Verdict | None:
    """R2：费用发生日期不在 ``[入院, 出院]`` 内即命中（端点包含，不命中）。

    ``bulk_reupload=True`` 表示同批多行费用日期相同且集中补传（违规形态）。
    住院区间开口（未出院）时以 reference_time 暂为区间末并标暂算，不出结论。
    """
    if not restored.is_judgeable or restored.days is None:
        return None
    if restored.unclosed:
        return None
    admit_d = admission_date or (restored.admit_at.date() if restored.admit_at else None)
    disch_d = discharge_date or (restored.discharge_at.date() if restored.discharge_at else None)
    if admit_d is None or disch_d is None:
        return None
    fee_d = fee.fee_date
    if fee_d is None:
        return None
    hit = fee_d < admit_d or fee_d > disch_d or bulk_reupload
    basis = [BasisRef(
        source_file=fee.source_file, row_no=fee.row_no, field="费用发生日期",
        excerpt=_excerpt(f"{fee.fee_item_name} 费用日期 {fee_d} 住院区间 [{admit_d}, {disch_d}]"),
    )]
    return Verdict(
        rule_id=R2_RULE_ID, hit=hit, violation=R2_VIOLATION if hit else None,
        diff_days=0.0, billed_days=fee.billed_days, restored_days=restored.days,
        fee_item_code=fee.fee_item_code, fee_item_name=fee.fee_item_name,
        encounter_no=fee.encounter_no, period_start=fee.period_start, period_end=fee.period_end,
        basis=basis, basis_text=R2_BASIS_TEXT, basis_clause=R2_CLAUSE,
    )


# --------------------------------------------------------------------------
# R5：转科不构成分解住院（防误判护栏）
# --------------------------------------------------------------------------


def judge_r5(
    events: list[OccupancyEvent],
    *,
    new_encounter_no: str | None = None,
    original_still_admitted: bool = False,
) -> Verdict:
    """R5：转科 / 床号变化本身**不得**判为分解住院。

    仅当出现新住院号且原住院未出院时判「分解住院形态」。与 fraud-002
    「正常转科不构成分解住院」期望一致。
    """
    hit = bool(new_encounter_no) and original_still_admitted
    basis = [
        BasisRef(source_file=e.source_file, row_no=e.row_no, field=e.event_type.value,
                 excerpt=_excerpt(e.remark or e.event_type.value))
        for e in events if e.event_type in (EventType.TRANSFER, EventType.BED_CHANGE)
    ]
    return Verdict(
        rule_id=R5_RULE_ID, hit=hit, violation=R5_VIOLATION if hit else None,
        diff_days=0.0, billed_days=0.0, restored_days=0.0,
        fee_item_code="", fee_item_name="转科事件",
        encounter_no=new_encounter_no or (events[0].encounter_no if events else ""),
        period_start=date.min, period_end=date.min,
        basis=basis, basis_text=R5_BASIS_TEXT, basis_clause=R5_CLAUSE,
    )


# --------------------------------------------------------------------------
# 拒判分类（task 42）
# --------------------------------------------------------------------------

ABSTAIN_CODES = {
    "口径待定": "ABSTAIN_CONVENTION_PENDING",
    "证据不足": "ABSTAIN_EVIDENCE_INSUFFICIENT",
    "字段缺失": "ABSTAIN_FIELD_MISSING",
    "实体异常": "ABSTAIN_ENTITY_ANOMALY",
}


def classify_abstain(
    *,
    convention_pending: bool = False,
    evidence_insufficient: bool = False,
    field_missing: bool = False,
    entity_anomaly: bool = False,
    reason: str = "",
) -> Verdict | None:
    """四类拒判各给独立错误码；返回 None 表示无需拒判（可判）。"""
    mapping = [
        (entity_anomaly, "实体异常"),
        (field_missing, "字段缺失"),
        (convention_pending, "口径待定"),
        (evidence_insufficient, "证据不足"),
    ]
    for flag, kind in mapping:
        if flag:
            return Verdict(
                rule_id="ABSTAIN", hit=False, violation=None, diff_days=0.0,
                billed_days=0.0, restored_days=0.0, fee_item_code="", fee_item_name="",
                encounter_no="", period_start=date.min, period_end=date.min,
                abstain=True, abstain_code=ABSTAIN_CODES[kind], reason=reason or kind,
            )
    return None


# --------------------------------------------------------------------------
# 混淆矩阵（task 11 / 43）
# --------------------------------------------------------------------------


def compute_confusion_matrix(cases: list[dict], judge_fn) -> dict:
    """在金标准上跑判定内核，出 precision / recall / 拒判率三数 + 按规则拆分。

    ``cases`` 每条含 case_id / input / expected_verdict / is_negative；
    ``judge_fn(case) -> dict`` 返回 {verdict: hit|no_hit|abstain, rule_id, reason}。
    金标准里 expected_verdict=abstain 的拒判算正确行为，不当作漏检。
    """
    tp = fp = fn = tn = abstain_correct = abstain_total = 0
    per_rule: dict[str, dict[str, int]] = {}
    misjudged: list[dict] = []
    for case in cases:
        expected = case.get("expected_verdict")
        actual = judge_fn(case)
        got = actual.get("verdict", "no_hit")
        rid = actual.get("rule_id") or ""
        if rid:
            slot = per_rule.setdefault(rid, {"tp": 0, "fp": 0, "fn": 0, "tn": 0})
        else:
            slot = None
        if got == "abstain":
            abstain_total += 1
            if expected == "abstain":
                abstain_correct += 1
            else:
                fn += 1
                if slot is not None:
                    slot["fn"] += 1
                misjudged.append({
                    "case_id": case.get("case_id"), "expected": expected, "actual": got,
                    "rule_id": rid, "reason": actual.get("reason", "不应拒判却拒判"),
                })
            continue
        expected_hit = expected == "hit"
        actual_hit = got == "hit"
        if expected_hit and actual_hit:
            tp += 1
            if slot is not None:
                slot["tp"] += 1
        elif expected_hit and not actual_hit:
            fn += 1
            if slot is not None:
                slot["fn"] += 1
            misjudged.append({
                "case_id": case.get("case_id"), "expected": expected, "actual": got,
                "rule_id": rid, "reason": actual.get("reason", "漏检"),
            })
        elif not expected_hit and actual_hit:
            fp += 1
            if slot is not None:
                slot["fp"] += 1
            misjudged.append({
                "case_id": case.get("case_id"), "expected": expected, "actual": got,
                "rule_id": rid, "reason": actual.get("reason", "误判"),
            })
        else:
            tn += 1
            if slot is not None:
                slot["tn"] += 1
    total = len(cases) or 1
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    abstain_rate = abstain_total / total
    return {
        "dataset": "gold",
        "case_count": len(cases),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "abstain_rate": round(abstain_rate, 4),
        "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn,
                      "abstain_correct": abstain_correct, "abstain_total": abstain_total},
        "per_rule": per_rule,
        "misjudged": misjudged,
        "thresholds": {"precision": 0.90, "recall": 0.85, "abstain_rate": 0.15},
        "passed": precision >= 0.90 and recall >= 0.85 and abstain_rate >= 0.15,
    }


__all__ = [
    "ABSTAIN_CODES",
    "NEGATIVE_LIST",
    "ORDINANCE",
    "RULE_BASIS",
    "R1_BASIS_TEXT", "R1_CASE", "R1_CLAUSE", "R1_QUOTE", "R1_RULE_ID", "R1_SOURCE", "R1_VIOLATION",
    "R2_BASIS_TEXT", "R2_CASE", "R2_CLAUSE", "R2_QUOTE", "R2_RULE_ID", "R2_VIOLATION",
    "R5_BASIS_TEXT", "R5_CASE", "R5_CLAUSE", "R5_QUOTE", "R5_RULE_ID", "R5_VIOLATION",
    "Verdict", "classify_abstain", "compute_confusion_matrix", "judge_r1", "judge_r2", "judge_r5",
]
