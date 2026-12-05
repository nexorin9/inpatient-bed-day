"""task 7/20：三形态 conformance —— 同一份样例走三条取数路逐字段相等。

tests/samples/conformance/ 下三份同源样例（SQL 视图行集 / xlsx 投递表 /
接口 JSON）描述同一组住院事件；三条路产出 OccupancyEvent 按
(encounter_no, event_type, occurred_at) 对齐后逐字段相等，出处指向同一原始行。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import date
from pathlib import Path

import httpx
import pytest

from inpatient_bed_day.adapters.base import (
    ADAPTER_SOURCE_CONFLICT,
    FetchWindow,
    event_fingerprint,
    sort_events,
)
from inpatient_bed_day.adapters.file_drop import FileDropAdapter
from inpatient_bed_day.adapters.his_api import HisApiAdapter
from inpatient_bed_day.adapters.merge import assert_sources_consistent, merge_events
from inpatient_bed_day.adapters.sql_view import EXPECTED_COLUMNS, VIEW_NAME, SqlViewAdapter
from inpatient_bed_day.ingest_xlsx import IngestError
from inpatient_bed_day.models import OccupancyEvent

SAMPLE_DIR = Path(__file__).parent / "samples" / "conformance"
SQL_JSON = SAMPLE_DIR / "sql_view_rows.json"
API_JSON = SAMPLE_DIR / "api_response.json"
XLSX = SAMPLE_DIR / "床旁事件登记.xlsx"
ENCOUNTER = "ENC-CONF-001"
WINDOW = FetchWindow(date(2026, 3, 1), date(2026, 3, 5))


def _build_view_db(tmp_path: Path) -> Path:
    path = tmp_path / "view.sqlite3"
    rows = json.loads(SQL_JSON.read_text(encoding="utf-8"))
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE src ({', '.join(c + ' TEXT' for c in EXPECTED_COLUMNS)})")
    conn.execute(
        f"CREATE VIEW {VIEW_NAME} AS SELECT {', '.join(EXPECTED_COLUMNS)} FROM src"
    )
    for row in rows:
        values = tuple(str(row[c]) if row[c] is not None else None for c in EXPECTED_COLUMNS)
        conn.execute(
            f"INSERT INTO src VALUES ({','.join('?' * len(EXPECTED_COLUMNS))})", values
        )
    conn.commit()
    conn.close()
    return path


def _via_sql(tmp_path: Path) -> list[OccupancyEvent]:
    return SqlViewAdapter(_build_view_db(tmp_path), encoding="utf-8").fetch(ENCOUNTER, WINDOW)


def _via_file(tmp_path: Path) -> list[OccupancyEvent]:
    inbox_day = tmp_path / "bed-inbox" / "2026-03-01"
    inbox_day.mkdir(parents=True, exist_ok=True)
    shutil.copy(XLSX, inbox_day / XLSX.name)
    return FileDropAdapter(inbox_day.parent).fetch(ENCOUNTER, WINDOW)


def _via_api() -> list[OccupancyEvent]:
    payload = json.loads(API_JSON.read_text(encoding="utf-8"))

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer conformance-token"
        return httpx.Response(200, json=payload)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = HisApiAdapter(
        "https://his.invalid.local", "conformance-token", client=client
    )
    return adapter.fetch(ENCOUNTER, WINDOW)


def _dump(events: list[OccupancyEvent]) -> list[dict]:
    return [e.model_dump(mode="json") for e in sort_events(events)]


def test_三形态条数相等且逐字段相等(tmp_path: Path) -> None:
    sql_events = _via_sql(tmp_path)
    file_events = _via_file(tmp_path)
    api_events = _via_api()
    assert len(sql_events) == len(file_events) == len(api_events) == 4
    assert _dump(sql_events) == _dump(file_events) == _dump(api_events)


def test_三形态逐字段指纹相等且出处指向同一原始行(tmp_path: Path) -> None:
    sql_events = _via_sql(tmp_path)
    file_events = _via_file(tmp_path)
    api_events = _via_api()
    check = assert_sources_consistent(
        sql_events, file_events, api_events, labels=("sql_view", "file_drop", "his_api")
    )
    assert check["count"] == 4
    assert check["fingerprints"] == {event_fingerprint(e) for e in sql_events}
    for group in (sql_events, file_events, api_events):
        assert {e.source_file for e in group} == {XLSX.name}
        assert [e.row_no for e in sort_events(group)] == [2, 3, 4, 5]
        assert {e.field for e in group} == {"occurred_at"}


def test_三形态归并后出处全部保留(tmp_path: Path) -> None:
    result = merge_events(
        [
            ("his_event", _via_sql(tmp_path)),
            ("leave_registry", _via_file(tmp_path)),
            ("fee_detail", _via_api()),
        ]
    )
    assert len(result.events) == 4
    assert result.summary["duplicate_groups"] == 4
    assert result.summary["conflict_groups"] == 0
    for group in result.duplicates:
        assert len(group["provenance"]) == 3
        assert {p["source_file"] for p in group["provenance"]} == {XLSX.name}
        assert len({p["row_no"] for p in group["provenance"]}) == 1


def test_来源不一致时报错而不是取并集(tmp_path: Path) -> None:
    sql_events = _via_sql(tmp_path)
    file_events = _via_file(tmp_path)
    api_events = _via_api()
    mutated = [e.model_copy(deep=True) for e in file_events]
    mutated[0].ward_code = "仅见于护理登记的病区码"
    with pytest.raises(IngestError) as exc:
        assert_sources_consistent(
            sql_events, mutated, api_events, labels=("sql_view", "file_drop", "his_api")
        )
    assert exc.value.code == ADAPTER_SOURCE_CONFLICT
    assert "来源不一致" in str(exc.value)
