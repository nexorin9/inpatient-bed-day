"""task 6/17：只读 SQL 视图适配器的正常路径与失败路径。

用 sqlite3 建一张表 + 一个同名视图模拟 Oracle 只读视图；失败路径用
``connect_factory`` 注入抛指定异常的替身，逐条断言错误码与排查提示。
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path

import pytest

from inpatient_bed_day.adapters.base import (
    ADAPTER_ENCODING_UNKNOWN,
    ADAPTER_MISSING_COLUMN,
    ADAPTER_PERMISSION_DENIED,
    ADAPTER_TIMEOUT,
    ADAPTER_UNREACHABLE,
    ADAPTER_VIEW_MISSING,
    EMPTY_RESULT_SET,
    NO_ENCOUNTER_IN_WINDOW,
    FetchWindow,
)
from inpatient_bed_day.adapters.sql_view import EXPECTED_COLUMNS, VIEW_NAME, SqlViewAdapter
from inpatient_bed_day.ingest_xlsx import BATCH_TZ, IngestError

WINDOW = FetchWindow(date(2026, 3, 1), date(2026, 3, 5))

_SQLITE_COLS = ", ".join(f"{c} TEXT" for c in EXPECTED_COLUMNS)


def _insert(conn: sqlite3.Connection, row_no: int, event_type: str, at: str, ward: str, bed: str,
            *, remark: object = "", source_file: str = "床旁事件登记.xlsx", event_date: str = "2026-03-01",
            parse_status: str = "parsed") -> None:
    conn.execute(
        "INSERT INTO view_src VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "ENC-SQL-001", event_type, at, None, ward, bed, "admission_order",
            source_file, row_no, "occurred_at", remark, None, parse_status, event_date,
        ),
    )


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "his_view.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE view_src ({_SQLITE_COLS})")
    conn.execute(
        f"CREATE VIEW {VIEW_NAME} AS SELECT "
        + ", ".join(EXPECTED_COLUMNS)
        + " FROM view_src"
    )
    conn.execute("CREATE TABLE facts (fact_id TEXT, encounter_no TEXT)")
    _insert(conn, 2, "admit", "2026-03-01 09:00:00+08:00", "普外一区", "P01", event_date="2026-03-01")
    _insert(conn, 3, "transfer", "2026-03-03 10:00:00+08:00", "骨科二区", "O02", event_date="2026-03-03")
    _insert(conn, 4, "discharge", "2026-03-05 11:00:00+08:00", "骨科二区", "O02", event_date="2026-03-05")
    conn.commit()
    conn.close()
    return path


# --------------------------------------------------------------------------
# 正常路径
# --------------------------------------------------------------------------


def test_正常取数_参数化查询按住院号与日期窗过滤(db_path: Path) -> None:
    adapter = SqlViewAdapter(db_path, encoding="utf-8")
    events = adapter.fetch("ENC-SQL-001", WINDOW)
    assert len(events) == 3
    assert [e.event_type.value for e in events] == ["admit", "transfer", "discharge"]
    assert [e.row_no for e in events] == [2, 3, 4]
    assert [e.ward_code for e in events] == ["普外一区", "骨科二区", "骨科二区"]
    assert all(e.encounter_no == "ENC-SQL-001" for e in events)
    assert all(e.source_file == "床旁事件登记.xlsx" for e in events)
    assert events[0].occurred_at == datetime(2026, 3, 1, 9, 0, tzinfo=BATCH_TZ)
    # 审计里有指纹与列清单，支撑幂等与排查
    assert adapter.last_summary["view"] == VIEW_NAME
    assert adapter.last_summary["row_count"] == 3


def test_窗外事件不返回_日期窗收窄(db_path: Path) -> None:
    narrow = FetchWindow(date(2026, 3, 2), date(2026, 3, 4))
    events = SqlViewAdapter(db_path, encoding="utf-8").fetch("ENC-SQL-001", narrow)
    assert len(events) == 1
    assert events[0].event_type.value == "transfer"


# --------------------------------------------------------------------------
# 失败路径 1：缺列（列名探测列出期望列 / 实际列 / 缺失列）
# --------------------------------------------------------------------------


def test_缺列_探测列名并列出缺失项(tmp_path: Path) -> None:
    path = tmp_path / "missing_col.sqlite3"
    conn = sqlite3.connect(path)
    # 视图故意少了 field 与 relative_time_expr 两列
    cols = [c for c in EXPECTED_COLUMNS if c not in ("field", "relative_time_expr")]
    conn.execute(f"CREATE TABLE src ({', '.join(c + ' TEXT' for c in cols)})")
    conn.execute(f"CREATE VIEW {VIEW_NAME} AS SELECT {', '.join(cols)} FROM src")
    conn.commit()
    conn.close()
    with pytest.raises(IngestError) as exc:
        SqlViewAdapter(path, encoding="utf-8").fetch("ENC-SQL-001", None)
    assert exc.value.code == ADAPTER_MISSING_COLUMN
    assert "field" in str(exc.value) and "relative_time_expr" in str(exc.value)
    assert "期望" in str(exc.value) and "实际" in str(exc.value)


def test_缺列_查询引用不存在的列也报缺列(db_path: Path) -> None:
    """视图缺 event_date 时，带窗查询在 SQL 层就失败，仍归到缺列错误。"""
    path = db_path.parent / "no_event_date.sqlite3"
    conn = sqlite3.connect(path)
    cols = [c for c in EXPECTED_COLUMNS if c != "event_date"]
    conn.execute(f"CREATE TABLE src ({', '.join(c + ' TEXT' for c in cols)})")
    conn.execute(f"CREATE VIEW {VIEW_NAME} AS SELECT {', '.join(cols)} FROM src")
    conn.commit()
    conn.close()
    with pytest.raises(IngestError) as exc:
        SqlViewAdapter(path, encoding="utf-8").fetch("ENC-SQL-001", WINDOW)
    assert exc.value.code == ADAPTER_MISSING_COLUMN


# --------------------------------------------------------------------------
# 失败路径 2/3/4：对象不存在、无权限、连接类
# --------------------------------------------------------------------------


def test_视图不存在_ORA00942映射(tmp_path: Path) -> None:
    path = tmp_path / "no_view.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE unrelated (x TEXT)")
    conn.commit()
    conn.close()
    with pytest.raises(IngestError) as exc:
        SqlViewAdapter(path, encoding="utf-8").fetch("ENC-SQL-001", WINDOW)
    assert exc.value.code == ADAPTER_VIEW_MISSING
    assert "V_INPATIENT_BED_OCCUPANCY" in str(exc.value)


def test_无SELECT权限_ORA01031映射() -> None:
    def denied() -> sqlite3.Connection:
        raise sqlite3.OperationalError("ORA-01031: insufficient privileges")

    with pytest.raises(IngestError) as exc:
        SqlViewAdapter(connect_factory=denied, encoding="utf-8").fetch("ENC-SQL-001", WINDOW)
    assert exc.value.code == ADAPTER_PERMISSION_DENIED
    assert "SELECT" in exc.value.hint


def test_连接超时_映射超时码() -> None:
    def slow() -> sqlite3.Connection:
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(IngestError) as exc:
        SqlViewAdapter(connect_factory=slow, encoding="utf-8").fetch("ENC-SQL-001", WINDOW)
    assert exc.value.code == ADAPTER_TIMEOUT


def test_连接拒绝_映射不可达码() -> None:
    def refused() -> sqlite3.Connection:
        raise OSError("[Errno 111] Connection refused")

    with pytest.raises(IngestError) as exc:
        SqlViewAdapter(connect_factory=refused, encoding="utf-8").fetch("ENC-SQL-001", WINDOW)
    assert exc.value.code == ADAPTER_UNREACHABLE


# --------------------------------------------------------------------------
# 失败路径 5：编码
# --------------------------------------------------------------------------


def test_GBK声明编码_字节列正确解码(tmp_path: Path) -> None:
    path = tmp_path / "gbk.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE {VIEW_NAME} ({', '.join(c + ' TEXT' for c in EXPECTED_COLUMNS)})")
    raw = (
        "ENC-SQL-001", "admit", "2026-03-01 09:00:00+08:00", None,
        "骨科", "O01", "admission_order", "入科单.xlsx", 2, "occurred_at",
        "患者陆䶮诉不适".encode("gb18030"), None, "parsed", "2026-03-01",
    )
    conn.execute(f"INSERT INTO {VIEW_NAME} VALUES ({','.join('?' * len(raw))})", raw)
    conn.commit()
    conn.close()
    events = SqlViewAdapter(path, encoding="gb18030").fetch("ENC-SQL-001", WINDOW)
    assert len(events) == 1
    assert events[0].remark == "患者陆䶮诉不适"
    assert "\ufffd" not in (events[0].remark or "")


def test_编码声明缺失_拒绝乱码入库(tmp_path: Path) -> None:
    path = tmp_path / "unknown_enc.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE {VIEW_NAME} ({', '.join(c + ' TEXT' for c in EXPECTED_COLUMNS)})")
    raw = (
        "ENC-SQL-001", "admit", "2026-03-01 09:00:00+08:00", None,
        "骨科", "O01", "admission_order", "入科单.xlsx", 2, "occurred_at",
        "生僻字".encode("gb18030"), None, "parsed", "2026-03-01",
    )
    conn.execute(f"INSERT INTO {VIEW_NAME} VALUES ({','.join('?' * len(raw))})", raw)
    conn.commit()
    conn.close()
    with pytest.raises(IngestError) as exc:
        SqlViewAdapter(path, encoding=None).fetch("ENC-SQL-001", WINDOW)
    assert exc.value.code == ADAPTER_ENCODING_UNKNOWN
    assert "声明" in str(exc.value)


# --------------------------------------------------------------------------
# 失败路径 6：空结果集 vs 本批无该住院
# --------------------------------------------------------------------------


def test_空结果集与无该住院分开报(db_path: Path) -> None:
    out_window = FetchWindow(date(2026, 4, 1), date(2026, 4, 2))
    with pytest.raises(IngestError) as e1:
        SqlViewAdapter(db_path, encoding="utf-8").fetch("ENC-SQL-001", out_window)
    assert e1.value.code == EMPTY_RESULT_SET
    with pytest.raises(IngestError) as e2:
        SqlViewAdapter(db_path, encoding="utf-8").fetch("ENC-NOT-EXIST", WINDOW)
    assert e2.value.code == NO_ENCOUNTER_IN_WINDOW
    assert e1.value.code != e2.value.code


# --------------------------------------------------------------------------
# 失败不改数据 + 相对时间不臆测
# --------------------------------------------------------------------------


def test_失败路径不写事实表(db_path: Path) -> None:
    def count() -> int:
        conn = sqlite3.connect(db_path)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0])
        finally:
            conn.close()

    assert count() == 0
    for enc, window in (("ENC-NOT-EXIST", WINDOW), ("ENC-SQL-001", FetchWindow(date(2026, 4, 1), date(2026, 4, 2)))):
        with pytest.raises(IngestError):
            SqlViewAdapter(db_path, encoding="utf-8").fetch(enc, window)
    assert count() == 0


def test_相对时间表述保留原文并标未解析(tmp_path: Path) -> None:
    path = tmp_path / "relative.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE {VIEW_NAME} ({', '.join(c + ' TEXT' for c in EXPECTED_COLUMNS)})")
    raw = (
        "ENC-SQL-002", "leave_start", "3月5日下午", None,
        "骨科", "O01", "leave_registry", "护理登记.xlsx", 7, "occurred_at",
        "外出", "3月5日下午", "unparsed", "2026-03-05",
    )
    conn.execute(f"INSERT INTO {VIEW_NAME} VALUES ({','.join('?' * len(raw))})", raw)
    conn.commit()
    conn.close()
    events = SqlViewAdapter(path, encoding="utf-8").fetch("ENC-SQL-002", WINDOW)
    assert len(events) == 1
    assert events[0].occurred_at is None
    assert events[0].relative_time_expr == "3月5日下午"
    assert events[0].parse_status == "unparsed"
