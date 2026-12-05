"""矛盾记录的并列归并候选（task 36）。

模型只给「两条并列候选 + 各自引原文的理由」，**不定责**：
候选对里没有「以某条为准 / preferred / verdict」之类的字段，裁定留给护士长。
两条都低置信时整条冲突进 unparsed，不硬给候选。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Literal, Sequence

from ..models import EventType
from .confidence import is_low_confidence

__all__ = [
    "EvidenceRecord",
    "ConflictCandidate",
    "ConflictPair",
    "ConflictPairResult",
    "ConflictDetector",
    "build_conflict_pair",
    "reason_cites_evidence",
    "FORBIDDEN_VERDICT_FIELDS",
]


#: 定责类字段黑名单：候选对结构里绝不出现
FORBIDDEN_VERDICT_FIELDS = frozenset(
    {"preferred", "preferred_fact_id", "authoritative", "winner", "verdict", "decision", "resolve", "以某条为准"}
)

_LEAVE_RE = re.compile(r"(外出|离院|请假外出|不在院)")
_PRESENT_RE = re.compile(r"(在院|在床|未外出|一直住院|未离院)")
_TRANSFER_RE = re.compile(r"(转科|转出|转入|转至)")
_NO_TRANSFER_RE = re.compile(r"(未转科|仍在原病区|未转出)")


@dataclass
class EvidenceRecord:
    """一条带原文出处的记录（冲突检测的输入）。"""

    text: str
    event_type: EventType | str
    confidence: float
    char_start: int = 0
    char_end: int = 0
    source_file: str = ""
    row_no: int = 0
    reason: str = ""

    def __post_init__(self) -> None:
        if not self.char_end:
            self.char_end = self.char_start + len(self.text)


@dataclass
class ConflictCandidate:
    """并列候选之一：只有出处与引用原文的理由，没有裁定结论。"""

    evidence_span: str
    char_start: int
    char_end: int
    event_type: str
    confidence: float
    reason: str

    def as_dict(self) -> dict:
        return {
            "evidence_span": self.evidence_span,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "event_type": self.event_type,
            "confidence": self.confidence,
            "reason": self.reason,
        }


@dataclass
class ConflictPair:
    """一对并列候选；``adjudication_required`` 恒为 True，裁定交护士长。"""

    encounter_no: str
    location: str
    candidates: tuple[ConflictCandidate, ConflictCandidate]
    difference: str
    adjudication_required: bool = True

    def as_dict(self) -> dict:
        return {
            "encounter_no": self.encounter_no,
            "location": self.location,
            "candidates": [c.as_dict() for c in self.candidates],
            "difference": self.difference,
            "adjudication_required": self.adjudication_required,
        }


@dataclass
class ConflictPairResult:
    """冲突判定结果：给出并列对，或说明为何拒给。"""

    status: Literal["conflict_pair", "unparsed", "none"]
    pair: ConflictPair | None = None
    reason: str = ""


def reason_cites_evidence(reason: str, evidence_span: str) -> bool:
    """理由必须引用原文片段：至少包含 evidence_span 中一个连续 2 字片段。

    不允许模型生成「看起来合理但原文没有」的解释。
    """
    if not reason or not evidence_span:
        return False
    fragments = [evidence_span[i : i + 2] for i in range(len(evidence_span) - 1)]
    return any(fragment and fragment in reason for fragment in fragments)


def _conflict_kind(a: EvidenceRecord, b: EvidenceRecord) -> str:
    """识别两类矛盾：外出 vs 在院、转科 vs 未转科。"""
    a_text, b_text = a.text, b.text
    if (_LEAVE_RE.search(a_text) and _PRESENT_RE.search(b_text)) or (
        _PRESENT_RE.search(a_text) and _LEAVE_RE.search(b_text)
    ):
        return "外出与在院记录矛盾"
    if (_TRANSFER_RE.search(a_text) and _NO_TRANSFER_RE.search(b_text)) or (
        _NO_TRANSFER_RE.search(a_text) and _TRANSFER_RE.search(b_text)
    ):
        return "转科与未转科记录矛盾"
    # 外出 + 归返是同一事件的前后两段，不是矛盾，不能误报
    return ""


def _event_name(value: EventType | str) -> str:
    return value.value if isinstance(value, EventType) else str(value)


class ConflictDetector:
    """带批内去重的冲突检测器（同一对矛盾只报一次）。"""

    def __init__(self) -> None:
        self._seen: set[tuple[str, str]] = set()

    @staticmethod
    def _key(a: EvidenceRecord, b: EvidenceRecord) -> tuple[str, str]:
        return tuple(sorted((a.text.strip(), b.text.strip())))

    def detect(
        self,
        records: Sequence[EvidenceRecord],
        *,
        encounter_no: str = "",
        location: str = "",
        threshold_review: bool = True,
    ) -> ConflictPairResult:
        """在多条记录里找第一对矛盾，产出并列候选或拒给原因。"""
        for i, a in enumerate(records):
            for b in records[i + 1 :]:
                kind = _conflict_kind(a, b)
                if not kind:
                    continue
                key = self._key(a, b)
                if key in self._seen:
                    return ConflictPairResult("unparsed", reason="重复冲突已去重")
                self._seen.add(key)

                if threshold_review and is_low_confidence(a.confidence) and is_low_confidence(b.confidence):
                    return ConflictPairResult("unparsed", reason="两条候选均低于置信度门槛，整体进 unparsed")

                candidates: list[ConflictCandidate] = []
                for rec in (a, b):
                    # 理由必须引原文：记录自带的 reason 缺省时用原文片段拼出可核对的理由
                    reason = rec.reason or f"原文记载「{rec.text[:24]}」"
                    if not reason_cites_evidence(reason, rec.text):
                        return ConflictPairResult("unparsed", reason="候选理由缺原文出处，不生成无出处解释")
                    candidates.append(
                        ConflictCandidate(
                            evidence_span=rec.text,
                            char_start=rec.char_start,
                            char_end=rec.char_end,
                            event_type=_event_name(rec.event_type),
                            confidence=rec.confidence,
                            reason=reason,
                        )
                    )
                return ConflictPairResult(
                    "conflict_pair",
                    pair=ConflictPair(
                        encounter_no=encounter_no,
                        location=location,
                        candidates=(candidates[0], candidates[1]),
                        difference=kind,
                    ),
                )
        return ConflictPairResult("none")


def build_conflict_pair(
    records: Iterable[EvidenceRecord],
    *,
    encounter_no: str = "",
    location: str = "",
) -> ConflictPairResult:
    """无状态便捷入口（不跨调用去重）。"""
    return ConflictDetector().detect(
        list(records), encounter_no=encounter_no, location=location
    )
