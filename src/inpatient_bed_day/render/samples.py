"""固定样例数据：三屏灰度骨架用来撑版面的那一批行。

这些是**样例**，不是真实批次：住院号一律 ``ENC-DEMO-0xx`` 占位串，
批次标识用 ``batch-demo-001``，不写拟真的住院号、批号或患者信息。
灰度骨架阶段不接真实数据——真实批次由 ``nightly`` 跑出来，
三屏接真实数据在导出包与 explain 任务落地。

样例的形状取自 ``tests/samples/bed-inbox/demo-day/`` 的真实形态
（护理站登记本 xlsx + HIS 费用明细 csv），因此列名、行号出处、
依据三元组（入科 / 出院 / 计费天数）与真跑出来的一致。
"""

from __future__ import annotations

from .screens import (
    DiffRow,
    DiffTableScreen,
    EvidenceScreen,
    EvidenceStep,
    Metric,
    SummaryScreen,
)

__all__ = [
    "demo_diff_table",
    "demo_evidence",
    "demo_summary",
    "SAMPLE_BANNER",
]

#: 演示横幅：这批数字是样例，别当成真实批次。
SAMPLE_BANNER = "灰度骨架 · 固定样例数据（非真实批次，不含任何真实住院信息）"


def demo_summary() -> SummaryScreen:
    """批次摘要屏的样例数据。

    差异条数是这一屏唯一被强调的数字（``emphasis=True``），
    其余指标同权重——一屏一个主角。
    """
    return SummaryScreen(
        title="住院按日计费天数核算 · 批次摘要",
        batch_id="batch-demo-001",
        reference_time="2026-03-13T23:59:59+08:00",
        policy_version="policy-2026.11-r1",
        model_state="模型可用",
        model_state_note="抽取网关可达，自由文本已结构化",
        metrics=(
            Metric("差异条数", 6, emphasis=True),
            Metric("住院人数", 28),
            Metric("待确认条数", 3),
            Metric("脏行条数", 2),
        ),
    )


def demo_diff_table() -> DiffTableScreen:
    """差异表屏的样例数据。

    前两行是命中（差值为正，染错误色），后两行未命中（零与负数，染正常色）——
    两个方向都要在骨架里看得到，否则着色规则没地方验。
    """
    rows = (
        DiffRow(
            encounter_no="ENC-DEMO-001",
            fee_item_name="床位费（按日）",
            period_start="2026-03-01",
            period_end="2026-03-13",
            billed_days=13,
            restored_days=10,
            diff_days=3,
            verdict="命中",
            basis_rows="3 | 4 | 2",
        ),
        DiffRow(
            encounter_no="ENC-DEMO-001",
            fee_item_name="监护费（按日）",
            period_start="2026-03-01",
            period_end="2026-03-11",
            billed_days=11,
            restored_days=10,
            diff_days=1,
            verdict="命中",
            basis_rows="3 | 4 | 3",
        ),
        DiffRow(
            encounter_no="ENC-DEMO-003",
            fee_item_name="床位费（按日）",
            period_start="2026-03-05",
            period_end="2026-03-12",
            billed_days=8,
            restored_days=8,
            diff_days=0,
            verdict="未命中",
            basis_rows="6 | 7 | 5",
        ),
        DiffRow(
            encounter_no="ENC-DEMO-003",
            fee_item_name="监护费（按日）",
            period_start="2026-03-05",
            period_end="2026-03-11",
            billed_days=7,
            restored_days=8,
            diff_days=-1,
            verdict="未命中",
            basis_rows="6 | 7 | 6",
        ),
    )
    return DiffTableScreen(
        title="差异表 · 本批按日计费项目天数差异",
        columns=(
            "住院号",
            "费用项目",
            "账期",
            "计费天数",
            "还原占床天数",
            "差值天数",
            "判定",
            "依据行号",
        ),
        rows=rows,
        focus_index=0,
    )


def demo_evidence() -> EvidenceScreen:
    """依据片段屏的样例数据：焦点行（ENC-DEMO-001 床位费）的出处链。

    四步：差异行 → 入科单据行 → 出院单据行 → 费用明细行，
    外加「当时那版事实」的四个时间窗。
    """
    return EvidenceScreen(
        title="依据片段 · ENC-DEMO-001 床位费（按日）",
        rule_id="R1",
        clause="《医疗保障基金使用监督管理条例》（国务院令第735号）第38条第3项",
        quote="按日计费项目收费数量大于实际住院天数",
        steps=(
            EvidenceStep(
                index=1,
                label="差异行",
                ref="verdicts.csv#1（床位费（按日））",
                excerpt="ENC-DEMO-001 床位费（按日） 账期 2026-03-01 ~ 2026-03-13 计费 13 天 还原 10 天 差 +3 天",
            ),
            EvidenceStep(
                index=2,
                label="单据行",
                ref="外出请假与借用床登记.xlsx#3（入科时刻）",
                excerpt="入科 2026-03-01 08:00",
            ),
            EvidenceStep(
                index=3,
                label="单据行",
                ref="外出请假与借用床登记.xlsx#4（出院时刻）",
                excerpt="出院 2026-03-10 10:00",
            ),
            EvidenceStep(
                index=4,
                label="单据行",
                ref="床位费明细.csv#2（计费天数）",
                excerpt="床位费（按日） 账期 2026-03-01 ~ 2026-03-13 计费 13 天",
            ),
        ),
        windows=(
            ("valid_at", "2026-03-13T23:59:59+08:00"),
            ("invalid_at", "—（事实仍有效）"),
            ("expired_at", "—"),
            ("reference_time", "2026-03-13T23:59:59+08:00"),
        ),
        policy_version="policy-2026.11-r1",
    )
