"""task 53：explain 双向追溯（≥8 用例）。"""
from __future__ import annotations

import pytest

from inpatient_bed_day.explain import SourceIndex, SourceIndexError, read_source_line
from inpatient_bed_day.models import BasisRef


@pytest.fixture
def source_file(tmp_path):
    p = tmp_path / "登记.csv"
    p.write_text(
        "行号,内容\n"
        "入科2026-03-01,第一行的原文\n"
        "出院2026-03-10,第二行的原文\n"
        "计天数13,第三行的原文\n",
        encoding="utf-8",
    )
    return p


def _index(source_file):
    idx = SourceIndex(root=source_file.parent)
    idx.add("r1", [
        BasisRef(source_file=source_file.name, row_no=2, field="入科时刻", excerpt="入科2026-03-01"),
        BasisRef(source_file=source_file.name, row_no=3, field="出院时刻", excerpt="出院2026-03-10"),
    ])
    idx.add("r2", [
        BasisRef(source_file=source_file.name, row_no=4, field="计费天数", excerpt="计天数13"),
    ])
    return idx


def test_forward_trace(source_file):
    idx = _index(source_file)
    refs = idx.forward("r1")
    assert len(refs) == 2 and refs[0].row_no == 2


def test_reverse_trace(source_file):
    idx = _index(source_file)
    assert idx.reverse(source_file.name, 3) == ["r1"]
    assert idx.reverse(source_file.name, 99) == []


def test_round_trip(source_file):
    idx = _index(source_file)
    refs = idx.forward("r1")
    for ref in refs:
        assert "r1" in idx.reverse(ref.source_file, ref.row_no)


def test_read_source_line_exact(source_file):
    # 行号 1 起、含表头：第 2 行即数据首行
    line = read_source_line(source_file.name, 2, root=source_file.parent)
    assert line == "入科2026-03-01,第一行的原文"


def test_excerpt_matches_source(source_file):
    idx = _index(source_file)
    # excerpt 固化的是原文片段，应能在原始行内定位
    assert "入科2026-03-01" in idx.excerpt("r1", fallback=False)


def test_row_out_of_range(source_file):
    with pytest.raises(SourceIndexError) as exc:
        read_source_line(source_file.name, 999, root=source_file.parent)
    assert exc.value.code == "SOURCE_ROW_OUT_OF_RANGE"


def test_file_missing():
    with pytest.raises(SourceIndexError) as exc:
        read_source_line("不存在.csv", 1, root="/tmp")
    assert exc.value.code == "SOURCE_FILE_MISSING"


def test_fallback_when_file_missing(tmp_path):
    idx = SourceIndex(root=tmp_path)
    idx.add("r9", [BasisRef(source_file="缺失.csv", row_no=2, field="入科", excerpt="固化原文")])
    assert idx.excerpt("r9") == "固化原文"


def test_multiple_rows_share_source(source_file):
    idx = SourceIndex()
    idx.add("a", [BasisRef(source_file=source_file.name, row_no=2, field="x")])
    idx.add("b", [BasisRef(source_file=source_file.name, row_no=2, field="y")])
    assert idx.reverse(source_file.name, 2) == ["a", "b"]


def test_unknown_row_id(source_file):
    idx = _index(source_file)
    assert idx.forward("不存在") == []
