"""裁定回填表生成与严格解析（护士长回填 → 主管签署 → 下一轮 submit 消费）。

依据 task45 / spec.md §3「确认回写」：

* 回填表四列：``裁定人 / 结论 / 说明 / 签署``，结论四值枚举共用状态机真源；
* 解析用 openpyxl 严格校验：结论枚举、签署非空、需补材料说明非空、裁定人与签署人不同；
  任何问题带**行号**返回，严格模式下抛 :class:`AdjudicationSheetError`；
* 只有「认可差异且已签署」进提交清单，其余行进待确认清单并写明原因；
* 同批重跑幂等辅助：行唯一键 ``encounter_no + fee_item_code + period_start`` 去重、
  产物 sha256 排除时间戳字段、已有裁定不被覆盖（task46）。

本模块不写 CLI、不改取数与导出层；xlsx 样式只做最小可读排版，不碰主题令牌。
"""

from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Iterable, Mapping

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font
from openpyxl.worksheet.datavalidation import DataValidation

from ..models import Adjudication
from .state_machine import CONCLUSIONS, STATE_DETECTED

__all__ = [
    "BODY_HEADERS",
    "FILL_COLUMNS",
    "SHEET_NAME",
    "NOTE_SHEET_NAME",
    "REQUIRED_HEADERS",
    "TIMESTAMP_FIELDS",
    "AdjudicationSheet",
    "AdjudicationSheetError",
    "SheetIssue",
    "dedup_rows",
    "parse_adjudication_sheet",
    "preserve_existing_adjudication",
    "row_key",
    "stable_sha256",
    "write_adjudication_sheet",
    "write_stable_csv",
]

SHEET_NAME = "裁定回填"
NOTE_SHEET_NAME = "填写说明"

#: 差异表关键列 + 四列回填位（裁定人 / 结论 / 说明 / 签署）
BODY_HEADERS: tuple[str, ...] = (
    "行号",
    "住院号",
    "费用项目编码",
    "费用项目名称",
    "账期起",
    "账期止",
    "计费天数",
    "还原占床天数",
    "差值天数",
    "裁定人",
    "结论",
    "说明",
    "签署",
)
FILL_COLUMNS: tuple[str, ...] = ("裁定人", "结论", "说明", "签署")
REQUIRED_HEADERS: tuple[str, ...] = ("行号", "住院号", "费用项目编码", "裁定人", "结论", "说明", "签署")

#: 产物哈希时排除的运行时间戳字段（历史批次不因重跑时间而变）
TIMESTAMP_FIELDS: frozenset[str] = frozenset(
    {"changed_at", "submitted_at", "logged_at", "generated_at", "timestamp", "批次参考时点", "运行时间戳"}
)


@dataclass(frozen=True)
class SheetIssue:
    """回填表的一处校验问题，``row`` 为 xlsx 实际行号（1 起）。"""

    code: str
    row: int
    column: str
    message: str

    def __str__(self) -> str:
        where = f"第 {self.row} 行" if self.row else "表头"
        return f"[{self.code}] {where}「{self.column}」：{self.message}"


class AdjudicationSheetError(RuntimeError):
    """严格校验失败。``code`` 取首个问题码，``issues`` 保留全部问题与行号。"""

    def __init__(self, issues: list[SheetIssue]) -> None:
        detail = "；".join(str(issue) for issue in issues)
        super().__init__(detail)
        self.issues = issues
        self.code = issues[0].code if issues else "ADJ_SHEET_INVALID"

    def __str__(self) -> str:
        return f"[{self.code}] 裁定回填表校验失败：{super().__str__()}"


@dataclass
class AdjudicationSheet:
    """解析结果：裁定列表 + 问题清单 + 提交/待确认分流。"""

    adjudications: list[Adjudication] = field(default_factory=list)
    issues: list[SheetIssue] = field(default_factory=list)

    def raise_if_invalid(self) -> None:
        if self.issues:
            raise AdjudicationSheetError(self.issues)

    @property
    def submit_rows(self) -> list[Adjudication]:
        """仅「认可差异且已签署」进提交清单。"""
        return [
            item for item in self.adjudications
            if item.conclusion == "认可差异" and item.signed
        ]

    @property
    def pending_rows(self) -> list[tuple[Adjudication, str]]:
        """其余行进入待确认清单，逐行给出原因。"""
        result: list[tuple[Adjudication, str]] = []
        for item in self.adjudications:
            if item.conclusion == "认可差异" and item.signed:
                continue
            result.append((item, _pending_reason(item)))
        return result


def _pending_reason(item: Adjudication) -> str:
    """待确认原因：按岗位可读的口径写明谁来处理。"""
    if not item.conclusion:
        return "未裁定：请护士长回填结论"
    if not item.signed:
        return "未签署：请收费处主管签署后重跑"
    if item.conclusion == "不认可":
        return "结论为「不认可」：不写回 HIS，转人工复核"
    if item.conclusion == "需补材料":
        return "结论为「需补材料」：补齐材料后由护士长重填"
    if item.conclusion == "口径待定":
        return "结论为「口径待定」：院内口径确认前不得写回"
    return f"结论「{item.conclusion}」不在可提交范围：转人工处理"


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def write_adjudication_sheet(path: str | Path, rows: Iterable[Mapping[str, object]]) -> Path:
    """生成裁定回填表 xlsx：表头 + 差异行 + 结论下拉 + 填写说明页。"""
    target = Path(path)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = SHEET_NAME
    sheet.append(list(BODY_HEADERS))
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center")

    count = 0
    for row in rows:
        sheet.append([_cell_text(row.get(header, "")) for header in BODY_HEADERS])
        count += 1

    # 结论枚举作为下拉项，防止回填时手敲出枚举外的值
    validation = DataValidation(
        type="list",
        formula1='"' + ",".join(CONCLUSIONS) + '"',
        allow_blank=True,
        showErrorMessage=True,
        error="结论只能取：认可差异 / 不认可 / 需补材料 / 口径待定",
    )
    sheet.add_data_validation(validation)
    validation.add(f"K2:K{max(2, count + 1)}")

    guide = workbook.create_sheet(NOTE_SHEET_NAME)
    guide.append(["列 / 项", "填写说明"])
    for cell in guide[1]:
        cell.font = Font(bold=True)
    guide.append(["裁定人", "护士长账号；须与签署人不同"])
    guide.append(["结论", "四值枚举：" + " / ".join(CONCLUSIONS)])
    guide.append(["说明", "结论为「需补材料」时必填；写清所缺材料或裁定依据"])
    guide.append(["签署", "收费处主管账号；非空即视为已签署，与裁定人不得同一账号"])
    guide.append(["提交规则", "仅「认可差异」且已签署的行进入提交清单，其余行转人工处理"])
    workbook.save(target)
    return target


def parse_adjudication_sheet(
    path: str | Path,
    *,
    strict: bool = True,
) -> AdjudicationSheet:
    """读取回填后的 xlsx 并严格校验；``strict=False`` 时只返回问题清单。"""
    workbook = load_workbook(Path(path), data_only=True, read_only=True)
    if SHEET_NAME not in workbook.sheetnames:
        issue = SheetIssue("ADJ_SHEET_MISSING_SHEET", 0, SHEET_NAME, "缺少「裁定回填」工作表")
        result = AdjudicationSheet(issues=[issue])
        if strict:
            result.raise_if_invalid()
        return result

    sheet = workbook[SHEET_NAME]
    header_row = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), ())
    headers = [_cell_text(value) for value in header_row]
    missing = [name for name in REQUIRED_HEADERS if name not in headers]
    if missing:
        issue = SheetIssue(
            "ADJ_SHEET_MISSING_COLUMN", 1, "、".join(missing), f"回填表缺少必填列：{'、'.join(missing)}"
        )
        result = AdjudicationSheet(issues=[issue])
        if strict:
            result.raise_if_invalid()
        return result
    position = {name: headers.index(name) for name in BODY_HEADERS if name in headers}

    result = AdjudicationSheet()
    for row_no, values in enumerate(
        sheet.iter_rows(min_row=2, values_only=True), start=2
    ):
        if not any(_cell_text(value) for value in values):
            continue  # 空行不是脏行，跳过

        def cell(name: str) -> str:
            index = position.get(name)
            return _cell_text(values[index]) if index is not None and index < len(values) else ""

        row_id = cell("行号")
        adjudicator = cell("裁定人")
        conclusion = cell("结论")
        note = cell("说明")
        signer = cell("签署")

        if conclusion and conclusion not in CONCLUSIONS:
            result.issues.append(
                SheetIssue(
                    "ADJ_SHEET_INVALID_CONCLUSION", row_no, "结论",
                    f"结论「{conclusion}」不在枚举「{' / '.join(CONCLUSIONS)}」内",
                )
            )
        if conclusion and not adjudicator:
            result.issues.append(
                SheetIssue("ADJ_SHEET_MISSING_ADJUDICATOR", row_no, "裁定人", "已填结论但裁定人为空")
            )
        if not signer:
            result.issues.append(
                SheetIssue("ADJ_SHEET_UNSIGNED", row_no, "签署", "签署人为空，视为未签署")
            )
        if conclusion == "需补材料" and not note:
            result.issues.append(
                SheetIssue("ADJ_SHEET_NOTE_REQUIRED", row_no, "说明", "结论为「需补材料」时说明不得为空")
            )
        if adjudicator and signer and adjudicator == signer:
            result.issues.append(
                SheetIssue(
                    "ADJ_SHEET_SAME_PERSON", row_no, "签署",
                    f"裁定人与签署人为同一账号「{signer}」，须分离",
                )
            )

        result.adjudications.append(
            Adjudication(
                row_id=row_id or f"第{row_no}行",
                adjudicator=adjudicator,
                conclusion=conclusion,
                note=note,
                signer=signer,
                signed=bool(signer),
                state=STATE_DETECTED,
            )
        )
    if strict:
        result.raise_if_invalid()
    return result


# --- 同批次重跑幂等辅助（task46） ----------------------------------------


def row_key(row: Mapping[str, object]) -> tuple[str, str, str]:
    """差异行唯一键：``encounter_no + fee_item_code + period_start``。"""
    return (
        _cell_text(row.get("encounter_no")),
        _cell_text(row.get("fee_item_code")),
        _cell_text(row.get("period_start")),
    )


def dedup_rows(
    rows: Iterable[Mapping[str, object]],
) -> tuple[list[dict], list[dict]]:
    """同批次去重：保留首次出现的行，重复行单独返回，顺序稳定。"""
    seen: set[tuple[str, str, str]] = set()
    unique: list[dict] = []
    duplicates: list[dict] = []
    for row in rows:
        key = row_key(row)
        if key in seen:
            duplicates.append(dict(row))
        else:
            seen.add(key)
            unique.append(dict(row))
    return unique, duplicates


def _canonical(row: Mapping[str, object]) -> dict:
    """规范化一行：排除运行时间戳字段，字符串化日期，键排序后交给 json。"""
    return {
        key: row[key].isoformat() if isinstance(row[key], (date, datetime)) else row[key]
        for key in sorted(row)
        if key not in TIMESTAMP_FIELDS
    }


def stable_sha256(rows: Iterable[Mapping[str, object]]) -> str:
    """产物摘要：同输入同摘要，运行时间戳字段变化不影响结果。"""
    payload = json.dumps(
        [_canonical(row) for row in rows],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def write_stable_csv(path: str | Path, rows: Iterable[Mapping[str, object]], headers: Iterable[str]) -> str:
    """落差异表 csv（不含时间戳字段），返回其内容 sha256 供重跑断言。"""
    target = Path(path)
    fields = [name for name in headers if name not in TIMESTAMP_FIELDS]
    materialized = [dict(row) for row in rows]
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in materialized:
            writer.writerow(
                {
                    key: value.isoformat() if isinstance(value, (date, datetime)) else value
                    for key, value in row.items()
                }
            )
    return stable_sha256(materialized)


def preserve_existing_adjudication(
    store,
    row_id: str,
    batch_id: str,
    adjudication: Adjudication,
    *,
    clock: Callable[[], datetime] | None = None,
) -> bool:
    """重跑时保留已有裁定：已签的裁定行不覆盖；无裁定则按传入值写入。

    返回 ``True`` 表示确实写入，``False`` 表示保留了原有裁定。
    """
    from .state_machine import STATE_ADJUDICATED  # 局部导入，避免模块级循环

    existing = store.conn.execute(
        "SELECT conclusion, signed FROM adjudications WHERE row_id=? AND batch_id=?",
        (row_id, batch_id),
    ).fetchone()
    if existing is not None and existing["conclusion"] and existing["signed"]:
        return False
    moment = (clock or datetime.now)().isoformat()
    with store.transaction() as tx:
        tx.execute(
            "INSERT OR REPLACE INTO adjudications("
            "row_id, batch_id, adjudicator, conclusion, note, signer, signed, state, changed_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row_id,
                batch_id,
                adjudication.adjudicator,
                adjudication.conclusion,
                adjudication.note,
                adjudication.signer,
                int(adjudication.signed),
                STATE_ADJUDICATED,
                moment,
            ),
        )
    return True
