"""自由文本 → 带出处候选事件的抽取主路径（task 10/34/37/38）。

要点：

* 每段候选都带 ``evidence_span`` 原文片段与字符偏移，字段必须能在原文定位；
* 无关文本（探视 / 物品登记）直接返回空候选，不调用模型、不误抽；
* 批内按文本指纹去重，保留最早出处；
* 部分失败标 PARTIAL_EXTRACT；整体不可达标 MODEL_DEGRADED，
  全段进 unparsed、不产生差异结论、submit 必须拒绝执行。
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal, Mapping, Sequence

from .audit import AuditSink, AuditStore, CallAudit, summarize_audit
from .confidence import needs_human_review
from .conflict import ConflictDetector, ConflictPair
from .gateway import (
    GATEWAY_4XX,
    GATEWAY_CONNECTION,
    GATEWAY_5XX,
    GATEWAY_TIMEOUT,
    GatewayError,
    ModelGateway,
)
from .relative_time import TimeAnchors, resolve_relative_time
from .schema import ExtractTask, OccupancyEventDraft, get_task_spec, validate_extraction

__all__ = [
    "EXTRACT_OK",
    "PARTIAL_EXTRACT",
    "MODEL_DEGRADED",
    "SUBMIT_REJECTED_EXIT_CODE",
    "DEGRADATION_CODES",
    "TextSegment",
    "CandidateEvent",
    "UnparsedSegment",
    "ExtractionResult",
    "ExtractPipeline",
    "ModelDegradedError",
    "is_model_degraded",
    "assert_submittable",
    "text_fingerprint",
    "is_non_event_text",
]


EXTRACT_OK = "EXTRACT_OK"
PARTIAL_EXTRACT = "PARTIAL_EXTRACT"
MODEL_DEGRADED = "MODEL_DEGRADED"

#: 供 workflow 层 submit 前置校验使用的拒绝退出码（非 0）
SUBMIT_REJECTED_EXIT_CODE = 2

#: 端点级不可达错误码：出现任一即视为整批降级
DEGRADATION_CODES = frozenset({GATEWAY_CONNECTION, GATEWAY_4XX})
#: 重试耗尽后也视为不可达的段落级错误码（全部段落都耗尽时升级为整批降级）
EXHAUSTED_CODES = frozenset({GATEWAY_TIMEOUT, GATEWAY_5XX})

#: 与床位占用无关的文本：不调用模型，直接返回空候选
_NON_EVENT_RE = re.compile(r"(探视|访客|物品登记|寄存|快递|订餐|陪护物品)")
_EVENT_HINT_RE = re.compile(r"(外出|请假|归返|返院|借用床|换床|转科|观察床|正式床|在院|离院)")

#: 长文本截断上限（字符）；截断后 evidence_span 偏移仍相对截断文本有效
MAX_TEXT_CHARS = 2000


def text_fingerprint(text: str) -> str:
    """批内去重指纹：忽略空白差异，同文异空白视为同一段。"""
    normalized = re.sub(r"\s+", "", text or "").strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def is_non_event_text(text: str) -> bool:
    """与床位占用无关的文本不误抽为事件。"""
    return bool(_NON_EVENT_RE.search(text)) and not _EVENT_HINT_RE.search(text)


@dataclass
class TextSegment:
    """一段待抽取文本及其出处。"""

    text: str
    segment_id: str = ""
    task: ExtractTask | str = ExtractTask.OUTGOING_REGISTRY
    source_file: str = ""
    row_no: int = 0
    encounter_no: str = ""
    registry_header_date: date | None = None

    def __post_init__(self) -> None:
        if not self.segment_id:
            self.segment_id = f"{self.source_file}#{self.row_no}" if self.source_file else text_fingerprint(self.text)


@dataclass
class CandidateEvent:
    """一条带出处与时间窗的候选事件。"""

    draft: OccupancyEventDraft
    evidence_span: str
    char_start: int
    char_end: int
    parse_status: Literal["parsed", "unparsed"]
    parse_note: str | None = None
    needs_review: bool = False
    fingerprint: str = ""
    segment_id: str = ""
    truncated: bool = False
    half_day_fraction: float = 1.0

    @property
    def fact_ready(self) -> bool:
        """是否可直接进事实表：低置信或未解析时间都不行。"""
        return self.parse_status == "parsed" and not self.needs_review

    def as_dict(self) -> dict:
        return {
            "source_kind": self.draft.source_kind.value,
            "event_type": self.draft.event_type.value,
            "occurred_at_start": self.draft.occurred_at_start.isoformat() if self.draft.occurred_at_start else None,
            "occurred_at_end": self.draft.occurred_at_end.isoformat() if self.draft.occurred_at_end else None,
            "relative_time_expr": self.draft.relative_time_expr,
            "ward_code": self.draft.ward_code,
            "bed_no": self.draft.bed_no,
            "confidence": self.draft.confidence,
            "evidence_span": self.evidence_span,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "parse_status": self.parse_status,
            "parse_note": self.parse_note,
            "state": "needs_human_review" if self.needs_review else "ready",
            "fact_ready": self.fact_ready,
        }


@dataclass
class UnparsedSegment:
    """未能结构化的文本段：原因可追溯，不补字段、不猜日期。"""

    segment_id: str
    text: str
    reason: str
    detail: str = ""

    def as_dict(self) -> dict:
        return {
            "segment_id": self.segment_id,
            "text": self.text,
            "reason": self.reason,
            "detail": self.detail,
        }


@dataclass
class ExtractionResult:
    """一批文本的抽取结果。"""

    candidates: list[CandidateEvent] = field(default_factory=list)
    unparsed: list[UnparsedSegment] = field(default_factory=list)
    conflict_pairs: list[ConflictPair] = field(default_factory=list)
    status: str = EXTRACT_OK
    truncated: bool = False
    audit_entries: list[dict] = field(default_factory=list)
    audit_summary: dict = field(default_factory=dict)

    def as_batch_state(self, batch_id: str = "") -> dict:
        """供 workflow / submit 前置校验消费的批次状态快照。

        降级批次 ``diff_rows`` 恒为空：不产生任何差异结论、不进写回清单。
        """
        degraded = self.status == MODEL_DEGRADED
        return {
            "batch_id": batch_id,
            "status": self.status,
            "degraded": degraded,
            "submittable": not degraded,
            "candidates": [c.as_dict() for c in self.candidates],
            "unparsed": [u.as_dict() for u in self.unparsed],
            "conflict_pairs": [p.as_dict() for p in self.conflict_pairs],
            "diff_rows": [] if degraded else [c.as_dict() for c in self.candidates if c.fact_ready],
            "audit_summary": dict(self.audit_summary),
        }


class ModelDegradedError(RuntimeError):
    """submit 前置校验拒绝：模型降级时不得推进任何费用状态。"""

    exit_code = SUBMIT_REJECTED_EXIT_CODE
    hint = "先逐条过 unparsed 表，确认模型端点恢复后重跑抽取"


def is_model_degraded(batch: Any) -> bool:
    """批次是否处于 MODEL_DEGRADED（供 workflow 层 submit 前置校验调用）。

    接受 :class:`ExtractionResult`、dict 状态快照或带 status 属性的对象。
    """
    if isinstance(batch, ExtractionResult):
        return batch.status == MODEL_DEGRADED
    if isinstance(batch, Mapping):
        return (
            batch.get("status") == MODEL_DEGRADED
            or batch.get("extract_status") == MODEL_DEGRADED
            or bool(batch.get("degraded"))
        )
    return (
        getattr(batch, "status", None) == MODEL_DEGRADED
        or getattr(batch, "extract_status", None) == MODEL_DEGRADED
    )


def assert_submittable(batch: Any) -> None:
    """submit 前置校验：降级批次直接拒绝（非零退出码）。"""
    if is_model_degraded(batch):
        raise ModelDegradedError(f"批次处于 {MODEL_DEGRADED}，submit 拒绝执行｜排查：{ModelDegradedError.hint}")


class ExtractPipeline:
    """抽取管线：网关 + 固定 schema + 锚点解析 + 去重 + 冲突检测。"""

    def __init__(
        self,
        gateway: ModelGateway,
        *,
        reference_time: datetime | None = None,
        registry_header_date: date | None = None,
        audit_path: str | None = None,
        audit_sink: AuditSink | None = None,
        dedup: bool = True,
        max_text_chars: int = MAX_TEXT_CHARS,
    ) -> None:
        self.gateway = gateway
        self.reference_time = reference_time
        self.registry_header_date = registry_header_date
        self.dedup = dedup
        self.max_text_chars = max_text_chars
        self._seen_fingerprints: set[str] = set()
        self._audit_entries: list[CallAudit] = []
        self._conflict_detector = ConflictDetector()

        sinks: list[AuditSink] = [self._audit_entries.append]
        if audit_path:
            sinks.append(AuditStore(audit_path))
        if audit_sink is not None:
            sinks.append(audit_sink)
        if getattr(gateway, "_audit_sink", None) is not None:
            sinks.append(gateway._audit_sink)

        def tee(entry: CallAudit) -> None:
            for sink in sinks:
                sink(entry)

        self.gateway._audit_sink = tee

    # ------------------------------------------------------------------
    # 单段抽取
    # ------------------------------------------------------------------
    async def extract_text(self, segment: TextSegment | str) -> ExtractionResult:
        """抽取一段文本；失败段落进 unparsed，不阻断调用方。"""
        if isinstance(segment, str):
            segment = TextSegment(segment)
        original = segment.text
        truncated = len(original) > self.max_text_chars
        text = original[: self.max_text_chars] if truncated else original
        fingerprint = text_fingerprint(original)
        if self.dedup:
            if fingerprint in self._seen_fingerprints:
                return ExtractionResult(status=EXTRACT_OK, truncated=truncated)
            self._seen_fingerprints.add(fingerprint)

        if is_non_event_text(text):
            return ExtractionResult(status=EXTRACT_OK, truncated=truncated)

        spec = get_task_spec(segment.task)
        messages = [
            {
                "role": "system",
                "content": (
                    "你是住院护理记录的结构化抽取器，只输出一个 JSON 对象，不要解释文字。"
                    + spec.output_hint
                ),
            },
            {"role": "user", "content": f"请从以下护理文本中抽取候选事件：\n{text}"},
        ]
        try:
            completion = await self.gateway.complete(
                task=spec.key.value,
                messages=messages,
                schema=spec.schema,
                schema_version=spec.schema_version,
            )
        except GatewayError as exc:
            status = MODEL_DEGRADED if exc.code in DEGRADATION_CODES else PARTIAL_EXTRACT
            return ExtractionResult(
                unparsed=[UnparsedSegment(segment.segment_id, original, exc.code, str(exc))],
                status=status,
                truncated=truncated,
            )

        try:
            draft = validate_extraction(spec.key, completion.data)
        except Exception as exc:  # 网关已校验；这里只作二次防御，不补字段
            reason = getattr(exc, "reason", str(exc))
            return ExtractionResult(
                unparsed=[UnparsedSegment(segment.segment_id, original, "结构化校验失败", reason)],
                status=PARTIAL_EXTRACT,
                truncated=truncated,
            )

        # evidence_span 必须逐字出现在原文里，且带字符偏移
        pos = text.find(draft.evidence_span)
        if pos < 0:
            return ExtractionResult(
                unparsed=[
                    UnparsedSegment(
                        segment.segment_id,
                        original,
                        "证据片段不在原文",
                        f"evidence_span={draft.evidence_span!r}",
                    )
                ],
                status=PARTIAL_EXTRACT,
                truncated=truncated,
            )

        draft, ground_notes = _ground_fields(draft, text)
        anchors = TimeAnchors(
            reference_time=self.reference_time,
            registry_header_date=segment.registry_header_date or self.registry_header_date,
        )
        draft, time_status, time_note, fraction = _resolve_draft_time(draft, anchors)
        notes = ground_notes + ([time_note] if time_note else [])
        parse_status: Literal["parsed", "unparsed"] = time_status
        candidate = CandidateEvent(
            draft=draft,
            evidence_span=draft.evidence_span,
            char_start=pos,
            char_end=pos + len(draft.evidence_span),
            parse_status=parse_status,
            parse_note="；".join(notes) or None,
            needs_review=needs_human_review(draft),
            fingerprint=fingerprint,
            segment_id=segment.segment_id,
            truncated=truncated,
            half_day_fraction=fraction,
        )
        return ExtractionResult(
            candidates=[candidate],
            status=EXTRACT_OK,
            truncated=truncated,
        )

    # ------------------------------------------------------------------
    # 批量抽取
    # ------------------------------------------------------------------
    async def extract_batch(self, segments: Sequence[TextSegment | str]) -> ExtractionResult:
        """并发抽取一批文本；网关信号量限流，部分失败不影响其余段落。"""
        results = await asyncio.gather(*(self.extract_text(seg) for seg in segments))
        candidates: list[CandidateEvent] = []
        unparsed: list[UnparsedSegment] = []
        truncated = False
        codes: list[str] = []
        for result in results:
            candidates.extend(result.candidates)
            unparsed.extend(result.unparsed)
            truncated = truncated or result.truncated
            codes.extend(u.reason for u in result.unparsed)

        if not segments:
            status = EXTRACT_OK
        elif any(code in DEGRADATION_CODES for code in codes) or (
            codes and len(codes) == len(segments) and all(code in EXHAUSTED_CODES for code in codes)
        ):
            status = MODEL_DEGRADED
        elif codes:
            status = PARTIAL_EXTRACT
        else:
            status = EXTRACT_OK

        if status == MODEL_DEGRADED:
            # 整批降级：全段进 unparsed、清空候选与冲突、不产生差异结论
            for candidate in candidates:
                unparsed.append(
                    UnparsedSegment(
                        candidate.segment_id,
                        candidate.evidence_span,
                        MODEL_DEGRADED,
                        "模型整体不可达，已丢弃全部候选事件",
                    )
                )
            candidates = []
            conflict_pairs: list[ConflictPair] = []
        else:
            conflict_pairs = []

        entries = [entry.as_dict() for entry in self._audit_entries]
        return ExtractionResult(
            candidates=candidates,
            unparsed=unparsed,
            conflict_pairs=conflict_pairs,
            status=status,
            truncated=truncated,
            audit_entries=entries,
            audit_summary=summarize_audit(entries),
        )

    def detect_conflicts_on(
        self,
        result: ExtractionResult,
        records: Sequence[Any],
        *,
        encounter_no: str = "",
        location: str = "",
    ) -> ExtractionResult:
        """对给定结果补一轮冲突检测；结果仍不含定责字段。"""
        if result.status == MODEL_DEGRADED:
            return result
        found = self._conflict_detector.detect(
            list(records), encounter_no=encounter_no, location=location
        )
        if found.status == "conflict_pair" and found.pair is not None:
            result.conflict_pairs.append(found.pair)
        elif found.status == "unparsed":
            result.unparsed.append(
                UnparsedSegment("conflict", "", "冲突候选降级", found.reason)
            )
        return result


def _ground_fields(draft: OccupancyEventDraft, text: str) -> tuple[OccupancyEventDraft, list[str]]:
    """字段出处核对：原文里找不到的 ward_code / bed_no / 相对表述置空并标缺失。"""
    data = draft.model_dump()
    notes: list[str] = []
    for key in ("ward_code", "bed_no", "relative_time_expr"):
        value = data.get(key)
        if value and value not in text:
            data[key] = None
            notes.append(f"{key} 无原文出处，已置空")
    return _revalidate(draft, data), notes


def _revalidate(draft: OccupancyEventDraft, data: dict) -> OccupancyEventDraft:
    """按原任务 schema 重建草稿（不补任何缺失字段）。"""
    return type(draft).model_validate(data)


def _resolve_draft_time(
    draft: OccupancyEventDraft, anchors: TimeAnchors
) -> tuple[OccupancyEventDraft, Literal["parsed", "unparsed"], str, float]:
    """把相对时间解析为绝对时刻；无锚点 / 歧义一律置空并标原因。"""
    data = draft.model_dump()
    if not draft.relative_time_expr:
        if draft.occurred_at_start is not None:
            return draft, "parsed", "", 1.0
        return (
            _revalidate(draft, {**data, "occurred_at_start": None, "occurred_at_end": None}),
            "unparsed",
            "无时间表述",
            1.0,
        )
    resolution = resolve_relative_time(draft.relative_time_expr, anchors)
    if not resolution.ok:
        return (
            _revalidate(draft, {**data, "occurred_at_start": None, "occurred_at_end": None}),
            "unparsed",
            resolution.reason,
            1.0,
        )
    data["occurred_at_start"] = resolution.start.isoformat()
    if resolution.end is not None:
        data["occurred_at_end"] = resolution.end.isoformat()
    return (
        _revalidate(draft, data),
        "parsed",
        "",
        resolution.day_fraction,
    )
