"""取数：护理站投递文件（xlsx / csv）→ 内部结构 ``OccupancyEvent`` / ``FeeLine``。

本模块处理的是**护理站手抄登记本**的真实形态：

* 两行表头（第一行是合并的标题，第二行才是列名）；
* 合并单元格（同一病区连续几行只填一次，床号同理）；
* GB18030 编码（护理站导出的 csv 常见 GBK/GB18030，含 GBK 覆盖不到的生僻字）；
* 相对时间表述（「3月5日下午」「术后第2天回」——没有锚点就不给绝对日期）；
* 缺列脏行、重复导出行。

**行级出处**贯穿全程：每条事件都带 ``source_file`` + ``row_no`` + ``field``，
判定可以一路回指到原始文件的某一行、某一列。

本模块是竖切版本；任务 6 会在其基础上补齐取数适配层的失败路径并迁入
``adapters/file_drop.py``（统一契约 ``fetch(encounter_no, window)``）。
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from openpyxl import load_workbook

from .models import (
    DirtyRow,
    EventType,
    FeeLine,
    OccupancyEvent,
    SourceKind,
)

# 院内批次参考时区（东八区）。批次参考时点决定「按日切分」的日界与开口区间的截断。
BATCH_TZ = timezone(timedelta(hours=8), name="+08:00")

# 登记类型 → 事件类型。护理站的登记本把入科、转科、外出、归返、出院、借用床登记在一张表上。
REGISTRY_TYPE_MAP: dict[str, EventType] = {
    "入科": EventType.ADMIT,
    "入院": EventType.ADMIT,
    "转科": EventType.TRANSFER,
    "换床": EventType.BED_CHANGE,
    "外出": EventType.LEAVE_START,
    "外出请假": EventType.LEAVE_START,
    "归返": EventType.LEAVE_RETURN,
    "返院": EventType.LEAVE_RETURN,
    "出院": EventType.DISCHARGE,
    "借用床": EventType.BORROW_BED,
    "借用": EventType.BORROW_BED,
}

# 列名 → 内部字段。表头写法在院内各护理站不一致，用包含匹配放宽。
COLUMN_ALIASES: dict[str, str] = {
    "住院号": "encounter_no",
    "住院病案号": "encounter_no",
    "病区": "ward_code",
    "病区码": "ward_code",
    "床号": "bed_no",
    "登记类型": "event_type",
    "事件类型": "event_type",
    "发生时间": "occurred_at",
    "登记时间": "occurred_at",
    "归返时间": "occurred_at_end",
    "备注": "remark",
    "事由": "remark",
    "序号": "seq",
}

FEE_COLUMN_ALIASES: dict[str, str] = {
    "住院号": "encounter_no",
    "费用项目编码": "fee_item_code",
    "项目编码": "fee_item_code",
    "费用项目名称": "fee_item_name",
    "项目名称": "fee_item_name",
    "账期起": "period_start",
    "账期止": "period_end",
    "计费天数": "billed_days",
    "收费天数": "billed_days",
    "费用发生日期": "fee_date",
}

# 相对时间表述：没有锚点就不给绝对日期，原文留档、字段置空、标 unparsed。
_ABSOLUTE_DT_PATTERNS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y/%m/%d",
    "%Y.%m.%d %H:%M",
    "%Y.%m.%d",
)
_RELATIVE_RE = re.compile(
    r"(\d{1,2}\s*月\s*\d{1,2}\s*日)|(术后第\s*\d+\s*天)|(次日)|(隔日)|(当天)|(数日后)"
)


class IngestError(RuntimeError):
    """取数失败。``code`` 供上层区分错误类别，``hint`` 是给现场看的排查提示。"""

    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint


# --------------------------------------------------------------------------
# 文本与时间
# --------------------------------------------------------------------------


def read_text_with_fallback(path: Path) -> tuple[str, str]:
    """按 UTF-8 → GB18030 → GBK 逐级解码，返回 ``(文本, 命中的编码)``。

    护理站导出的 csv 常是 GBK/GB18030；GB18030 覆盖 GBK 全部字符并多出
    CJK 扩展区，因此顺序上 GB18030 先于 GBK。任一级解出替换字符 U+FFFD 说明
    这一级选错了编码，继续往下试；三级都失败才报编码未知，**不允许乱码入库**。
    """
    raw = path.read_bytes()
    last_error: Exception | None = None
    for encoding in ("utf-8", "gb18030", "gbk"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError as exc:  # 该编码解不动这份字节
            last_error = exc
            continue
        if "�" in text:
            last_error = IngestError(
                "ADAPTER_ENCODING_UNKNOWN",
                f"文件 {path.name} 以 {encoding} 解出替换字符",
            )
            continue
        return text, encoding
    raise IngestError(
        "ADAPTER_ENCODING_UNKNOWN",
        f"文件 {path.name} 无法按 UTF-8 / GB18030 / GBK 解码：{last_error}",
        "请确认投递目录下的文件编码，或让信息科按 UTF-8 重新导出",
    )


def parse_datetime_or_relative(raw: str) -> tuple[datetime | None, str | None, str]:
    """解析时刻文本。

    返回 ``(绝对时刻 | None, 相对时间原文 | None, 解析说明)``。

    相对时间表述（「3月5日下午」「术后第2天回」）**不臆测绝对日期**：
    时刻置空、原文留档，调用方据此标 ``unparsed``，该条不参与天数结论。
    """
    text = (raw or "").strip()
    if not text:
        return None, None, "时间为空"
    if _RELATIVE_RE.search(text):
        return None, text, "相对时间表述，无锚点待解析"
    for pattern in _ABSOLUTE_DT_PATTERNS:
        try:
            naive = datetime.strptime(text, pattern)
        except ValueError:
            continue
        return naive.replace(tzinfo=BATCH_TZ), None, "绝对时刻"
    return None, text, "无法识别的时刻格式"


def _parse_date(raw: str) -> date | None:
    text = (raw or "").strip()
    if not text:
        return None
    for pattern in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def _to_float(raw: str) -> float | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()


# --------------------------------------------------------------------------
# xlsx：护理站登记本
# --------------------------------------------------------------------------


def _merged_value_map(sheet) -> dict[tuple[int, int], str]:
    """合并单元格的向上继承：被合并区域内的非左上角单元格取左上角的值。

    护理站登记本里「同一病区连续三行只填一次病区码」是常态，
    不继承就会把后两行当成缺列脏行丢掉。
    """
    filled: dict[tuple[int, int], str] = {}
    for rng in sheet.merged_cells.ranges:
        anchor = _cell_text(sheet.cell(row=rng.min_row, column=rng.min_col).value)
        if not anchor:
            continue
        for row in range(rng.min_row, rng.max_row + 1):
            for col in range(rng.min_col, rng.max_col + 1):
                if (row, col) != (rng.min_row, rng.min_col):
                    filled[(row, col)] = anchor
    return filled


def _find_header_row(sheet, aliases: dict[str, str]) -> tuple[int, dict[str, int]] | None:
    """在前若干行里找表头行，返回 ``(表头行号, 列名→列号)``。

    表头行 = 第一个同时含「住院号」与「计费天数」或「登记类型」的行。
    """
    wanted = set(aliases)
    for row_idx, row in enumerate(sheet.iter_rows(min_row=1, max_row=12), start=1):
        texts = [_cell_text(c.value) for c in row]
        if not any("住院号" in t for t in texts):
            continue
        column_map: dict[str, int] = {}
        for col_idx, text in enumerate(texts, start=1):
            for alias, canonical in aliases.items():
                if alias in text and canonical not in column_map:
                    column_map[canonical] = col_idx
                    break
        if "encounter_no" in column_map and (
            "billed_days" in column_map or "event_type" in column_map
        ):
            return row_idx, column_map
    return None


def read_registry_workbook(path: Path) -> tuple[list[OccupancyEvent], list[DirtyRow]]:
    """读护理站登记本 xlsx → ``(事件列表, 脏行列表)``。

    * 两行表头：跳过标题行，从真正的列名行开始；
    * 合并单元格：病区码 / 床号向上继承；
    * 缺列脏行：缺住院号或缺登记类型的行进脏行清单，不进主表；
    * 重复导出行：同内容行只留最早出现的那行，其余进脏行清单并记出处。
    """
    try:
        workbook = load_workbook(path, data_only=True, read_only=False)
    except Exception as exc:  # 坏表不能带崩同批其余文件
        raise IngestError(
            "ADAPTER_WORKBOOK_INVALID",
            f"文件 {path.name} 无法按 xlsx 打开：{exc}",
            "请确认该文件是 Excel 工作簿且未损坏",
        ) from exc

    try:
        sheet = workbook.active
        header = _find_header_row(sheet, COLUMN_ALIASES)
        if header is None:
            raise IngestError(
                "ADAPTER_MISSING_COLUMN",
                f"文件 {path.name} 未找到含「住院号」的表头行",
                "护理站登记本表头需含「住院号」「登记类型」两列",
            )
        header_row, column_map = header
        merged = _merged_value_map(sheet)

        events: list[OccupancyEvent] = []
        dirty: list[DirtyRow] = []
        seen: dict[tuple, int] = {}

        for row_idx, row in enumerate(
            sheet.iter_rows(min_row=header_row + 1), start=header_row + 1
        ):
            raw_cells = {c.column: _cell_text(c.value) for c in row}
            values: dict[str, str] = {}
            for canonical, col_idx in column_map.items():
                text = raw_cells.get(col_idx, "")
                if not text:
                    text = merged.get((row_idx, col_idx), "")
                values[canonical] = text

            if not any(values.values()):
                continue  # 空行直接跳过

            encounter_no = values.get("encounter_no", "").strip()
            type_text = values.get("event_type", "").strip()
            if not encounter_no:
                dirty.append(
                    DirtyRow(
                        source_file=path.name,
                        row_no=row_idx,
                        reason="缺关键列",
                        detail=f"住院号为空（登记类型={type_text or '空'}），按实体锚规则拒绝合并",
                    )
                )
                continue
            event_type = REGISTRY_TYPE_MAP.get(type_text)
            if event_type is None:
                dirty.append(
                    DirtyRow(
                        source_file=path.name,
                        row_no=row_idx,
                        reason="缺关键列",
                        detail=f"登记类型「{type_text or '空'}」不在受支持类型内",
                    )
                )
                continue

            occurred_at, relative_expr, note = parse_datetime_or_relative(
                values.get("occurred_at", "")
            )
            end_at, end_relative, _ = parse_datetime_or_relative(
                values.get("occurred_at_end", "")
            )

            dedup_key = (
                encounter_no,
                event_type.value,
                occurred_at.isoformat() if occurred_at else relative_expr,
                values.get("ward_code", ""),
                values.get("bed_no", ""),
            )
            if dedup_key in seen:
                dirty.append(
                    DirtyRow(
                        source_file=path.name,
                        row_no=row_idx,
                        reason="重复导出行",
                        detail=f"与第 {seen[dedup_key]} 行内容重复，保留最早出现的一行",
                    )
                )
                continue
            seen[dedup_key] = row_idx

            parse_status = "parsed" if occurred_at is not None else "unparsed"
            events.append(
                OccupancyEvent(
                    encounter_no=encounter_no,
                    event_type=event_type,
                    occurred_at=occurred_at,
                    occurred_at_end=end_at,
                    ward_code=values.get("ward_code") or None,
                    bed_no=values.get("bed_no") or None,
                    source_kind=SourceKind.LEAVE_REGISTRY,
                    source_file=path.name,
                    row_no=row_idx,
                    field="occurred_at",
                    remark=values.get("remark") or None,
                    relative_time_expr=relative_expr or end_relative,
                    parse_status=parse_status,
                    parse_note=None if parse_status == "parsed" else note,
                )
            )
        return events, dirty
    finally:
        workbook.close()


# --------------------------------------------------------------------------
# csv：HIS 费用明细
# --------------------------------------------------------------------------


def read_fee_detail_csv(path: Path) -> tuple[list[FeeLine], list[DirtyRow]]:
    """读 HIS 导出的按日计费费用明细 csv → ``(费用明细行, 脏行列表)``。"""
    text, _encoding = read_text_with_fallback(path)
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if not rows:
        return [], [DirtyRow(source_file=path.name, row_no=0, reason="空文件", detail="无数据行")]

    header_row = 0
    column_map: dict[str, int] = {}
    for idx, row in enumerate(rows[:12]):
        texts = [_cell_text(v) for v in row]
        if not any("住院号" in t for t in texts):
            continue
        for col_idx, cell in enumerate(texts):
            for alias, canonical in FEE_COLUMN_ALIASES.items():
                if alias in cell and canonical not in column_map:
                    column_map[canonical] = col_idx
                    break
        if "encounter_no" in column_map and "billed_days" in column_map:
            header_row = idx
            break
    else:
        return [], [
            DirtyRow(
                source_file=path.name,
                row_no=0,
                reason="缺关键列",
                detail="未找到含「住院号」「计费天数」的表头行",
            )
        ]

    lines: list[FeeLine] = []
    dirty: list[DirtyRow] = []
    for idx, row in enumerate(rows[header_row + 1 :], start=header_row + 2):
        if not any(_cell_text(v) for v in row):
            continue

        def pick(canonical: str) -> str:
            col_idx = column_map.get(canonical)
            if col_idx is None or col_idx >= len(row):
                return ""
            return _cell_text(row[col_idx])

        encounter_no = pick("encounter_no").strip()
        billed_days = _to_float(pick("billed_days"))
        period_start = _parse_date(pick("period_start"))
        period_end = _parse_date(pick("period_end"))
        if not encounter_no or billed_days is None or period_start is None or period_end is None:
            dirty.append(
                DirtyRow(
                    source_file=path.name,
                    row_no=idx,
                    reason="缺关键列",
                    detail=(
                        f"住院号={encounter_no or '空'} 计费天数={pick('billed_days') or '空'} "
                        f"账期起={pick('period_start') or '空'} 账期止={pick('period_end') or '空'}"
                    ),
                )
            )
            continue
        lines.append(
            FeeLine(
                encounter_no=encounter_no,
                fee_item_code=pick("fee_item_code") or "FI-UNKNOWN",
                fee_item_name=pick("fee_item_name") or "未命名按日计费项目",
                period_start=period_start,
                period_end=period_end,
                billed_days=billed_days,
                fee_date=_parse_date(pick("fee_date")),
                source_file=path.name,
                row_no=idx,
            )
        )
    return lines, dirty


def read_fee_detail_by_ext(path: Path) -> tuple[list[FeeLine], list[DirtyRow]]:
    """按扩展名分派费用明细读取（xlsx 投递形态与 csv 导出形态同源同结构）。"""
    if path.suffix.lower() == ".csv":
        return read_fee_detail_csv(path)
    workbook = load_workbook(path, data_only=True)
    try:
        sheet = workbook.active
        header = _find_header_row(sheet, FEE_COLUMN_ALIASES)
        if header is None:
            return [], [
                DirtyRow(
                    source_file=path.name,
                    row_no=0,
                    reason="缺关键列",
                    detail="未找到含「住院号」「计费天数」的表头行",
                )
            ]
        header_row, column_map = header
        merged = _merged_value_map(sheet)
        lines: list[FeeLine] = []
        dirty: list[DirtyRow] = []
        for row_idx, row in enumerate(
            sheet.iter_rows(min_row=header_row + 1), start=header_row + 1
        ):
            values: dict[str, str] = {}
            for canonical, col_idx in column_map.items():
                text = _cell_text(row[col_idx - 1].value) if col_idx <= len(row) else ""
                if not text:
                    text = merged.get((row_idx, col_idx), "")
                values[canonical] = text
            if not any(values.values()):
                continue
            encounter_no = values.get("encounter_no", "").strip()
            billed_days = _to_float(values.get("billed_days", ""))
            period_start = _parse_date(values.get("period_start", ""))
            period_end = _parse_date(values.get("period_end", ""))
            if not encounter_no or billed_days is None or period_start is None or period_end is None:
                dirty.append(
                    DirtyRow(
                        source_file=path.name,
                        row_no=row_idx,
                        reason="缺关键列",
                        detail=f"住院号={encounter_no or '空'} 计费天数={values.get('billed_days', '')}",
                    )
                )
                continue
            lines.append(
                FeeLine(
                    encounter_no=encounter_no,
                    fee_item_code=values.get("fee_item_code") or "FI-UNKNOWN",
                    fee_item_name=values.get("fee_item_name") or "未命名按日计费项目",
                    period_start=period_start,
                    period_end=period_end,
                    billed_days=billed_days,
                    fee_date=_parse_date(values.get("fee_date", "")),
                    source_file=path.name,
                    row_no=row_idx,
                )
            )
        return lines, dirty
    finally:
        workbook.close()


__all__ = [
    "BATCH_TZ",
    "IngestError",
    "parse_datetime_or_relative",
    "read_fee_detail_by_ext",
    "read_fee_detail_csv",
    "read_registry_workbook",
    "read_text_with_fallback",
]
