"""批处理编排：把取数 → 归一 → 切分 → 判定 → 导出包串成一条可复现主路径。

CLI 的 nightly / ingest / reconcile / export 六命令共用本层，避免逻辑散在
click 回调里。竖切版本的 `_run_batch` 仍保留在 cli.py 供向后兼容；本层是
任务 13 要求的完整编排（真实数据 + 导出包六类文件 + 运行摘要六数）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .config import load_conventions
from .export import PackageData, assemble_package
from .facts.rules import judge_r1, judge_r2
from .facts.store import FactStore
from .facts.timeline import POLICY_VERSION, restore_days
from .models import BasisRef, FeeLine, OccupancyEvent
from .render.enhance import is_plain_output

__all__ = [
    "BatchReport",
    "derive_batch_id",
    "run_nightly",
    "build_verdict_rows",
]


@dataclass
class BatchReport:
    """一次跑批的结果，供 CLI 渲染与导出。"""

    batch_id: str
    reference_time: datetime
    package_paths: dict[str, Path]
    summary: dict[str, Any]
    verdicts: list[dict] = field(default_factory=list)
    pendings: list[dict] = field(default_factory=list)
    dirty: list[dict] = field(default_factory=list)
    model_state: str = "OK"


def derive_batch_id(reference_time: datetime, seq: int = 1) -> str:
    """批次标识：日期 + 序号（贯穿事实表 / 导出包 / 提交 / 审计）。"""
    return f"{reference_time:%Y%m%d}-{seq:03d}"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _reference_time(explicit: str | None, fee_lines: list[FeeLine]) -> datetime:
    from .ingest_xlsx import BATCH_TZ

    raw = explicit or ""
    if raw:
        parsed = datetime.fromisoformat(raw)
        return parsed.replace(tzinfo=BATCH_TZ) if parsed.tzinfo is None else parsed
    if fee_lines:
        latest = max(fee.period_end for fee in fee_lines)
        return datetime.combine(latest + timedelta(days=1), datetime.min.time(), tzinfo=BATCH_TZ) - timedelta(seconds=1)
    return datetime.now(BATCH_TZ)


def build_verdict_rows(
    events_by_encounter: dict[str, list[OccupancyEvent]],
    fee_lines: list[FeeLine],
    reference_time: datetime,
) -> tuple[list[dict], list[dict], list[dict]]:
    """跑判定内核，产出 (差异行, 待确认行, 出处索引行)。

    复用竖切已经验证过的语义：口径待定 / 证据不足 / 未解析相对时间 → 拒判进
    pending，不进差异表；R1 命中带得住文号与条款。
    """
    restored = {
        enc: restore_days(enc, evs, reference_time)
        for enc, evs in events_by_encounter.items()
    }
    verdicts: list[dict] = []
    pendings: list[dict] = []
    source_index: list[dict] = []

    for fee in fee_lines:
        result = restored.get(fee.encounter_no)
        if result is None:
            pendings.append({
                "住院号": fee.encounter_no, "费用项目编码": fee.fee_item_code,
                "拒判原因": "本批无该住院的床位登记记录", "判定状态": "证据不足",
            })
            continue
        verdict = judge_r1(fee, result)
        if verdict is None:
            pendings.append({
                "住院号": fee.encounter_no, "费用项目编码": fee.fee_item_code,
                "拒判原因": "；".join(result.reasons) or "证据不足",
                "判定状态": result.status,
            })
            continue
        row_id = f"{fee.encounter_no}-{fee.fee_item_code}-{fee.period_start.isoformat()}"
        verdicts.append({
            "行ID": row_id,
            "住院号": verdict.encounter_no,
            "费用项目编码": verdict.fee_item_code,
            "费用项目名称": verdict.fee_item_name,
            "账期起": verdict.period_start.isoformat(),
            "账期止": verdict.period_end.isoformat(),
            "计费天数": f"{verdict.billed_days:g}",
            "还原占床天数": f"{verdict.restored_days:g}",
            "差值天数": f"{verdict.diff_days:g}",
            "判定": "命中" if verdict.hit else "未命中",
            "违规类型": verdict.violation or "",
            "依据条款": verdict.basis_clause,
            "判定状态": "已核算",
            "依据行号索引": verdict.basis_rows,
            "口径版本": verdict.policy_version,
        })
        for ref in verdict.basis:
            source_index.append({
                "行ID": row_id, "来源文件": ref.source_file, "行号": ref.row_no,
                "字段": ref.field, "原文片段": ref.excerpt,
            })
    verdicts.sort(key=lambda v: (v["住院号"], v["费用项目编码"]))
    return verdicts, pendings, source_index


def run_nightly(
    inbox: Path,
    out_dir: Path,
    *,
    reference_time: str | None = None,
    batch_seq: int = 1,
    db_path: str = ":memory:",
) -> BatchReport:
    """跑一批：摄入投递目录 → 归一 → 判定 → 导出包六类文件 + 事实库落库。"""
    from .ingest_xlsx import read_fee_detail_by_ext, read_registry_workbook

    events: list[OccupancyEvent] = []
    fees: list[FeeLine] = []
    dirty: list[dict] = []
    manifest: list[dict] = []
    for path in sorted(inbox.iterdir()):
        if path.is_dir() or path.name.startswith("."):
            continue
        if path.suffix.lower() not in {".xlsx", ".csv"}:
            continue
        manifest.append({"文件": path.name, "sha256": _sha256(path), "字节数": path.stat().st_size})
        if path.suffix.lower() == ".xlsx":
            file_events, file_dirty = read_registry_workbook(path)
            events.extend(file_events)
            dirty.extend({"文件": d.source_file, "行号": d.row_no, "原因": d.reason, "说明": d.detail} for d in file_dirty)
        else:
            file_fees, fee_dirty = read_fee_detail_by_ext(path)
            fees.extend(file_fees)
            dirty.extend({"文件": d.source_file, "行号": d.row_no, "原因": d.reason, "说明": d.detail} for d in fee_dirty)

    reference = _reference_time(reference_time, fees)
    batch_id = derive_batch_id(reference, batch_seq)
    events_by_encounter: dict[str, list[OccupancyEvent]] = {}
    for event in events:
        events_by_encounter.setdefault(event.encounter_no, []).append(event)

    verdicts, pendings, source_index = build_verdict_rows(events_by_encounter, fees, reference)

    # 口径待定行数（进待确认清单的口径待定状态）
    pending_convention = sum(1 for p in pendings if "口径待定" in str(p.get("判定状态", "")))

    # 裁定回填表：差异行 + 四列空白回填位
    adjudications = [
        {
            "行ID": v["行ID"], "住院号": v["住院号"], "费用项目": v["费用项目名称"],
            "计费天数": v["计费天数"], "还原占床天数": v["还原占床天数"], "差值天数": v["差值天数"],
            "判定依据": v["依据条款"], "裁定人": "", "结论": "", "说明": "", "签署": "",
        }
        for v in verdicts
    ]
    unparsed = [
        {"住院号": p.get("住院号", ""), "来源文件": "", "行号": "", "字段": "",
         "原文": "", "拒判原因": p.get("拒判原因", ""), "状态": p.get("判定状态", "")}
        for p in pendings
    ]
    audit_events = [
        {"事件": "批次开始", "batch_id": batch_id, "口径版本": POLICY_VERSION},
        *[{"事件": "输入清单", "batch_id": batch_id, **m} for m in manifest],
        *[{"事件": "判定", "batch_id": batch_id, **v} for v in verdicts],
        {"事件": "批次结束", "batch_id": batch_id,
         "住院人数": len(events_by_encounter), "差异条数": len(verdicts),
         "待确认条数": len(pendings), "脏行数": len(dirty)},
    ]

    data = PackageData(
        batch_id=batch_id, reference_time=reference,
        verdicts=verdicts, adjudications=adjudications,
        unparsed=unparsed, source_index=source_index,
        audit_events=audit_events, model_state="OK", submitted_count=0,
    )
    package_dir = out_dir / batch_id
    paths = assemble_package(data, package_dir)

    # 事实库落库：四窗口事实 + 口径配置事实 + 审计
    store = FactStore(db_path)
    from .facts.timeline import build_occupancy_intervals
    for enc, evs in events_by_encounter.items():
        occ, _, _, unclosed, _, _ = build_occupancy_intervals(evs, reference)
        for idx, interval in enumerate(occ):
            from .models import EventType, Fact, SourceKind
            store.upsert_facts([Fact(
                fact_id=f"{batch_id}-{enc}-{idx}",
                encounter_no=enc, event_type=EventType.ADMIT,
                valid_at=interval.start, invalid_at=interval.end,
                reference_time=reference, source_kind=SourceKind.HIS_EVENT,
                source_file=interval.source_file, row_no=interval.row_no,
                field=interval.field, unclosed=unclosed, batch_id=batch_id,
            )])
    store.write_policy_facts(load_conventions().as_facts())
    store.log_audit(batch_id, "批次结束", {"差异条数": len(verdicts)})
    store.close()

    # 运行摘要六数（与导出包一致）
    from .export.package import run_summary
    summary = run_summary(data)
    summary["口径待定数"] = pending_convention

    return BatchReport(
        batch_id=batch_id, reference_time=reference,
        package_paths=paths, summary=summary,
        verdicts=verdicts, pendings=pendings, dirty=dirty,
    )
