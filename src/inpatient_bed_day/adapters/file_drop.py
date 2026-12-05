"""形态②：文件投递（护理站手抄登记本）→ OccupancyEvent（task 6/18）。

真实形态：``bed-inbox/<YYYY-MM-DD>/`` 下的护理登记 xlsx（两行表头、合并单元格、
空行脏行混在一起）与 GB18030 导出的 csv。本模块负责：

* 三层编码探测 UTF-8 → GB18030 → GBK，替换字符 U+FFFD 判失败，全失败报编码未知；
* 表头行自适应（首行全空或与次行重复则跳过），合并单元格向上继承；
* 超长备注（>2000 字符）截断并记审计警告；缺关键列的行进脏行清单，不进主表；
* 逐文件失败隔离：一份坏表只标记该文件，同批其余表照常产出；
* 重复导出行按出处（file + row + field + occurred_at）与内容去重；
* 相对时间表述保留原文、无锚点置空并标 unparsed。
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from openpyxl import load_workbook

from ..ingest_xlsx import (
    BATCH_TZ,
    COLUMN_ALIASES,
    REGISTRY_TYPE_MAP,
    IngestError,
)
from ..models import DirtyRow, OccupancyEvent, SourceKind
from .base import (
    ADAPTER_ENCODING_UNKNOWN,
    ADAPTER_MISSING_COLUMN,
    ADAPTER_WORKBOOK_INVALID,
    PARTIAL_SUCCESS,
    COMPLETE_SUCCESS,
    BaseAdapter,
    FetchWindow,
    coerce_datetime,
)

MAX_REMARK_LEN = 2000

#: 两行表头里第一行的标题可能含这些字样，不能当列名行。
_TITLE_HINTS = ("登记", "记录", "统计", "表")


@dataclass
class FileDropReport:
    """一次投递批次的完整结果：主表 + 脏行 + 失败文件 + 审计摘要。"""

    events: list[OccupancyEvent] = field(default_factory=list)
    dirty_rows: list[DirtyRow] = field(default_factory=list)
    failed_files: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    summary: dict = field(default_factory=dict)


def decode_text_with_fallback(raw: bytes, file_name: str) -> tuple[str, str]:
    """三层编码探测：UTF-8 → GB18030 → GBK（以 U+FFFD 判定选错编码）。"""
    for encoding in ("utf-8", "gb18030", "gbk"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\ufffd" in text:
            continue
        return text, encoding
    raise IngestError(
        ADAPTER_ENCODING_UNKNOWN,
        f"文件 {file_name} 无法按 UTF-8 / GB18030 / GBK 任一编码解码",
        "请让护理站按 UTF-8 重新导出，或确认该文件不是二进制/加密文件",
    )


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()


def _merged_value_map(sheet) -> dict[tuple[int, int], str]:
    """合并单元格向上继承：被合并区域的非左上角单元格取左上角值。"""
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


def _read_xlsx(path: Path) -> tuple[list[list[object]], dict[tuple[int, int], str]]:
    """读 xlsx → (矩阵, 合并单元格继承表)，行号沿用 Excel 的 1 起编号。"""
    try:
        workbook = load_workbook(path, data_only=True, read_only=False)
    except Exception as exc:
        raise IngestError(
            ADAPTER_WORKBOOK_INVALID,
            f"文件 {path.name} 无法按 xlsx 打开：{exc}",
            "确认文件未损坏、未被加密",
        ) from exc
    try:
        sheet = workbook.active
        matrix = [
            [_cell_text(cell.value) for cell in row]
            for row in sheet.iter_rows(min_row=1)
        ]
        return matrix, _merged_value_map(sheet)
    finally:
        workbook.close()


def _read_csv(path: Path) -> tuple[list[list[object]], dict[tuple[int, int], str]]:
    text, _encoding = decode_text_with_fallback(path.read_bytes(), path.name)
    matrix = [list(row) for row in csv.reader(io.StringIO(text))]
    return matrix, {}


def _find_header(matrix: list[list[object]]) -> tuple[int, dict[str, int]] | None:
    """在前 12 行找表头；首行全空或与次行重复自动跳过（合并表头）。"""
    for idx, row in enumerate(matrix[:12]):
        texts = [_cell_text(v) for v in row]
        if not any("住院号" in t for t in texts):
            continue
        column_map: dict[str, int] = {}
        for col_idx, text in enumerate(texts, start=1):
            for alias, canonical in COLUMN_ALIASES.items():
                if alias in text and canonical not in column_map:
                    column_map[canonical] = col_idx
                    break
        if "encounter_no" in column_map and (
            "event_type" in column_map or "occurred_at" in column_map
        ):
            return idx + 1, column_map
    return None


def _parse_table(
    path: Path,
    matrix: list[list[object]],
    merged: dict[tuple[int, int], str],
    *,
    encounter_no: str | None = None,
    window: FetchWindow | None = None,
) -> FileDropReport:
    """把一张表归一为事件 + 脏行 + 警告；该文件解析失败时抛 IngestError。"""
    header = _find_header(matrix)
    if header is None:
        raise IngestError(
            ADAPTER_MISSING_COLUMN,
            f"文件 {path.name} 未找到含「住院号」的表头行（前 12 行）",
            "护理登记本表头需含「住院号」「登记类型」「发生时间」三列",
        )
    header_row, column_map = header
    required = ("encounter_no", "event_type", "occurred_at")
    missing_required = [name for name in required if name not in column_map]
    if missing_required:
        raise IngestError(
            ADAPTER_MISSING_COLUMN,
            f"文件 {path.name} 表头缺列 {missing_required}；实际列 {list(column_map)}",
            "补齐缺失列后重新投递；缺失项："
            + ", ".join({"encounter_no": "住院号", "event_type": "登记类型", "occurred_at": "发生时间"}.get(n, n) for n in missing_required),
        )

    report = FileDropReport()
    seen: dict[tuple, int] = {}

    for row_no in range(header_row + 1, len(matrix) + 1):
        row = matrix[row_no - 1]
        values: dict[str, str] = {}
        for canonical, col_idx in column_map.items():
            text = _cell_text(row[col_idx - 1]) if col_idx <= len(row) else ""
            if not text:
                text = merged.get((row_no, col_idx), "")
            values[canonical] = text
        if not any(values.values()):
            continue  # 空行直接跳过

        enc = values.get("encounter_no", "").strip()
        type_text = values.get("event_type", "").strip()
        event_type = REGISTRY_TYPE_MAP.get(type_text)
        if not enc or event_type is None:
            report.dirty_rows.append(
                DirtyRow(
                    source_file=path.name,
                    row_no=row_no,
                    reason="缺关键列",
                    detail=f"住院号={enc or '空'}，登记类型={type_text or '空'}（拒绝合并，不进主表）",
                )
            )
            continue

        at, rel, note = coerce_datetime(values.get("occurred_at", ""))
        end_at, end_rel, _ = coerce_datetime(values.get("occurred_at_end", ""))
        remark = values.get("remark", "") or None
        if remark and len(remark) > MAX_REMARK_LEN:
            report.warnings.append(
                f"{path.name} 第 {row_no} 行备注超长（{len(remark)} 字符），"
                f"按 {MAX_REMARK_LEN} 字符截断"
            )
            remark = remark[:MAX_REMARK_LEN]

        # 出处键：file + row + field + occurred_at；内容键用于识别重复导出行。
        at_key = at.astimezone(BATCH_TZ).isoformat() if at else (rel or "")
        provenance = (path.name, row_no, "occurred_at", at_key)
        content_key = (
            enc, event_type.value, at_key,
            values.get("ward_code", ""), values.get("bed_no", ""), remark,
        )
        if content_key in seen:
            report.dirty_rows.append(
                DirtyRow(
                    source_file=path.name,
                    row_no=row_no,
                    reason="重复导出行",
                    detail=f"与第 {seen[content_key]} 行重复（出处键 {provenance}），保留最早一行",
                )
            )
            continue
        seen[content_key] = row_no

        if window is not None and at is not None and not window.contains(at):
            continue
        if encounter_no is not None and enc != encounter_no:
            continue

        parse_status = "parsed" if at is not None else "unparsed"
        report.events.append(
            OccupancyEvent(
                encounter_no=enc,
                event_type=event_type,
                occurred_at=at,
                occurred_at_end=end_at,
                ward_code=values.get("ward_code") or None,
                bed_no=values.get("bed_no") or None,
                source_kind=SourceKind.LEAVE_REGISTRY,
                source_file=path.name,
                row_no=row_no,
                field="occurred_at",
                remark=remark,
                relative_time_expr=rel or end_rel or None,
                parse_status=parse_status,
                parse_note=None if parse_status == "parsed" else (note or "相对时间表述，无锚点待解析"),
            )
        )
    return report


class FileDropAdapter(BaseAdapter):
    """扫描投递目录并归一事件。``inbox_root`` 为 ``bed-inbox`` 根目录。"""

    name = "file_drop"

    def __init__(self, inbox_root: str | Path, *, strict: bool = False) -> None:
        super().__init__()
        self.inbox_root = Path(inbox_root)
        self.strict = strict

    def _date_dirs(self, window: FetchWindow | None) -> list[Path]:
        if not self.inbox_root.exists():
            return []
        dirs = [p for p in self.inbox_root.iterdir() if p.is_dir()]
        if window is not None:
            dirs = [p for p in dirs if window.start.isoformat() <= p.name <= window.end.isoformat()]
        if not dirs and any(
            p.is_file() and p.suffix.lower() in {".xlsx", ".csv"}
            for p in self.inbox_root.iterdir()
        ):
            # 演示/单日批次把文件直接平铺在 inbox 根目录，没有日期子目录。
            # 无日期窗时回退读根目录，避免 ingest 报「有效 0 条」的假空态。
            return [self.inbox_root]
        return sorted(dirs)

    def _files(self, window: FetchWindow | None) -> list[Path]:
        out: list[Path] = []
        for directory in self._date_dirs(window):
            out.extend(
                sorted(p for p in directory.iterdir() if p.suffix.lower() in {".xlsx", ".csv"})
            )
        return out

    def fetch_batch(
        self, encounter_no: str, window: FetchWindow | tuple[date, date] | None
    ) -> FileDropReport:
        """批次取数：逐文件失败隔离，返回完整报告（含脏行/失败文件/警告）。"""
        window = FetchWindow.coerce(window)
        report = FileDropReport()
        files = self._files(window)
        for path in files:
            try:
                if path.suffix.lower() == ".xlsx":
                    matrix, merged = _read_xlsx(path)
                else:
                    matrix, merged = _read_csv(path)
                one = _parse_table(
                    path, matrix, merged, encounter_no=encounter_no, window=window
                )
            except IngestError as exc:
                report.failed_files.append(
                    {
                        "source_file": path.name,
                        "code": exc.code,
                        "reason": str(exc),
                        "hint": exc.hint,
                    }
                )
                if self.strict:
                    raise
                continue
            report.events.extend(one.events)
            report.dirty_rows.extend(one.dirty_rows)
            report.warnings.extend(one.warnings)
        report.summary = {
            "adapter": self.name,
            "encounter_no": encounter_no,
            "window": window.as_params if window else None,
            "fingerprint": self.fingerprint(encounter_no, window),
            "files_scanned": len(files),
            "files_ok": len(files) - len(report.failed_files),
            "files_failed": len(report.failed_files),
            "valid_rows": len(report.events),
            "dirty_rows": len(report.dirty_rows),
            "warnings": len(report.warnings),
            "status": PARTIAL_SUCCESS if report.failed_files else COMPLETE_SUCCESS,
        }
        self.last_summary = report.summary
        return report

    def fetch(
        self, encounter_no: str, window: FetchWindow | tuple[date, date] | None
    ) -> list[OccupancyEvent]:
        enc = str(encounter_no or "").strip()
        if not enc:
            raise IngestError(
                "ADAPTER_REJECT_ENCOUNTER",
                "住院号 encounter_no 为空，按实体锚规则拒绝合并",
                "请取数方补齐住院号后重跑",
            )
        return self.fetch_batch(enc, window).events


def parse_registry_text(text: str, source_file: str) -> tuple[list[OccupancyEvent], list[DirtyRow]]:
    """直接解析已解码的文本（供测试与同源样例使用，不落盘）。"""
    matrix = [list(row) for row in csv.reader(io.StringIO(text))]
    report = _parse_table(Path(source_file), matrix, {})
    return report.events, report.dirty_rows


__all__ = [
    "MAX_REMARK_LEN",
    "FileDropAdapter",
    "FileDropReport",
    "decode_text_with_fallback",
    "parse_registry_text",
]
