"""终端渲染层：三屏（批次摘要 / 差异表 / 依据片段）的信息架构与灰度骨架。

本产品的终端只有三屏，各有各的活：

* **批次摘要**——确认「这批跑完了」：批次标识、住院人数、差异条数、口径版本、模型状态灯；
* **差异表**——唯一主角屏：谁、计了几天、实算几天、差几天、凭什么；
* **依据片段**——凭什么、按哪张单据的哪一段改：判定 → 单据行 → 原始文件行的出处链。

分工：``screens`` 定义字段与层级，``states`` 给加载 / 空 / 错三态容器位置，
``samples`` 提供撑版面的固定样例，``plain`` 画无色纯文本，``rich_view`` 画着色版，
``demo`` 负责模式判定与逐屏编排。

着色与否只影响**怎么画**，不影响**画什么**：两种模式下三屏的信息架构完全一致。
"""

from __future__ import annotations

from .demo import RenderMode, render_demo, resolve_mode
from .samples import SAMPLE_BANNER, demo_diff_table, demo_evidence, demo_summary
from .screens import (
    MODEL_STATE_SEMANTIC,
    MODEL_STATE_SYMBOL,
    DiffRow,
    DiffTableScreen,
    EvidenceScreen,
    EvidenceStep,
    Metric,
    SummaryScreen,
    format_diff,
    format_days,
    paginate,
)
from .states import EMPTY, ERROR, LOADING, READY, STATES, StateSlot, state_slot

__all__ = [
    "DiffRow",
    "DiffTableScreen",
    "EMPTY",
    "ERROR",
    "EvidenceScreen",
    "EvidenceStep",
    "LOADING",
    "MODEL_STATE_SEMANTIC",
    "MODEL_STATE_SYMBOL",
    "Metric",
    "READY",
    "RenderMode",
    "SAMPLE_BANNER",
    "STATES",
    "StateSlot",
    "SummaryScreen",
    "demo_diff_table",
    "demo_evidence",
    "demo_summary",
    "format_diff",
    "format_days",
    "paginate",
    "render_demo",
    "resolve_mode",
    "state_slot",
]
