"""调用审计：逐次模型调用记 model / 耗时 / token / 请求摘要 / 校验结果。

纪律（spec.md §5、task 32/37）：

* 审计只记录**调用元数据**，不记录 API Key、不记录完整原文（原文只留摘要指纹）；
* 每次调用写一行 JSONL，失败调用也写（校验结果标 fail），便于事后核对
  「哪些段落被模型拒了、为什么拒」；
* 审计落盘由 :class:`AuditStore` 负责，网关只依赖 ``AuditSink`` 可调用协议，
  测试可用内存 sink 替身，不碰真实文件。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Mapping

__all__ = [
    "CallAudit",
    "AuditStore",
    "AuditSink",
    "request_digest",
    "summarize_audit",
]


@dataclass
class CallAudit:
    """一次模型调用的可审计元数据。"""

    model: str
    task: str
    elapsed_ms: float
    prompt_tokens: int
    completion_tokens: int
    request_digest: str
    validation_result: str  # "pass" / "fail"
    schema_version: str = ""
    http_status: int | None = None
    attempts: int = 1
    error_code: str | None = None
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def as_dict(self) -> dict:
        return asdict(self)


#: 网关依赖的最小审计接口：任何可调用对象都能当 sink（测试替身 / 内存列表）。
AuditSink = Callable[[CallAudit], None]


def request_digest(payload: Mapping[str, object]) -> str:
    """请求体摘要（sha256 前 16 位）：可核对但不泄密、不存原文。"""
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


class AuditStore:
    """把 :class:`CallAudit` 逐行追加到 JSONL 文件。"""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def write(self, entry: CallAudit) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(entry.as_dict(), ensure_ascii=False) + "\n")

    def entries(self) -> list[dict]:
        """读回全部审计条目（批次结束做摘要用）。"""
        if not self.path.exists():
            return []
        return [
            json.loads(line)
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def __call__(self, entry: CallAudit) -> None:
        self.write(entry)


def summarize_audit(entries: Iterable[dict]) -> dict:
    """批次调用摘要：调用次数 / 失败次数 / token 合计。"""
    rows = list(entries)
    failed = sum(1 for r in rows if r.get("validation_result") == "fail" or r.get("error_code"))
    return {
        "calls": len(rows),
        "failed": failed,
        "prompt_tokens": sum(int(r.get("prompt_tokens") or 0) for r in rows),
        "completion_tokens": sum(int(r.get("completion_tokens") or 0) for r in rows),
    }
