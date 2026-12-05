"""跨模块共享的数据契约。

三种取数形态（HIS 只读视图 / 护理站投递文件 / HIS 开放接口）产出**同一个**内部结构
``OccupancyEvent``，换院内取数形态不改内核；费用明细是「被核对对象」，
用 ``FeeLine`` 表示；每条判定都要能反查原始单据行，用 ``BasisRef`` 表示。

字段口径见 ``spec.md`` §2。``parse_status`` 是本轮竖切为「相对时间表述未解析」补的
标记位：相对时间表述（如「3月5日下午」「术后第2天回」）在拿到锚点之前不得臆测绝对日期，
因此 ``occurred_at`` 置空、原文留在 ``relative_time_expr``、``parse_status`` 标 ``unparsed``。
"""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class EventType(str, Enum):
    """占床事实的事件类型。"""

    ADMIT = "admit"
    TRANSFER = "transfer"
    BED_CHANGE = "bed_change"
    LEAVE_START = "leave_start"
    LEAVE_RETURN = "leave_return"
    DISCHARGE = "discharge"
    BORROW_BED = "borrow_bed"


class SourceKind(str, Enum):
    """单据来源。HIS 事件流是权威时间源，护理登记是补充证据源，费用明细是被核对对象。"""

    ADMISSION_ORDER = "admission_order"
    TRANSFER_ORDER = "transfer_order"
    LEAVE_REGISTRY = "leave_registry"
    FEE_DETAIL = "fee_detail"
    HIS_EVENT = "his_event"


class OccupancyEvent(BaseModel):
    """一条占床相关事件，带行级出处。

    ``encounter_no`` 是**唯一实体锚**：缺失或重复一律拒绝合并，不按姓名匹配。
    ``ward_code`` / ``bed_no`` 不得作主键（转科即变）。
    """

    encounter_no: str = Field(description="住院号，唯一实体锚")
    event_type: EventType = Field(description="事件类型")
    occurred_at: datetime | None = Field(default=None, description="事件发生时刻（含时区偏移）")
    occurred_at_end: datetime | None = Field(default=None, description="区间事件结束时刻；null = 开口区间")
    ward_code: str | None = Field(default=None, description="病区码；不得作主键")
    bed_no: str | None = Field(default=None, description="床号；不得作主键")
    source_kind: SourceKind = Field(description="单据来源")
    source_file: str = Field(description="原始文件名")
    row_no: int = Field(description="原始文件行号（1 起，含表头行）")
    field: str = Field(description="本事件取自哪个字段")
    remark: str | None = Field(default=None, description="自由文本备注")
    relative_time_expr: str | None = Field(default=None, description="相对时间表述原文")
    parse_status: Literal["parsed", "unparsed"] = Field(
        default="parsed", description="时间是否已解析为绝对时刻"
    )
    parse_note: str | None = Field(default=None, description="解析失败或待确认的原因")


class FeeLine(BaseModel):
    """一条按日计费项目的费用明细行（被核对对象）。"""

    encounter_no: str
    fee_item_code: str = Field(description="费用项目编码")
    fee_item_name: str = Field(description="费用项目名称")
    period_start: date = Field(description="账期起")
    period_end: date = Field(description="账期止")
    billed_days: float = Field(description="HIS 已计费天数")
    fee_date: date | None = Field(default=None, description="费用发生日期")
    source_file: str
    row_no: int


class BasisRef(BaseModel):
    """判定依据的一条出处：文件 + 行号 + 字段 + 原文片段。"""

    source_file: str
    row_no: int
    field: str
    excerpt: str = Field(default="", description="该行原文片段")


class DirtyRow(BaseModel):
    """未进入主表的行：缺关键列、重复导出行、解析失败行。"""

    source_file: str
    row_no: int
    reason: str
    detail: str = ""


class Fact(BaseModel):
    """一条占床事实，带四时间窗口（源产品 graphiti EntityEdge 语义）。

    * ``valid_at``：入床时刻（事实开始有效）；
    * ``invalid_at``：离床时刻（事实不再有效；``None`` = 开口区间）；
    * ``expired_at``：被新证据取代的失效时刻（**旧事实保留不删**）；
    * ``reference_time``：出账口径时点（按该时点取「当时那版」事实）。

    按出账时点取事实是**纯过滤**：``valid_at ≤ on < invalid_at``，不经模型。
    ``encounter_no`` 是唯一实体锚；``bed_no`` / ``ward_code`` 不得作主键。
    """

    fact_id: str = Field(description="事实唯一 id（内部生成，非住院号）")
    encounter_no: str = Field(description="住院号，唯一实体锚")
    event_type: EventType = Field(description="导致该事实的事件类型")
    valid_at: datetime = Field(description="入床时刻 valid_at")
    invalid_at: datetime | None = Field(default=None, description="离床时刻 invalid_at；None = 开口")
    expired_at: datetime | None = Field(default=None, description="被新证据取代的失效时刻；保留不删")
    reference_time: datetime | None = Field(default=None, description="出账口径时点 reference_time")
    ward_code: str | None = None
    bed_no: str | None = None
    source_kind: SourceKind = Field(default=SourceKind.HIS_EVENT)
    source_file: str = ""
    row_no: int = 0
    field: str = ""
    unclosed: bool = Field(default=False, description="是否开口区间（按 reference_time 截断的暂算）")
    batch_id: str = Field(default="", description="写入该事实的批次 id（增量并入用）")

    def valid_on(self, on: datetime) -> bool:
        """纯过滤：事实在时点 ``on`` 是否有效。"""
        upper = self.invalid_at if self.invalid_at is not None else None
        if self.expired_at is not None and on >= self.expired_at:
            return False
        if on < self.valid_at:
            return False
        if upper is not None and on >= upper:
            return False
        return True


class Adjudication(BaseModel):
    """护士长裁定 + 主管签署（导出包回填表承载，状态机消费）。"""

    row_id: str = Field(description="差异行唯一 id")
    adjudicator: str = Field(default="", description="裁定人账号（护士长）")
    conclusion: str = Field(default="", description="认可差异 / 不认可 / 需补材料 / 口径待定")
    note: str = Field(default="", description="裁定说明")
    signer: str = Field(default="", description="签署人账号（主管），须与裁定人不同")
    signed: bool = Field(default=False, description="是否已签署")
    state: str = Field(default="detected", description="状态机当前状态")


class Correction(BaseModel):
    """费用更正单（写回 HIS 的请求体，字段规范见 spec.md §2）。"""

    encounter_no: str
    fee_item_code: str
    fee_item_name: str
    period_start: date
    period_end: date
    billed_days: float
    restored_days: float
    diff_days: float
    basis_refs: list[dict] = Field(default_factory=list, description="出处：source_file/row_no/field")
    adjudication: dict = Field(default_factory=dict)
    batch_id: str = ""


class FactConflict(BaseModel):
    """一对矛盾事实：并列保留，旧的一条标 expired_at，交护士长裁定。"""

    encounter_no: str
    fact_a: Fact
    fact_b: Fact
    overlap_start: datetime
    overlap_end: datetime
    difference: str = Field(description="两版事实的差异描述")
    resolved: bool = Field(default=False, description="是否已裁定")
    preferred_fact_id: str | None = Field(default=None, description="裁定为有效的事实 id")


__all__ = [
    "Adjudication",
    "BasisRef",
    "Correction",
    "DirtyRow",
    "EventType",
    "Fact",
    "FactConflict",
    "FeeLine",
    "OccupancyEvent",
    "SourceKind",
]
