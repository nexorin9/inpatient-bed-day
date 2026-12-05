"""口径参数版本化（T-1…T-4）：未确认 → 口径待定，不进写回清单。

院内口径 R6–R9 无书面依据（spec.md §4），相关差异行不得进写回清单；
口径确认后只改配置不改代码。本模块把 config.ConventionConfig 的语义接到
事实库 policy_facts 表，并提供「某住院是否口径待定」的判定入口。
"""

from __future__ import annotations

from ..config import CONVENTION_ITEMS, ConventionConfig, load_conventions
from ..timeline import UNCONFIRMED_CONVENTIONS

__all__ = [
    "CONVENTION_ITEMS",
    "ConventionConfig",
    "load_conventions",
    "unconfirmed_conventions",
    "pending_conventions_for_events",
]


def unconfirmed_conventions(config: ConventionConfig | None = None) -> list[str]:
    """返回仍未书面确认的口径项 id（T-1…T-4 子集）。"""
    cfg = config or load_conventions()
    return cfg.unconfirmed_items()


def pending_conventions_for_events(
    event_types: set[str],
    config: ConventionConfig | None = None,
) -> list[str]:
    """按事件类型推断该住院牵涉哪些未确认口径。

    映射（与 UNCONFIRMED_CONVENTIONS 对齐）：

    * 有 leave_start / leave_return → T-2（外出是否占床计费）
    * 有 transfer → T-3（转科当日归属）
    * 有 borrow_bed → T-4（借用床是否计费）
    * 跨零点由 timeline 拆分处理 → T-1（跨零点如何拆）

    返回未确认且被事件触到的口径 id 列表；调用方据此标「口径待定」。
    """
    cfg = config or load_conventions()
    touched: set[str] = set()
    if event_types & {"leave_start", "leave_return"}:
        touched.add("T-2")
    if "transfer" in event_types:
        touched.add("T-3")
    if "borrow_bed" in event_types:
        touched.add("T-4")
    return [key for key in sorted(touched) if not cfg.is_confirmed(key)]
