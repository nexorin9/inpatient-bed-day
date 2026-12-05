"""形态①：HIS Oracle 只读视图 → OccupancyEvent（task 6/17）。

院内真实形态是 ``V_INPATIENT_BED_OCCUPANCY`` 只读视图；本模块用标准库
``sqlite3`` 模拟视图行为（**参数化查询 + cursor.description 列名探测 +
错误码映射**），不真的连 Oracle，也不写任何事实表。

失败路径（逐条有测试）：
* 视图改名 / 对象不存在 → ADAPTER_VIEW_MISSING（ORA-00942）
* 只读账号无 SELECT 权限 → ADAPTER_PERMISSION_DENIED（ORA-01031）
* 连接超时 / 库锁 → ADAPTER_TIMEOUT；连接拒绝 → ADAPTER_UNREACHABLE
* 视图缺列 → ADAPTER_MISSING_COLUMN（列出期望列 / 实际列 / 缺失列）
* 库编码非 UTF-8 → 按声明编码解码；声明缺失 → ADAPTER_ENCODING_UNKNOWN
* 空结果集 EMPTY_RESULT_SET 与本批无该住院 NO_ENCOUNTER_IN_WINDOW 分开报
"""

from __future__ import annotations

import os
import sqlite3
from datetime import date
from typing import Callable

from ..ingest_xlsx import IngestError
from ..models import OccupancyEvent
from .base import (
    ADAPTER_ENCODING_UNKNOWN,
    ADAPTER_MISSING_COLUMN,
    ADAPTER_PERMISSION_DENIED,
    ADAPTER_TIMEOUT,
    ADAPTER_UNREACHABLE,
    ADAPTER_VIEW_MISSING,
    EMPTY_RESULT_SET,
    NO_ENCOUNTER_IN_WINDOW,
    BaseAdapter,
    FetchWindow,
    coerce_datetime,
    coerce_event_type,
    coerce_source_kind,
)

VIEW_NAME = "V_INPATIENT_BED_OCCUPANCY"

#: 期望列清单：列名探测据此逐列比对，缺任何一列立即报错，不静默少数据。
EXPECTED_COLUMNS: tuple[str, ...] = (
    "encounter_no",
    "event_type",
    "occurred_at",
    "occurred_at_end",
    "ward_code",
    "bed_no",
    "source_kind",
    "source_file",
    "row_no",
    "field",
    "remark",
    "relative_time_expr",
    "parse_status",
    "event_date",
)


def map_db_error(exc: Exception, phase: str = "query") -> IngestError:
    """把底层驱动异常映射为现场可读错误码。

    Oracle 真实错误号与 sqlite 模拟错误都按同一组模式识别，测试用
    ``ORA-00942`` 一类消息或 ``no such table`` 触发同一映射。
    """
    text = str(exc)
    upper = text.upper()
    lower = text.lower()
    hint_by_code = {
        ADAPTER_VIEW_MISSING: "确认视图名 V_INPATIENT_BED_OCCUPANCY 是否被改名，或只读账号是否有该 schema 的可见性",
        ADAPTER_PERMISSION_DENIED: "给只读账号授予该视图的 SELECT 权限后重跑",
        ADAPTER_TIMEOUT: "检查网络与数据库负载；可调大连接超时后重跑，超时本批不判差异",
        ADAPTER_UNREACHABLE: "检查 HIS_DB_PATH / 监听地址与网络连通性",
    }
    if "ORA-00942" in upper or "no such table" in lower or "no such view" in lower:
        code = ADAPTER_VIEW_MISSING
    elif (
        "ORA-01031" in upper
        or "insufficient privileges" in lower
        or "not authorized" in lower
        or "permission denied" in lower
        or "readonly" in lower
    ):
        code = ADAPTER_PERMISSION_DENIED
    elif (
        "ORA-12170" in upper
        or "ORA-01013" in upper
        or "timed out" in lower
        or "timeout" in lower
        or "database is locked" in lower
    ):
        code = ADAPTER_TIMEOUT
    elif (
        "ORA-12541" in upper
        or "connection refused" in lower
        or "unable to open database file" in lower
        or "no such file or directory" in lower
    ):
        code = ADAPTER_UNREACHABLE
    else:
        code = ADAPTER_UNREACHABLE if phase == "connect" else ADAPTER_VIEW_MISSING
    return IngestError(code, f"SQL 视图取数失败（{phase}）：{text}", hint_by_code[code])


class SqlViewAdapter(BaseAdapter):
    """只读 SQL 视图适配器。``connect_factory`` 可注入替身做失败路径测试。"""

    name = "sql_view"

    def __init__(
        self,
        db_path: str | os.PathLike[str] | None = None,
        *,
        encoding: str | None = None,
        connect_factory: Callable[[], sqlite3.Connection] | None = None,
        view_name: str = VIEW_NAME,
        timeout: float = 5.0,
    ) -> None:
        super().__init__()
        self.db_path = str(db_path) if db_path is not None else os.environ.get("HIS_DB_PATH")
        # 编码声明来自配置/环境变量；未声明且遇到非 UTF-8 字节一律报编码未知。
        self.encoding = encoding if encoding is not None else (os.environ.get("HIS_DB_ENCODING") or None)
        self.connect_factory = connect_factory
        self.view_name = view_name
        self.timeout = timeout

    # ------------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        if self.connect_factory is not None:
            try:
                return self.connect_factory()
            except IngestError:
                raise
            except Exception as exc:
                raise map_db_error(exc, "connect") from exc
        if not self.db_path:
            raise IngestError(
                ADAPTER_UNREACHABLE,
                "未配置 HIS_DB_PATH（SQL 视图取数地址）",
                "设置 HIS_DB_PATH 或在构造 SqlViewAdapter 时传 db_path",
            )
        try:
            return sqlite3.connect(self.db_path, timeout=self.timeout)
        except Exception as exc:
            raise map_db_error(exc, "connect") from exc

    def _decode_text(self, value: object, column: str) -> str:
        """BLOB 列按声明编码解码，不把乱码写进事实。"""
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, (bytes, bytearray)):
            raw = bytes(value)
            encoding = self.encoding
            if not encoding:
                raise IngestError(
                    ADAPTER_ENCODING_UNKNOWN,
                    f"视图列 {column} 返回字节串，但库编码声明缺失（无法安全解码）",
                    "在 HIS_DB_ENCODING 声明库编码（如 gbk / gb18030 / utf-8）后重跑",
                )
            try:
                text = raw.decode(encoding)
            except LookupError as exc:
                raise IngestError(
                    ADAPTER_ENCODING_UNKNOWN,
                    f"视图列 {column} 声明了未知编码 {encoding!r}",
                    "HIS_DB_ENCODING 只能取 utf-8 / gbk / gb18030 等有效编码名",
                ) from exc
            except UnicodeDecodeError as exc:
                raise IngestError(
                    ADAPTER_ENCODING_UNKNOWN,
                    f"视图列 {column} 按声明编码 {encoding} 解码失败：{exc}",
                    "核对 HIS_DB_ENCODING 与库实际编码",
                ) from exc
            if "\ufffd" in text:
                raise IngestError(
                    ADAPTER_ENCODING_UNKNOWN,
                    f"视图列 {column} 按 {encoding} 解码出现替换字符 U+FFFD，拒绝乱码入库",
                    "核对 HIS_DB_ENCODING 与库实际编码",
                )
            return text
        return str(value)

    @staticmethod
    def _as_int(value: object) -> int:
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            return 0

    # ------------------------------------------------------------------
    def fetch(
        self, encounter_no: str, window: FetchWindow | tuple[date, date] | None
    ) -> list[OccupancyEvent]:
        window = FetchWindow.coerce(window)
        enc = str(encounter_no or "").strip()
        if not enc:
            # 住院号是唯一实体锚：缺失即拒绝合并，不按姓名匹配。
            raise IngestError(
                "ADAPTER_REJECT_ENCOUNTER",
                "住院号 encounter_no 为空，按实体锚规则拒绝合并",
                "请取数方补齐住院号后重跑",
            )
        conn = self._connect()
        try:
            cur = conn.cursor()
            if window is None:
                sql = f"SELECT * FROM {self.view_name} WHERE encounter_no = ?"
                params: tuple[str, ...] = (enc,)
            else:
                sql = (
                    f"SELECT * FROM {self.view_name} "
                    "WHERE encounter_no = ? AND event_date BETWEEN ? AND ?"
                )
                params = (enc, *window.as_params)
            try:
                cur.execute(sql, params)
            except IngestError:
                raise
            except Exception as exc:
                if "no such column" in str(exc).lower():
                    raise IngestError(
                        ADAPTER_MISSING_COLUMN,
                        f"视图 {self.view_name} 查询引用了不存在的列：{exc}；"
                        f"期望列 {list(EXPECTED_COLUMNS)}",
                        "确认视图列名与列数是否被改动",
                    ) from exc
                raise map_db_error(exc, "query") from exc

            columns = tuple(d[0] for d in (cur.description or ()))
            missing = [name for name in EXPECTED_COLUMNS if name not in columns]
            if missing:
                raise IngestError(
                    ADAPTER_MISSING_COLUMN,
                    f"视图 {self.view_name} 缺列：期望 {list(EXPECTED_COLUMNS)}；"
                    f"实际 {list(columns)}；缺失 {missing}",
                    "确认视图是否被改名/删列；缺失项：" + ", ".join(missing),
                )

            raw_rows = [dict(zip(columns, row)) for row in cur.fetchall()]
            if not raw_rows:
                # 空结果集与「本批无该住院」必须分开报，不得合并成同一个空返回。
                try:
                    probe = conn.cursor()
                    probe.execute(
                        f"SELECT 1 FROM {self.view_name} WHERE encounter_no = ? LIMIT 1", (enc,)
                    )
                    exists = probe.fetchone() is not None
                except IngestError:
                    raise
                except Exception as exc:
                    raise map_db_error(exc, "probe") from exc
                if exists:
                    raise IngestError(
                        EMPTY_RESULT_SET,
                        f"住院 {enc} 在视图中存在，但日期窗 {window.as_params if window else 'ALL'} 内无事件",
                        "放宽取数窗或确认本次出账日；空结果不代表无差异",
                    )
                raise IngestError(
                    NO_ENCOUNTER_IN_WINDOW,
                    f"视图 {self.view_name} 中查无住院 {enc}（不限日期窗）",
                    "确认住院号是否正确、是否已同步到只读视图",
                )

            events: list[OccupancyEvent] = []
            for idx, raw in enumerate(raw_rows, start=1):
                row_no = self._as_int(raw.get("row_no")) or idx
                event_type = coerce_event_type(raw.get("event_type"))
                if event_type is None:
                    raise IngestError(
                        "ADAPTER_BAD_ROW",
                        f"视图 {self.view_name} 第 {row_no} 行事件类型「{raw.get('event_type')}」无法识别",
                        "核对视图 event_type 字段口径",
                    )
                enc_value = self._decode_text(raw.get("encounter_no"), "encounter_no").strip()
                if not enc_value:
                    raise IngestError(
                        "ADAPTER_REJECT_ENCOUNTER",
                        f"视图第 {row_no} 行住院号为空，拒绝合并",
                        "补齐住院号后重跑",
                    )
                at, rel, note = coerce_datetime(raw.get("occurred_at"))
                end_at, end_rel, _ = coerce_datetime(raw.get("occurred_at_end"))
                declared = self._decode_text(raw.get("parse_status"), "parse_status")
                parse_status = "parsed" if at is not None and declared != "unparsed" else "unparsed"
                events.append(
                    OccupancyEvent(
                        encounter_no=enc_value,
                        event_type=event_type,
                        occurred_at=at,
                        occurred_at_end=end_at,
                        ward_code=self._decode_text(raw.get("ward_code"), "ward_code") or None,
                        bed_no=self._decode_text(raw.get("bed_no"), "bed_no") or None,
                        source_kind=coerce_source_kind(raw.get("source_kind")),
                        source_file=self._decode_text(raw.get("source_file"), "source_file") or self.view_name,
                        row_no=row_no,
                        field=self._decode_text(raw.get("field"), "field") or "occurred_at",
                        remark=self._decode_text(raw.get("remark"), "remark") or None,
                        relative_time_expr=rel or end_rel or None,
                        parse_status=parse_status,
                        parse_note=None if parse_status == "parsed" else (note or "相对时间表述，无锚点待解析"),
                    )
                )

            self.last_summary = {
                "adapter": self.name,
                "view": self.view_name,
                "encounter_no": enc,
                "window": window.as_params if window else None,
                "fingerprint": self.fingerprint(enc, window),
                "row_count": len(events),
                "columns": list(columns),
                "status": "COMPLETE_SUCCESS",
            }
            return events
        except IngestError:
            raise
        except Exception as exc:
            raise map_db_error(exc, "query") from exc
        finally:
            try:
                conn.close()
            except Exception:
                pass


__all__ = ["EXPECTED_COLUMNS", "VIEW_NAME", "SqlViewAdapter", "map_db_error"]
