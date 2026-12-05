"""task 53：explain 依据展开——判定 → 单据行号 → 原始文件行的双向追溯。

护士长问「凭哪一行」时当场答得出：从差异行一路点到原始文件那一行的原文，
并能从原始行反查回它参与的所有差异行（往返一致）。原文件被覆盖或行号越界时报
明确提示，不静默空白。

出处索引以 ``BasisRef(source_file, row_no, field, excerpt)`` 为真源，与导出包
``source-index.csv`` 同源；本模块读原始文件按行号回显，逐字比对。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .ingest_xlsx import read_text_with_fallback
from .models import BasisRef

__all__ = [
    "SourceIndexError",
    "SourceIndex",
    "EvidenceTrace",
    "read_source_line",
]


class SourceIndexError(RuntimeError):
    """出处不可达。``code`` 给现场错误码，``hint`` 给排查提示。"""

    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint


def read_source_line(source_file: str, row_no: int, root: Path | str = ".") -> str:
    """按行号取原始文件那一行原文（1 起，含表头）；编码走三层回退。

    * 文件不存在 → ``SOURCE_FILE_MISSING``；
    * 行号越界 → ``SOURCE_ROW_OUT_OF_RANGE``；
    * 无法解码 → ``SOURCE_ENCODING_UNKNOWN``。

    xlsx 的「行」取 ``source_file`` 同名 csv / txt 的文本行；真实场景里
    导出包 ``source-index.csv`` 的 excerpt 已固化原文，文件被覆盖时也可回退到 excerpt。
    """
    base = Path(root)
    candidates = [base / source_file, Path(source_file)]
    path = next((p for p in candidates if p.is_file()), None)
    if path is None:
        raise SourceIndexError(
            "SOURCE_FILE_MISSING", f"原始文件已不存在或路径失效：{source_file}",
            "按差异行『依据出处』里的文件名与行号去原始单据翻，或恢复投递目录",
        )
    if path.suffix.lower() in {".xlsx", ".xlsm"}:
        raise SourceIndexError(
            "SOURCE_XLSX_NEEDS_EXCERPT", f"xlsx 原文件需按单元格回显：{source_file}",
            "用导出包 source-index.csv 固化的原文片段回显（xlsx 无稳定文本行号）",
        )
    try:
        text, _ = read_text_with_fallback(path)
    except Exception as exc:  # IngestError
        raise SourceIndexError(
            "SOURCE_ENCODING_UNKNOWN", f"原始文件无法解码：{source_file}｜{exc}",
            "用导出包 source-index.csv 里固化的 excerpt 片段",
        ) from exc
    lines = text.splitlines()
    if row_no < 1 or row_no > len(lines):
        raise SourceIndexError(
            "SOURCE_ROW_OUT_OF_RANGE", f"行号 {row_no} 越界：{source_file} 共 {len(lines)} 行",
            "核对『依据行号』是否在文件有效范围内，或文件已被覆盖需重新导出",
        )
    return lines[row_no - 1]


@dataclass
class EvidenceTrace:
    """一行的完整证据链：判定 + 四窗口 + 出处。"""

    row_id: str
    verdict: str
    rule_id: str
    basis_clause: str
    four_windows: dict[str, str] = field(default_factory=dict)
    facts: list[str] = field(default_factory=list)
    refs: list[BasisRef] = field(default_factory=list)

    def render(self) -> str:
        lines = [
            f"行ID {self.row_id}　判定 {self.verdict}（规则 {self.rule_id}）",
            f"依据：{self.basis_clause}",
        ]
        if self.four_windows:
            windows = "　".join(f"{k}={v}" for k, v in self.four_windows.items())
            lines.append(f"四窗口：{windows}")
        if self.facts:
            lines.append("参与计算的事实：")
            lines.extend(f"  - {f}" for f in self.facts)
        lines.append("出处链：")
        for ref in self.refs:
            lines.append(f"  {ref.source_file}#{ref.row_no}({ref.field})　{ref.excerpt}")
        return "\n".join(lines)


class SourceIndex:
    """双向出处索引：行ID ⇄ (source_file, row_no, field)。"""

    def __init__(self, root: Path | str = ".") -> None:
        self.root = root
        self._by_row: dict[str, list[BasisRef]] = {}
        self._by_source: dict[tuple[str, int], set[str]] = {}

    def add(self, row_id: str, refs: list[BasisRef]) -> None:
        self._by_row[row_id] = list(refs)
        for ref in refs:
            self._by_source.setdefault((ref.source_file, ref.row_no), set()).add(row_id)

    def forward(self, row_id: str) -> list[BasisRef]:
        """判定行 → 出处列表；未知行返回空列表。"""
        return list(self._by_row.get(row_id, []))

    def reverse(self, source_file: str, row_no: int) -> list[str]:
        """原始文件行 → 参与的所有差异行 id（往返一致）。"""
        return sorted(self._by_source.get((source_file, row_no), set()))

    def excerpt(self, row_id: str, *, fallback: bool = True) -> str:
        """取该行原文片段；xlsx 或文件丢失时回退到固化的 excerpt。"""
        refs = self.forward(row_id)
        if not refs:
            return ""
        ref = refs[0]
        if not fallback:
            return read_source_line(ref.source_file, ref.row_no, root=self.root)
        try:
            return read_source_line(ref.source_file, ref.row_no, root=self.root)
        except SourceIndexError:
            return ref.excerpt
