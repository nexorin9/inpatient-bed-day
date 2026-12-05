"""红线判定（竖切版）：R1 按日计费天数大于还原占床天数。

**判定必须可溯源**：结论里带得住文号与条款，而不是只给一个结论标签。
R1 的依据是《医疗保障基金使用监督管理条例》（国务院令第735号）第38条第3项，
在医保违规负面清单 §3.3 的具体表述是「按日计费项目收费数量大于实际住院天数」。

R1/R2 属负面清单 §5 明列的「数据可比对型」——**可 100% 规则引擎落地**，
模型不参与判定；模型只负责把自由文本变成可核对的结构化事件。

拒判（abstain）是正确行为，不是偷懒：口径未定、证据不足、字段缺失、住院号重复四类
一律不进写回清单，也**不得**降级成「没问题」。

本模块是竖切版本；任务 11 / 39 / 40 / 41 会在其基础上补齐 R2 / R5、拒判分类
与混淆矩阵，并迁入 ``facts/rules.py``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .models import BasisRef, FeeLine
from .timeline import POLICY_VERSION, RestoredDays

# R1 的依据三元组：条款出处 + 原文 + 案例锚点
R1_RULE_ID = "R1"
R1_VIOLATION = "超标准收费"
R1_CLAUSE = "《医疗保障基金使用监督管理条例》（国务院令第735号）第38条第3项"
R1_SOURCE = "domain/rules/医保违规负面清单.md §3.3（超标准收费表现形式）"
R1_QUOTE = "按日计费项目收费数量大于实际住院天数"
R1_CASE = "domain/cases/fraud_review_cases.json fraud-004"
R1_BASIS_TEXT = (
    f"依据：{R1_CLAUSE}；医保违规负面清单 §3.3「{R1_QUOTE}」"
)


@dataclass
class Verdict:
    """一条判定结论。"""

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

    @property
    def basis_refs(self) -> str:
        """出处的可读串：``文件#行号(字段)``，供导出包与 explain 命令回指。"""
        return "; ".join(f"{b.source_file}#{b.row_no}({b.field})" for b in self.basis)

    @property
    def basis_rows(self) -> str:
        """行号串，与 :attr:`basis_refs` 按位对齐：``3 | 4 | 2``。"""
        return " | ".join(str(b.row_no) for b in self.basis)

    @property
    def basis_files(self) -> str:
        """来源文件串，与 :attr:`basis_refs` 按位对齐。"""
        return " | ".join(b.source_file for b in self.basis)


def _excerpt(text: str, limit: int = 60) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def judge_r1(fee: FeeLine, restored: RestoredDays) -> Verdict | None:
    """R1：计费天数 > 还原占床天数 → 超标准收费。

    还原天数为暂算（未闭合住院）或处于口径待定 / 证据不足状态时**不出结论**，
    该行进待确认清单。返回 ``None`` 表示本条不可判定。
    """
    if not restored.is_judgeable or restored.days is None:
        return None

    diff = round(fee.billed_days - restored.days, 2)
    basis: list[BasisRef] = []

    if restored.admit_row is not None:
        basis.append(
            BasisRef(
                source_file=restored.admit_source_file or "登记本",
                row_no=restored.admit_row,
                field="入科时刻",
                excerpt=_excerpt(f"入科 {restored.admit_at:%Y-%m-%d %H:%M}" if restored.admit_at else ""),
            )
        )
    if restored.discharge_row is not None:
        basis.append(
            BasisRef(
                source_file=restored.discharge_source_file or "登记本",
                row_no=restored.discharge_row,
                field="出院时刻",
                excerpt=_excerpt(f"出院 {restored.discharge_at:%Y-%m-%d %H:%M}" if restored.discharge_at else ""),
            )
        )
    basis.append(
        BasisRef(
            source_file=fee.source_file,
            row_no=fee.row_no,
            field="计费天数",
            excerpt=_excerpt(
                f"{fee.fee_item_name} 账期 {fee.period_start} ~ {fee.period_end} 计费 {fee.billed_days:g} 天"
            ),
        )
    )

    return Verdict(
        rule_id=R1_RULE_ID,
        hit=diff > 0,
        violation=R1_VIOLATION if diff > 0 else None,
        diff_days=diff,
        billed_days=fee.billed_days,
        restored_days=restored.days,
        fee_item_code=fee.fee_item_code,
        fee_item_name=fee.fee_item_name,
        encounter_no=fee.encounter_no,
        period_start=fee.period_start,
        period_end=fee.period_end,
        basis=basis,
    )


__all__ = [
    "R1_BASIS_TEXT",
    "R1_CASE",
    "R1_CLAUSE",
    "R1_QUOTE",
    "R1_RULE_ID",
    "R1_SOURCE",
    "R1_VIOLATION",
    "Verdict",
    "judge_r1",
]
