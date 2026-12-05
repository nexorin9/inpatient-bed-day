"""取数适配层：三种院内形态产出同一个 ``OccupancyEvent`` 内部结构。

* ``base``      统一契约 fetch(encounter_no, window) + 错误码 + 工具；
* ``sql_view``  只读 SQL 视图（sqlite3 模拟 Oracle 视图行为）；
* ``file_drop`` 文件投递（护理登记 xlsx/csv）；
* ``his_api``   HIS 开放接口（httpx 真实协议 + MockTransport 替身）；
* ``merge``     多来源归并去重与来源一致性断言。
"""

from .base import BaseAdapter, FetchWindow, IngestError
from .file_drop import FileDropAdapter, FileDropReport
from .his_api import HisApiAdapter
from .merge import MergeResult, assert_sources_consistent, merge_events
from .sql_view import SqlViewAdapter

__all__ = [
    "BaseAdapter",
    "FetchWindow",
    "FileDropAdapter",
    "FileDropReport",
    "HisApiAdapter",
    "IngestError",
    "MergeResult",
    "SqlViewAdapter",
    "assert_sources_consistent",
    "merge_events",
]
