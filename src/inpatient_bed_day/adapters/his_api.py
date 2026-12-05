"""形态③：HIS 开放接口 → OccupancyEvent（task 7/19）。

真实协议：``GET {HIS_BASE_URL}/api/v1/inpatient-encounters/{encounter_no}/bed-occupancy
?from=&to=&cursor=&limit=``，``Authorization: Bearer $HIS_API_TOKEN``，按
``next_cursor`` 逐页推进。httpx 负责真实出站；测试用 ``httpx.MockTransport``
替身（替身只在 tests 数据层，不是最终对接方式）。

失败路径：401 凭据失效 / 403 越权 / 超时 / 连接不可达 / 回执错误码 /
部分成功（已取页保留但标 PARTIAL_SUCCESS，不得当完整数据）。
"""

from __future__ import annotations

from datetime import date
from urllib.parse import quote

import httpx

from ..config import ConfigError, get_credential
from ..ingest_xlsx import IngestError
from ..models import OccupancyEvent
from .base import (
    ADAPTER_AUTH_EXPIRED,
    ADAPTER_FORBIDDEN,
    ADAPTER_PARTIAL_SUCCESS,
    ADAPTER_RECEIPT_ERROR,
    ADAPTER_TIMEOUT,
    ADAPTER_UNREACHABLE,
    COMPLETE_SUCCESS,
    PARTIAL_SUCCESS,
    BaseAdapter,
    FetchWindow,
    coerce_datetime,
    coerce_event_type,
    coerce_source_kind,
)


class HisApiAdapter(BaseAdapter):
    """HIS 床位事件流读取器。凭据缺省从环境变量读取（config.get_credential）。"""

    name = "his_api"

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        client: httpx.Client | None = None,
        max_pages: int = 20,
        page_size: int = 100,
        timeout: float = 10.0,
        environ: dict[str, str] | None = None,
    ) -> None:
        super().__init__()
        self.base_url = base_url
        self.token = token
        self._client = client
        self._owns_client = client is None
        self.max_pages = max_pages
        self.page_size = page_size
        self.timeout = timeout
        self.environ = environ
        self._cache: dict[str, list[OccupancyEvent]] = {}
        self.last_page_audit: list[dict] = []

    # ------------------------------------------------------------------
    def _credential(self, value: str | None, name: str) -> str:
        if value is not None:
            return value
        try:
            return get_credential(name, environ=self.environ)
        except ConfigError as exc:
            raise IngestError(exc.code, str(exc), exc.hint) from exc

    def _client_instance(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        return httpx.Client(timeout=self.timeout)

    def _url(self, encounter_no: str) -> str:
        base = self.base_url.rstrip("/")
        return f"{base}/api/v1/inpatient-encounters/{quote(encounter_no, safe='')}/bed-occupancy"

    @staticmethod
    def _row_to_event(row: dict, page: int) -> OccupancyEvent:
        event_type = coerce_event_type(row.get("event_type"))
        if event_type is None:
            raise IngestError(
                "ADAPTER_RECEIPT_ERROR",
                f"接口第 {page} 页返回无法识别的事件类型 {row.get('event_type')!r}",
                "核对接口 event_type 取值域（admit/transfer/bed_change/leave_start/leave_return/discharge/borrow_bed）",
            )
        enc = str(row.get("encounter_no") or "").strip()
        if not enc:
            raise IngestError(
                "ADAPTER_REJECT_ENCOUNTER",
                f"接口第 {page} 页有事件住院号为空，拒绝合并",
                "请取数方补齐住院号后重跑",
            )
        at, rel, note = coerce_datetime(row.get("occurred_at"))
        end_at, end_rel, _ = coerce_datetime(row.get("occurred_at_end"))
        declared = str(row.get("parse_status") or "")
        parse_status = "parsed" if at is not None and declared != "unparsed" else "unparsed"
        return OccupancyEvent(
            encounter_no=enc,
            event_type=event_type,
            occurred_at=at,
            occurred_at_end=end_at,
            ward_code=row.get("ward_code") or None,
            bed_no=row.get("bed_no") or None,
            source_kind=coerce_source_kind(row.get("source_kind")),
            source_file=str(row.get("source_file") or "HIS 事件流"),
            row_no=int(row.get("row_no") or 0),
            field=str(row.get("field") or "occurred_at"),
            remark=row.get("remark") or None,
            relative_time_expr=rel or end_rel or None,
            parse_status=parse_status,
            parse_note=None if parse_status == "parsed" else (note or "相对时间表述，无锚点待解析"),
        )

    # ------------------------------------------------------------------
    def fetch(
        self, encounter_no: str, window: FetchWindow | tuple[date, date] | None
    ) -> list[OccupancyEvent]:
        window = FetchWindow.coerce(window)
        enc = str(encounter_no or "").strip()
        if not enc:
            raise IngestError(
                "ADAPTER_REJECT_ENCOUNTER",
                "住院号 encounter_no 为空，按实体锚规则拒绝合并",
                "请取数方补齐住院号后重跑",
            )
        base_url = self._credential(self.base_url, "HIS_API_BASE_URL")
        token = self._credential(self.token, "HIS_API_TOKEN")
        self.base_url, self.token = base_url, token

        fingerprint = self.fingerprint(enc, window)
        if fingerprint in self._cache:
            cached = [e.model_copy(deep=True) for e in self._cache[fingerprint]]
            self.last_summary = {
                "adapter": self.name,
                "encounter_no": enc,
                "window": window.as_params if window else None,
                "fingerprint": fingerprint,
                "idempotent_replay": True,
                "row_count": len(cached),
                "status": COMPLETE_SUCCESS,
            }
            return cached

        client = self._client_instance()
        events: list[OccupancyEvent] = []
        audit: list[dict] = []
        cursor: str | None = None
        page = 1
        failed_page: int | None = None
        total_pages: int | None = None

        try:
            while page <= self.max_pages:
                params: dict[str, str] = {}
                if window is not None:
                    params["from"], params["to"] = window.as_params
                params["limit"] = str(self.page_size)
                if cursor:
                    params["cursor"] = cursor
                try:
                    response = client.get(
                        self._url(enc),
                        params=params,
                        headers={"Authorization": f"Bearer {token}"},
                    )
                except httpx.TimeoutException as exc:
                    failed_page = page
                    failure = IngestError(ADAPTER_TIMEOUT, f"接口第 {page} 页请求超时：{exc}", "检查 HIS 服务可用性；超时该住院不判差异")
                except httpx.ConnectError as exc:
                    failed_page = page
                    failure = IngestError(ADAPTER_UNREACHABLE, f"接口第 {page} 页连接失败：{exc}", "检查 HIS_API_BASE_URL 与网络连通性")
                except httpx.HTTPError as exc:
                    failed_page = page
                    failure = IngestError(ADAPTER_UNREACHABLE, f"接口第 {page} 页 HTTP 错误：{exc}", "检查 HIS 接口地址与代理设置")
                else:
                    failure = self._response_failure(response, page)
                if failure is not None:
                    if events:
                        # 部分成功：已取页保留，但绝不当完整数据返回。
                        missing = list(range(page, (total_pages or page) + 1))
                        summary = {
                            "adapter": self.name,
                            "encounter_no": enc,
                            "window": window.as_params if window else None,
                            "fingerprint": fingerprint,
                            "status": PARTIAL_SUCCESS,
                            "pages_fetched": len(audit),
                            "page_audit": list(audit),
                            "missing_pages": missing,
                            "failure_code": failure.code,
                        }
                        self.last_summary = summary
                        partial = IngestError(
                            ADAPTER_PARTIAL_SUCCESS,
                            f"接口第 {page} 页取数失败（{failure.code}），前 {len(audit)} 页数据保留但不可当完整数据：{failure}",
                            "修复失败页后重跑；缺页范围：" + ",".join(str(p) for p in missing),
                        )
                        partial.partial_events = events
                        partial.page_summary = summary
                        raise partial
                    raise failure

                payload = response.json()
                total_pages = payload.get("total_pages") or total_pages
                rows = payload.get("events") or []
                parsed = [self._row_to_event(row, page) for row in rows]
                if window is not None:
                    parsed = [
                        e for e in parsed
                        if window.contains(e.occurred_at)
                        or (e.occurred_at is None and e.relative_time_expr)
                    ]
                events.extend(parsed)
                audit.append({"page": page, "cursor": cursor, "count": len(parsed), "next_cursor": payload.get("next_cursor")})
                next_cursor = payload.get("next_cursor")
                if not next_cursor:
                    break
                cursor = str(next_cursor)
                page += 1
            else:
                summary = {
                    "adapter": self.name,
                    "encounter_no": enc,
                    "window": window.as_params if window else None,
                    "fingerprint": fingerprint,
                    "status": PARTIAL_SUCCESS,
                    "pages_fetched": len(audit),
                    "page_audit": list(audit),
                    "missing_pages": list(range(page, self.max_pages + 1)),
                    "failure_code": ADAPTER_RECEIPT_ERROR,
                }
                self.last_summary = summary
                partial = IngestError(
                    ADAPTER_PARTIAL_SUCCESS,
                    f"分页游标超过上限 {self.max_pages} 页，已取 {len(audit)} 页但可能不完整",
                    "提高 max_pages 或核对接口分页游标",
                )
                partial.partial_events = events
                partial.page_summary = summary
                raise partial

            self.last_page_audit = audit
            self.last_summary = {
                "adapter": self.name,
                "encounter_no": enc,
                "window": window.as_params if window else None,
                "fingerprint": fingerprint,
                "row_count": len(events),
                "pages_fetched": len(audit),
                "page_audit": audit,
                "status": COMPLETE_SUCCESS,
            }
            self._cache[fingerprint] = [e.model_copy(deep=True) for e in events]
            return events
        finally:
            if self._owns_client and self._client is None:
                client.close()

    @staticmethod
    def _response_failure(response: httpx.Response, page: int) -> IngestError | None:
        if response.status_code == 401:
            return IngestError(
                ADAPTER_AUTH_EXPIRED,
                f"接口第 {page} 页返回 401 凭据失效",
                "检查 HIS_API_TOKEN 与该住院的数据权限；凭据失效不自动重试",
            )
        if response.status_code == 403:
            return IngestError(
                ADAPTER_FORBIDDEN,
                f"接口第 {page} 页返回 403 越权",
                "检查 HIS_API_TOKEN 与该住院的数据权限；越权不自动重试",
            )
        if response.status_code >= 500:
            return IngestError(
                ADAPTER_RECEIPT_ERROR,
                f"接口第 {page} 页返回 HTTP {response.status_code}",
                "HIS 服务端错误，稍后重跑；该批不判差异",
            )
        if response.status_code >= 400:
            return IngestError(
                ADAPTER_RECEIPT_ERROR,
                f"接口第 {page} 页返回 HTTP {response.status_code}：{response.text[:200]}",
                "核对接口路径与查询参数",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            return IngestError(
                ADAPTER_RECEIPT_ERROR,
                f"接口第 {page} 页返回非法 JSON：{exc}",
                "请信息科核对接口出参格式",
            )
        if str(payload.get("status", "ok")).lower() in {"error", "failed", "fail"}:
            return IngestError(
                ADAPTER_RECEIPT_ERROR,
                f"接口第 {page} 页回执错误码 {payload.get('code')}：{payload.get('message', '')}",
                "按回执错误码联系 HIS 信息科，不要忽略错误码继续判定",
            )
        return None


__all__ = ["HisApiAdapter"]
