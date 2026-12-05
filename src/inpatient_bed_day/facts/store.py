"""SQLite 事实库：六表 + 时间窗索引 + 按批次分区 + 迁移版本表。

科室批处理机不部署图数据库，源产品「bring your own graph DB」改写为嵌入式
SQLite：占床事实带四窗口（valid_at / invalid_at / expired_at / reference_time），
按 valid_at / invalid_at 建索引，支持「按出账时点取当时那版事实」的纯过滤。

* 一个文件一个库（默认 ``data/bedday.sqlite3``，可注入任意路径或 ``:memory:``）；
* schema 迁移按 ``schema_migrations`` 版本表顺序执行，重复 init 幂等；
* 增量并入：写事实带 batch_id，重跑同一 batch_id 先清该批再写，历史批次不动。
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from ..models import Fact

__all__ = [
    "SCHEMA_VERSION",
    "TABLES",
    "FactStore",
    "connect",
    "default_db_path",
]


SCHEMA_VERSION = 1

#: 六张业务表 + 迁移表 + 口径配置事实表
TABLES: tuple[str, ...] = (
    "episodes",
    "facts",
    "basis_refs",
    "adjudications",
    "submissions",
    "run_audit",
    "schema_migrations",
    "policy_facts",
)


def default_db_path() -> Path:
    return Path.cwd() / "data" / "bedday.sqlite3"


def connect(db_path: str | Path = ":memory:") -> sqlite3.Connection:
    """打开连接并启用外键与行工厂。``db_path`` 可为 ``:memory:``。"""
    path = str(db_path)
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


class FactStore:
    """事实库门面：迁移、写入、按时点检索、批次重放。"""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        self.conn = connect(db_path)
        self.migrate()

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """事务上下文：异常回滚，正常提交。"""
        try:
            yield self.conn
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def migrate(self) -> None:
        """按版本顺序建表；已到最新版本则幂等返回。"""
        conn = self.conn
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        current = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()["v"]
        current = current or 0
        if current >= SCHEMA_VERSION:
            return
        with self.transaction() as tx:
            if current < 1:
                self._migrate_v1(tx)
            tx.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (SCHEMA_VERSION, datetime.now().isoformat()),
            )

    @staticmethod
    def _migrate_v1(tx: sqlite3.Connection) -> None:
        # 摄入底稿：一行原始材料（单据行）→ 一个 episode
        tx.execute(
            "CREATE TABLE IF NOT EXISTS episodes ("
            "episode_id TEXT PRIMARY KEY,"
            "batch_id TEXT NOT NULL,"
            "source_file TEXT NOT NULL,"
            "row_no INTEGER NOT NULL,"
            "field TEXT NOT NULL,"
            "raw_excerpt TEXT NOT NULL DEFAULT '',"
            "sha256 TEXT NOT NULL DEFAULT '')"
        )
        tx.execute("CREATE INDEX IF NOT EXISTS idx_episodes_batch ON episodes(batch_id)")

        # 占床事实：四时间窗口 + 出处 + 批次
        tx.execute(
            "CREATE TABLE IF NOT EXISTS facts ("
            "fact_id TEXT PRIMARY KEY,"
            "encounter_no TEXT NOT NULL,"
            "event_type TEXT NOT NULL,"
            "valid_at TEXT NOT NULL,"
            "invalid_at TEXT,"
            "expired_at TEXT,"
            "reference_time TEXT,"
            "ward_code TEXT,"
            "bed_no TEXT,"
            "source_kind TEXT NOT NULL,"
            "source_file TEXT NOT NULL,"
            "row_no INTEGER NOT NULL,"
            "field TEXT NOT NULL,"
            "unclosed INTEGER NOT NULL DEFAULT 0,"
            "batch_id TEXT NOT NULL)"
        )
        # 时间窗索引：按出账时点纯过滤 valid_at ≤ on < invalid_at
        tx.execute("CREATE INDEX IF NOT EXISTS idx_facts_window ON facts(valid_at, invalid_at)")
        tx.execute("CREATE INDEX IF NOT EXISTS idx_facts_encounter ON facts(encounter_no)")
        tx.execute("CREATE INDEX IF NOT EXISTS idx_facts_batch ON facts(batch_id)")
        tx.execute("CREATE INDEX IF NOT EXISTS idx_facts_expired ON facts(expired_at)")

        # 判定依据出处：判定 → 单据行 → 原始文件行
        tx.execute(
            "CREATE TABLE IF NOT EXISTS basis_refs ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "row_id TEXT NOT NULL,"
            "source_file TEXT NOT NULL,"
            "row_no INTEGER NOT NULL,"
            "field TEXT NOT NULL,"
            "excerpt TEXT NOT NULL DEFAULT '')"
        )
        tx.execute("CREATE INDEX IF NOT EXISTS idx_basis_row ON basis_refs(row_id)")

        # 裁定与签署
        tx.execute(
            "CREATE TABLE IF NOT EXISTS adjudications ("
            "row_id TEXT NOT NULL,"
            "batch_id TEXT NOT NULL,"
            "adjudicator TEXT NOT NULL DEFAULT '',"
            "conclusion TEXT NOT NULL DEFAULT '',"
            "note TEXT NOT NULL DEFAULT '',"
            "signer TEXT NOT NULL DEFAULT '',"
            "signed INTEGER NOT NULL DEFAULT 0,"
            "state TEXT NOT NULL DEFAULT 'detected',"
            "changed_at TEXT NOT NULL,"
            "PRIMARY KEY(row_id, batch_id))"
        )
        tx.execute("CREATE INDEX IF NOT EXISTS idx_adj_batch ON adjudications(batch_id)")

        # 幂等提交回执
        tx.execute(
            "CREATE TABLE IF NOT EXISTS submissions ("
            "idempotency_key TEXT PRIMARY KEY,"
            "correction_no TEXT NOT NULL,"
            "row_id TEXT NOT NULL,"
            "batch_id TEXT NOT NULL,"
            "status TEXT NOT NULL,"
            "accepted_days TEXT,"
            "reason TEXT NOT NULL DEFAULT '',"
            "submitted_at TEXT NOT NULL)"
        )
        tx.execute("CREATE INDEX IF NOT EXISTS idx_sub_batch ON submissions(batch_id)")

        # 运行审计
        tx.execute(
            "CREATE TABLE IF NOT EXISTS run_audit ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "batch_id TEXT NOT NULL,"
            "event TEXT NOT NULL,"
            "payload TEXT NOT NULL,"
            "logged_at TEXT NOT NULL)"
        )
        tx.execute("CREATE INDEX IF NOT EXISTS idx_audit_batch ON run_audit(batch_id)")

        # 口径配置事实（版本化 T-1…T-4）
        tx.execute(
            "CREATE TABLE IF NOT EXISTS policy_facts ("
            "policy_key TEXT NOT NULL,"
            "version TEXT NOT NULL,"
            "policy_value TEXT NOT NULL,"
            "description TEXT NOT NULL DEFAULT '',"
            "PRIMARY KEY(policy_key, version))"
        )

    # --- 事实写入 / 检索 ---------------------------------------------------

    def upsert_facts(self, facts: list[Fact]) -> int:
        """写入事实；同 fact_id 覆盖（幂等）。返回写入条数。"""
        with self.transaction() as tx:
            for fact in facts:
                tx.execute(
                    "INSERT OR REPLACE INTO facts("
                    "fact_id, encounter_no, event_type, valid_at, invalid_at, expired_at,"
                    "reference_time, ward_code, bed_no, source_kind, source_file, row_no,"
                    "field, unclosed, batch_id) VALUES ("
                    ":fact_id, :encounter_no, :event_type, :valid_at, :invalid_at, :expired_at,"
                    ":reference_time, :ward_code, :bed_no, :source_kind, :source_file, :row_no,"
                    ":field, :unclosed, :batch_id)",
                    {
                        "fact_id": fact.fact_id,
                        "encounter_no": fact.encounter_no,
                        "event_type": fact.event_type.value,
                        "valid_at": fact.valid_at.isoformat(),
                        "invalid_at": fact.invalid_at.isoformat() if fact.invalid_at else None,
                        "expired_at": fact.expired_at.isoformat() if fact.expired_at else None,
                        "reference_time": fact.reference_time.isoformat() if fact.reference_time else None,
                        "ward_code": fact.ward_code,
                        "bed_no": fact.bed_no,
                        "source_kind": fact.source_kind.value,
                        "source_file": fact.source_file,
                        "row_no": fact.row_no,
                        "field": fact.field,
                        "unclosed": int(fact.unclosed),
                        "batch_id": fact.batch_id,
                    },
                )
        return len(facts)

    def query_facts(self, encounter_no: str, on: datetime) -> list[Fact]:
        """按时点检索：``valid_at ≤ on`` 且（``invalid_at`` 为空或 ``on < invalid_at``）
        且未被 ``expired_at`` 失效。纯 SQL 过滤，不经模型。
        """
        iso = on.isoformat()
        rows = self.conn.execute(
            "SELECT * FROM facts WHERE encounter_no = ? AND valid_at <= ? "
            "AND (invalid_at IS NULL OR invalid_at > ?) "
            "AND (expired_at IS NULL OR expired_at > ?) "
            "ORDER BY valid_at, row_no",
            (encounter_no, iso, iso, iso),
        ).fetchall()
        return [self._row_to_fact(row) for row in rows]

    @staticmethod
    def _row_to_fact(row: sqlite3.Row) -> Fact:
        return Fact(
            fact_id=row["fact_id"],
            encounter_no=row["encounter_no"],
            event_type=row["event_type"],
            valid_at=datetime.fromisoformat(row["valid_at"]),
            invalid_at=datetime.fromisoformat(row["invalid_at"]) if row["invalid_at"] else None,
            expired_at=datetime.fromisoformat(row["expired_at"]) if row["expired_at"] else None,
            reference_time=datetime.fromisoformat(row["reference_time"]) if row["reference_time"] else None,
            ward_code=row["ward_code"],
            bed_no=row["bed_no"],
            source_kind=row["source_kind"],
            source_file=row["source_file"],
            row_no=row["row_no"],
            field=row["field"],
            unclosed=bool(row["unclosed"]),
            batch_id=row["batch_id"],
        )

    def facts_for_batch(self, batch_id: str) -> list[Fact]:
        rows = self.conn.execute(
            "SELECT * FROM facts WHERE batch_id = ? ORDER BY valid_at, row_no", (batch_id,)
        ).fetchall()
        return [self._row_to_fact(row) for row in rows]

    def clear_batch(self, batch_id: str) -> None:
        """清某批事实（重跑幂等用）；历史批次不受影响。"""
        with self.transaction() as tx:
            tx.execute("DELETE FROM facts WHERE batch_id = ?", (batch_id,))

    def write_policy_facts(self, facts: list[dict]) -> None:
        with self.transaction() as tx:
            for item in facts:
                tx.execute(
                    "INSERT OR REPLACE INTO policy_facts(policy_key, version, policy_value, description) "
                    "VALUES (:policy_key, :version, :policy_value, :description)",
                    item,
                )

    def log_audit(self, batch_id: str, event: str, payload: dict) -> None:
        with self.transaction() as tx:
            tx.execute(
                "INSERT INTO run_audit(batch_id, event, payload, logged_at) VALUES (?, ?, ?, ?)",
                (batch_id, event, json.dumps(payload, ensure_ascii=False), datetime.now().isoformat()),
            )
