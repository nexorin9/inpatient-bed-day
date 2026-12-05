"""置信度门槛：低置信候选只标待人工确认，不进事实表。

纪律（spec.md §5、task 33/36）：置信度不是「对错的 probability」，
而是「这条抽取能否直接进事实表」的闸门。低于门槛一律转人工，
冲突条目两条都低于门槛时整体进 unparsed。
"""

from __future__ import annotations

from typing import Literal

__all__ = [
    "CONFIDENCE_THRESHOLD",
    "CONFIDENCE_BAND_ACCEPT",
    "CONFIDENCE_BAND_REVIEW",
    "confidence_band",
    "is_low_confidence",
    "needs_human_review",
]


#: 门槛：低于此值不进事实表，标「待人工确认」
CONFIDENCE_THRESHOLD = 0.75

CONFIDENCE_BAND_ACCEPT = "accepted"
CONFIDENCE_BAND_REVIEW = "needs_human_review"


def confidence_band(value: float) -> Literal["accepted", "needs_human_review"]:
    """把置信度划到「可入表」或「待人工确认」两档。"""
    if value < CONFIDENCE_THRESHOLD:
        return CONFIDENCE_BAND_REVIEW
    return CONFIDENCE_BAND_ACCEPT


def is_low_confidence(value: float) -> bool:
    """是否低于门槛（冲突双低判定复用）。"""
    return confidence_band(value) == CONFIDENCE_BAND_REVIEW


def needs_human_review(draft: object) -> bool:
    """候选事件是否需要人工确认；接受任何带 confidence 属性的对象。"""
    return is_low_confidence(float(getattr(draft, "confidence", 0.0)))
