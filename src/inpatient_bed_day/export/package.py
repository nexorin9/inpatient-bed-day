"""导出包组装：差异表 + 裁定回填表 + unparsed 表 + 出处索引 + 运行审计 + 首页口径说明。

导出包目录 ``out/<date>/<batch_id>/``，六类文件固定名，可被下游脚本消费。
首页口径说明写三套天数口径与 T-1…T-4 待确认项——否则拿包的人会按自己的理解算。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import CONVENTION_ITEMS, convention_version
from ..facts.timeline import DAY_CONVENTION, POLICY_VERSION
from ..theme import font_stack, semantic_roles
from .sheets import write_sheet_pair, write_csv

__all__ = [
    "EXPORT_FILES",
    "PackageData",
    "assemble_package",
    "write_package",
    "run_summary",
    "COVER_CONVENTIONS",
]

#: 导出包六类文件（固定文件名，下游脚本按此消费）
EXPORT_FILES: tuple[str, ...] = (
    "README-口径说明.md",
    "verdicts.csv",
    "adjudication-sheet.csv",
    "unparsed.csv",
    "source-index.csv",
    "run-audit.jsonl",
)

#: 首页口径说明里的待确认口径项
COVER_CONVENTIONS = CONVENTION_ITEMS

#: 差异表固定列（task 50）
VERDICT_HEADERS = [
    "行ID", "住院号", "费用项目编码", "费用项目名称", "账期起", "账期止",
    "计费天数", "还原占床天数", "差值天数", "判定", "违规类型",
    "依据条款", "判定状态", "依据行号索引", "口径版本",
]

#: 裁定回填表固定列 + 四列回填位（task 45 / 50）
ADJUDICATION_HEADERS = [
    "行ID", "住院号", "费用项目", "计费天数", "还原占床天数", "差值天数",
    "判定依据", "裁定人", "结论", "说明", "签署",
]

#: unparsed 表列
UNPARSED_HEADERS = ["住院号", "来源文件", "行号", "字段", "原文", "拒判原因", "状态"]

#: 出处索引列
SOURCE_INDEX_HEADERS = ["行ID", "来源文件", "行号", "字段", "原文片段"]


@dataclass
class PackageData:
    """导出包输入数据（由 CLI/流水线填充）。"""

    batch_id: str
    reference_time: datetime
    verdicts: list[dict] = field(default_factory=list)
    adjudications: list[dict] = field(default_factory=list)
    unparsed: list[dict] = field(default_factory=list)
    source_index: list[dict] = field(default_factory=list)
    audit_events: list[dict] = field(default_factory=list)
    model_state: str = "OK"
    submitted_count: int = 0

    def rows_as_dicts(self, headers: list[str], rows: list[dict]) -> list[dict]:
        return [{h: row.get(h, "") for h in headers} for row in rows]


def _cover_markdown(data: PackageData, summary: dict) -> str:
    """首页口径说明：三套天数口径 + T-1…T-4 待确认项 + 运行摘要六数。"""
    lines = [
        "# 住院按日计费天数核算 · 导出包口径说明",
        "",
        f"- 批次标识：{data.batch_id}",
        f"- 批次参考时点：{data.reference_time.isoformat()}",
        f"- 口径版本：{POLICY_VERSION}（配置版本 {convention_version()}）",
        f"- 正文与表格字体：{font_stack()}",
        "",
        "## 三套天数口径（本产品不另立第四套）",
        "",
        "| 口径 | 定义 | 差异来源 |",
        "|---|---|---|",
        "| 账单天数 billed_days | HIS 费用明细已计费天数 | 被核对对象 |",
        "| 还原占床天数 restored_days | 按出账时点取占床事实还原（半天记 0.5 天） | 本产品核算口径 |",
        "| 住院日历天数 | 出院日 − 入院日 + 1 | 入院/出院当日各计 1 天 |",
        "",
        DAY_CONVENTION,
        "",
        "## 待确认口径项（未取得院内书面确认，相关行不进写回清单）",
        "",
    ]
    for key, desc in COVER_CONVENTIONS.items():
        lines.append(f"- {key}：{desc}")
    lines += [
        "",
        "## 状态语义色（与终端一致）",
        "",
        "命中=danger / 未命中=success / 口径待定=warning / 数据不可得=info；"
        "颜色同时带文字符号，色盲可辨。语义色令牌：" + "、".join(semantic_roles()) + "。",
        "",
        "## 运行摘要（六数）",
        "",
    ]
    for key, value in summary.items():
        lines.append(f"- {key}：{value}")
    lines.append("")
    return "\n".join(lines)


def run_summary(data: PackageData) -> dict[str, Any]:
    """运行摘要六数：住院人数 / 差异条数 / 口径待定数 / unparsed 数 / 模型状态 / 提交条数。"""
    encounter_nos = {v.get("住院号") for v in data.verdicts if v.get("住院号")}
    pending = sum(1 for v in data.verdicts if "口径待定" in str(v.get("判定状态", "")))
    return {
        "住院人数": len(encounter_nos),
        "差异条数": len(data.verdicts),
        "口径待定数": pending,
        "unparsed数": len(data.unparsed),
        "模型状态": data.model_state,
        "提交条数": data.submitted_count,
    }


def assemble_package(data: PackageData, out_dir: Path) -> dict[str, Path]:
    """组装完整导出包到 ``out_dir``，返回六类文件路径字典。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = run_summary(data)

    # 1. 首页口径说明
    cover = out_dir / "README-口径说明.md"
    cover.write_text(_cover_markdown(data, summary), encoding="utf-8")

    # 2. 差异表 + 3. 裁定回填表 + 4. unparsed + 5. 出处索引：csv + xlsx 双份
    write_sheet_pair(out_dir / "verdicts", VERDICT_HEADERS,
                     data.rows_as_dicts(VERDICT_HEADERS, data.verdicts), title="差异表")
    write_sheet_pair(out_dir / "adjudication-sheet", ADJUDICATION_HEADERS,
                     data.rows_as_dicts(ADJUDICATION_HEADERS, data.adjudications), title="裁定回填表")
    write_sheet_pair(out_dir / "unparsed", UNPARSED_HEADERS,
                     data.rows_as_dicts(UNPARSED_HEADERS, data.unparsed), title="未解析表")
    write_sheet_pair(out_dir / "source-index", SOURCE_INDEX_HEADERS,
                     data.rows_as_dicts(SOURCE_INDEX_HEADERS, data.source_index), title="出处索引")

    # 6. 运行审计 jsonl
    audit = out_dir / "run-audit.jsonl"
    with audit.open("w", encoding="utf-8") as handle:
        for event in data.audit_events:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")

    # 运行摘要单独落盘（供下游核对六数）
    (out_dir / "run-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {
        "口径说明": cover,
        "差异表": out_dir / "verdicts.csv",
        "回填表": out_dir / "adjudication-sheet.csv",
        "unparsed": out_dir / "unparsed.csv",
        "出处索引": out_dir / "source-index.csv",
        "运行审计": audit,
    }


def write_package(data: PackageData, out_dir: Path) -> dict[str, Path]:
    """:func:`assemble_package` 的别名，供 CLI 调用。"""
    return assemble_package(data, out_dir)


def package_sha256(out_dir: Path, *, exclude: tuple[str, ...] = ("run-audit.jsonl",)) -> str:
    """导出包可复现性哈希：排除含运行时间戳的审计文件。"""
    digest = hashlib.sha256()
    for path in sorted(out_dir.iterdir()):
        if not path.is_file() or path.name in exclude or path.name == "run-summary.json":
            continue
        if path.suffix == ".xlsx":
            continue  # xlsx 内嵌创建时间戳，不参与哈希
        digest.update(path.name.encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()
