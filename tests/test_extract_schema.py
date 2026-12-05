"""task 33：五类抽取任务的固定 schema 绑定与校验失败即拒。

每类任务各有合法 / 缺字段 / 多字段 / 非法 JSON / 类型不符五态；
校验失败不补任何字段，也不从其他字段推断缺失值。
"""
from __future__ import annotations

import json

import pytest

from inpatient_bed_day.extract import CONFIDENCE_THRESHOLD, SCHEMA_VERSION
from inpatient_bed_day.extract.confidence import confidence_band, is_low_confidence, needs_human_review
from inpatient_bed_day.extract.schema import (
    ExtractTask,
    OccupancyEventDraft,
    SchemaValidationError,
    TASK_ROUTES,
    get_task_spec,
    validate_extraction,
)

TASK_EVENT = {
    ExtractTask.OUTGOING_REGISTRY: "leave_start",
    ExtractTask.LEAVE_NOTE: "leave_return",
    ExtractTask.BORROW_BED: "borrow_bed",
    ExtractTask.BED_CHANGE_REMARK: "bed_change",
    ExtractTask.OBSERVE_TO_FORMAL: "bed_change",
}


def _legal(task: ExtractTask) -> dict:
    return {
        "source_kind": "leave_registry",
        "event_type": TASK_EVENT[task],
        "occurred_at_start": None,
        "occurred_at_end": None,
        "relative_time_expr": "3月5日下午",
        "ward_code": "W1",
        "bed_no": "12",
        "confidence": 0.9,
        "evidence_span": "3月5日下午外出",
    }


def test_five_tasks_are_bound_to_fixed_schemas():
    assert set(TASK_ROUTES) == set(ExtractTask)
    assert len(TASK_ROUTES) == 5
    for task, spec in TASK_ROUTES.items():
        assert spec.schema_version == SCHEMA_VERSION
        assert issubclass(spec.schema, OccupancyEventDraft)
        assert spec.name and spec.output_hint


@pytest.mark.parametrize("task", list(ExtractTask))
def test_each_task_legal_payload(task):
    draft = validate_extraction(task, _legal(task))
    assert draft.event_type.value == TASK_EVENT[task]
    assert draft.evidence_span == "3月5日下午外出"
    assert draft.occurred_at_start is None  # 缺失可选字段置空，不推断


@pytest.mark.parametrize("task", list(ExtractTask))
def test_each_task_missing_field_rejected(task):
    payload = _legal(task)
    del payload["evidence_span"]
    with pytest.raises(SchemaValidationError) as exc:
        validate_extraction(task, payload)
    assert "evidence_span" in exc.value.reason


@pytest.mark.parametrize("task", list(ExtractTask))
def test_each_task_extra_field_rejected(task):
    payload = _legal(task)
    payload["guessed_date"] = "2026-03-05"  # 模型擅自补的字段
    with pytest.raises(SchemaValidationError):
        validate_extraction(task, payload)


@pytest.mark.parametrize("task", list(ExtractTask))
def test_each_task_illegal_json_rejected(task):
    with pytest.raises(SchemaValidationError) as exc:
        validate_extraction(task, "{not a json")
    assert "非法 JSON" in exc.value.reason


@pytest.mark.parametrize("task", list(ExtractTask))
def test_each_task_type_mismatch_rejected(task):
    payload = _legal(task)
    payload["confidence"] = "high"  # 字符串不是数字
    with pytest.raises(SchemaValidationError):
        validate_extraction(task, payload)


@pytest.mark.parametrize("task", list(ExtractTask))
def test_each_task_wrong_event_type_rejected(task):
    payload = _legal(task)
    payload["event_type"] = "discharge"  # 不属于该任务的固定类型
    with pytest.raises(SchemaValidationError):
        validate_extraction(task, payload)


def test_validation_failure_never_patches_fields():
    payload = _legal(ExtractTask.OUTGOING_REGISTRY)
    payload["confidence"] = 1.8  # 越界
    with pytest.raises(SchemaValidationError):
        validate_extraction(ExtractTask.OUTGOING_REGISTRY, payload)
    # 原始 payload 未被就地修补
    assert payload["confidence"] == 1.8 and "occurred_at_start" in payload


def test_confidence_threshold_gates_fact_table():
    low = validate_extraction(
        ExtractTask.OUTGOING_REGISTRY, {**_legal(ExtractTask.OUTGOING_REGISTRY), "confidence": 0.4}
    )
    high = validate_extraction(ExtractTask.OUTGOING_REGISTRY, _legal(ExtractTask.OUTGOING_REGISTRY))
    assert CONFIDENCE_THRESHOLD == 0.75
    assert needs_human_review(low) and is_low_confidence(low.confidence)
    assert confidence_band(low.confidence) == "needs_human_review"
    assert not needs_human_review(high) and confidence_band(high.confidence) == "accepted"


def test_unknown_task_rejected():
    with pytest.raises(SchemaValidationError):
        get_task_spec("no_such_task")


def test_json_string_payload_accepted():
    payload = json.dumps(_legal(ExtractTask.BORROW_BED), ensure_ascii=False)
    draft = validate_extraction(ExtractTask.BORROW_BED, payload)
    assert draft.event_type.value == "borrow_bed"
