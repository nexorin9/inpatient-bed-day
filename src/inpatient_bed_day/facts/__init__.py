"""时点事实内核：占床事实的切分、归并、还原天数与红线判定。

模块分工（与 plan.md §2 对齐）：

* ``store``   SQLite 事实库六表 + 时间窗索引 + 迁移；
* ``timeline`` 跨零点切分 / 重叠归并 / 开口区间 / 转科连续 / 外出叠加 / 冲突并列；
* ``policy``   口径版本化配置（T-1…T-4 未确认 → 口径待定）；
* ``rules``    R1 / R2 / R5 红线判定 + 拒判 + 混淆矩阵。
"""

from .timeline import (  # noqa: F401
    DAY_CONVENTION,
    POLICY_VERSION,
    STATUS_OK,
    STATUS_PENDING_CONVENTION,
    STATUS_PENDING_EVIDENCE,
    RestoredDays,
    restore_days,
    split_by_day,
)

__all__ = [
    "DAY_CONVENTION",
    "POLICY_VERSION",
    "STATUS_OK",
    "STATUS_PENDING_CONVENTION",
    "STATUS_PENDING_EVIDENCE",
    "RestoredDays",
    "restore_days",
    "split_by_day",
]
