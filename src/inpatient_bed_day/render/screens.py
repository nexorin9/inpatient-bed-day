"""三屏的信息架构：每屏放什么、谁最显眼。

本模块只定义**字段与层级**，不渲染、不取数、不做业务判定：
着色渲染在 ``rich_view.py``，无色纯文本渲染在 ``plain.py``，
固定样例数据在 ``samples.py``，加载 / 空 / 错三态容器在 ``states.py``。

三屏分工（与 ``docs/concepts/visual-target.md`` 一致）：

* **批次摘要**：让人确认「这批跑完了」——批次标识、住院人数、差异条数、口径版本、
  模型状态灯。只占几行；**差异条数**是这一屏唯一被强调的数字，其余同权重
  （``docs/DESIGN.md`` §4：禁止一个屏幕出现两个同权重主角）。
* **差异表**：全产品的唯一主角屏——谁、计了几天、实算几天、差几天、凭什么。
  **差值天数**列最显眼（正数即超标准收费），数字列右对齐；表头随分页重复（粘性表头）。
* **依据片段**：凭什么、按哪张单据的哪一段改——判定 → 单据行 → 原始文件行的出处链，
  外加「当时那版事实」的四个时间窗。

灰度骨架阶段只固定**信息架构**：业务数据用固定样例数组渲染，
不接真实批次；接真实数据在导出包与 explain 任务落地。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence, TypeVar

__all__ = [
    "DiffRow",
    "DiffTableScreen",
    "EvidenceScreen",
    "EvidenceStep",
    "MODEL_STATE_SEMANTIC",
    "MODEL_STATE_SYMBOL",
    "Metric",
    "SummaryScreen",
    "format_days",
    "paginate",
]

#: 模型状态灯：状态文字 → 语义色名。颜色只是加强，状态另有文字与符号。
MODEL_STATE_SEMANTIC: dict[str, str] = {
    "模型可用": "success",
    "模型降级": "warning",
    "未接入模型": "muted-foreground",
}

#: 模型状态灯：状态文字 → 文本符号（非 emoji）。
MODEL_STATE_SYMBOL: dict[str, str] = {
    "模型可用": "√",
    "模型降级": "▲",
    "未接入模型": "■",
}


def format_days(value: float) -> str:
    """天数格式化：整数不带小数点，半天保留一位（0.5），差值带正负号。"""
    text = f"{value:g}"
    return text


def format_diff(value: float) -> str:
    """差值格式化：正数带 ``+`` 号，零不带号。"""
    if value > 0:
        return f"+{value:g}"
    return f"{value:g}"


T = TypeVar("T")


def paginate(rows: Sequence[T], page_size: int) -> list[list[T]]:
    """按页切分行，供「表头随分页重复」使用。

    空输入仍返回一页空列表——表头要出现，屏幕才不是空的。
    """
    if page_size <= 0:
        return [list(rows)]
    pages = [list(rows[start : start + page_size]) for start in range(0, len(rows), page_size)]
    return pages or [[]]


@dataclass(frozen=True)
class Metric:
    """摘要屏上的一个数字。

    ``emphasis`` 为真者是这一屏**唯一**被强调的数字（差异条数）；
    其余指标同权重，不得各自抢眼。
    """

    label: str
    value: int
    emphasis: bool = False


@dataclass(frozen=True)
class SummaryScreen:
    """批次摘要屏：确认「这批跑完了」。

    字段：批次标识、批次参考时点、口径版本、模型状态灯 + 四个计数指标。
    模型状态灯用「文字 + 符号 + 颜色」三重编码，颜色不单独承载含义。
    """

    title: str
    batch_id: str
    reference_time: str
    policy_version: str
    model_state: str
    model_state_note: str
    metrics: tuple[Metric, ...]

    @property
    def focus_metric(self) -> Metric | None:
        """这一屏被强调的指标（差异条数）。"""
        for metric in self.metrics:
            if metric.emphasis:
                return metric
        return None


@dataclass(frozen=True)
class DiffRow:
    """差异表的一行：一个人的一个按日计费项目。

    ``diff_days`` 为正即「计费天数 > 还原占床天数」，是 R1 的命中方向；
    渲染层据此把差值列染错误色。``basis_rows`` 是依据行号串（``3 | 4 | 2``），
    与 ``依据出处`` 按位对齐，指回原始单据行。
    """

    encounter_no: str
    fee_item_name: str
    period_start: str
    period_end: str
    billed_days: float
    restored_days: float
    diff_days: float
    verdict: str
    basis_rows: str

    @property
    def period(self) -> str:
        """账期可读串：``2026-03-01 ~ 2026-03-13``。"""
        return f"{self.period_start} ~ {self.period_end}"

    @property
    def is_diff(self) -> bool:
        """差值为正（超标准收费方向）。"""
        return self.diff_days > 0


@dataclass(frozen=True)
class DiffTableScreen:
    """差异表屏：全产品唯一主角屏。

    ``focus_index`` 指向「焦点行」——终端没有鼠标悬停，这里是交互式选中行的落位：
    焦点行前置 ``▸`` 标记并加粗，证据屏默认展开这一行的依据。
    """

    title: str
    columns: tuple[str, ...]
    rows: tuple[DiffRow, ...]
    focus_index: int = 0

    @property
    def focus_row(self) -> DiffRow | None:
        """焦点行；越界或空表返回 ``None``。"""
        if not self.rows:
            return None
        if 0 <= self.focus_index < len(self.rows):
            return self.rows[self.focus_index]
        return None


@dataclass(frozen=True)
class EvidenceStep:
    """出处链的一步：从判定一路走到原始单据行。"""

    index: int
    label: str
    ref: str
    excerpt: str


@dataclass(frozen=True)
class EvidenceScreen:
    """依据片段屏：凭什么、按哪张单据的哪一段改。

    ``windows`` 是「当时那版事实」的四个时间窗（valid_at / invalid_at / expired_at /
    reference_time），用于回答「当时按哪一版依据判的」。
    """

    title: str
    rule_id: str
    clause: str
    quote: str
    steps: tuple[EvidenceStep, ...]
    windows: tuple[tuple[str, str], ...]
    policy_version: str
