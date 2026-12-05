"""task 4：SQLite 事实库 schema、迁移、索引、按批次分区测试。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from inpatient_bed_day.config import ConventionConfig
from inpatient_bed_day.facts.store import SCHEMA_VERSION, TABLES, FactStore, connect
from inpatient_bed_day.models import EventType, Fact, SourceKind

TZ = timezone(timedelta(hours=8))


def _fact(fid, enc="ENC-1", batch="b1", valid_day=1, expired=None):
    return Fact(
        fact_id=fid, encounter_no=enc, event_type=EventType.ADMIT,
        valid_at=datetime(2026, 3, valid_day, 10, tzinfo=TZ),
        invalid_at=datetime(2026, 3, valid_day + 3, 10, tzinfo=TZ),
        expired_at=expired, source_kind=SourceKind.HIS_EVENT,
        source_file="x.xlsx", row_no=3, field="入科", batch_id=batch,
    )


def test_six_tables_created():
    store = FactStore()
    names = {row[0] for row in store.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert set(TABLES).issubset(names)
    store.close()


def test_time_window_index_created():
    store = FactStore()
    indexes = {row[0] for row in store.conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_facts_window" in indexes
    store.close()


def test_migration_idempotent():
    store = FactStore()
    ver = store.conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    assert ver == SCHEMA_VERSION
    store.migrate()  # 幂等
    cnt = store.conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
    assert cnt == 1
    store.close()


def test_upsert_and_query():
    store = FactStore()
    store.upsert_facts([_fact("f1")])
    got = store.query_facts("ENC-1", datetime(2026, 3, 2, tzinfo=TZ))
    assert len(got) == 1 and got[0].fact_id == "f1"
    store.close()


def test_query_before_valid():
    store = FactStore()
    store.upsert_facts([_fact("f1", valid_day=5)])
    got = store.query_facts("ENC-1", datetime(2026, 3, 2, tzinfo=TZ))
    assert got == []
    store.close()


def test_clear_batch_preserves_history():
    store = FactStore()
    store.upsert_facts([_fact("f1", batch="b1"), _fact("f2", batch="b2")])
    store.clear_batch("b1")
    assert len(store.facts_for_batch("b1")) == 0
    assert len(store.facts_for_batch("b2")) == 1
    store.close()


def test_policy_facts_roundtrip():
    store = FactStore()
    facts = ConventionConfig().as_facts()
    store.write_policy_facts(facts)
    rows = store.conn.execute("SELECT * FROM policy_facts").fetchall()
    assert len(rows) == 4
    assert all(r["policy_value"] == "unconfirmed" for r in rows)
    store.close()


def test_audit_log():
    store = FactStore()
    store.log_audit("b1", "批次开始", {"口径版本": "r1"})
    rows = store.conn.execute("SELECT * FROM run_audit WHERE batch_id='b1'").fetchall()
    assert len(rows) == 1 and "口径版本" in rows[0]["payload"]
    store.close()


def test_connect_memory():
    conn = connect(":memory:")
    assert conn.execute("SELECT 1").fetchone()[0] == 1
    conn.close()
