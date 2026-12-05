"""task 32 / task 10：ModelGateway 协议、四态错误、重试、审计与厂商 SDK 解耦。

测试替身说明：本文件用 ``httpx.MockTransport`` 只提供**响应数据**（产品代码
仍是真实 HTTP 协议实现），用内存 sink 接收审计；``sleep`` 注入为记录器，
避免真实退避等待。断言覆盖四态：合法 / 超时 / 5xx / 结构化校验失败。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from inpatient_bed_day import config
from inpatient_bed_day.extract import (
    GATEWAY_4XX,
    GATEWAY_5XX,
    GATEWAY_CONNECTION,
    GATEWAY_TIMEOUT,
    GATEWAY_VALIDATION,
    AuditStore,
    CallAudit,
    GatewayError,
    ModelGateway,
)
from inpatient_bed_day.extract.schema import ExtractTask, get_task_spec

SRC = Path(__file__).resolve().parents[1] / "src" / "inpatient_bed_day"
ENV = {
    "MODEL_BASE_URL": "https://model.example.local/v1",
    "MODEL_API_KEY": "test-key",
    "MODEL_NAME": "bedday-extract",
    "MODEL_TIMEOUT_SECONDS": "7",
    "MODEL_MAX_CONCURRENCY": "3",
}


def _response(content: object = None, *, status: int = 200, raw: str | None = None) -> httpx.Response:
    if raw is None:
        raw = json.dumps(
            {
                "choices": [{"message": {"role": "assistant", "content": json.dumps(content or {}, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8},
            },
            ensure_ascii=False,
        )
    return httpx.Response(status, text=raw, headers={"content-type": "application/json"})


def _legal_payload() -> dict:
    return {
        "source_kind": "leave_registry",
        "event_type": "leave_start",
        "occurred_at_start": None,
        "occurred_at_end": None,
        "relative_time_expr": "3月5日下午",
        "ward_code": "W1",
        "bed_no": "12",
        "confidence": 0.9,
        "evidence_span": "3月5日下午外出",
    }


def _gateway(handler, *, audits: list[CallAudit] | None = None, sleeps: list[float] | None = None, **kw):
    audits = audits if audits is not None else []
    sleeps = sleeps if sleeps is not None else []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    gw = ModelGateway(
        environ=ENV,
        client=client,
        audit_sink=audits.append,
        retry_base_delay=0.01,
        sleep=fake_sleep,
        **kw,
    )
    return gw, audits, sleeps, client


def _complete(gw: ModelGateway, payload: dict) -> object:
    spec = get_task_spec(ExtractTask.OUTGOING_REGISTRY)
    return asyncio.run(
        gw.complete(
            task=spec.key.value,
            messages=[{"role": "user", "content": "抽取"}],
            schema=spec.schema,
            schema_version=spec.schema_version,
        )
    )


def test_gateway_reads_all_config_from_env():
    gw = ModelGateway(environ=ENV, client=httpx.AsyncClient())
    assert gw.base_url == ENV["MODEL_BASE_URL"]
    assert gw.api_key == ENV["MODEL_API_KEY"]
    assert gw.model == ENV["MODEL_NAME"]
    assert gw.timeout == 7.0
    assert gw.max_concurrency == 3
    assert gw.endpoint == "https://model.example.local/v1/chat/completions"


def test_gateway_missing_credential_raise():
    with pytest.raises(config.ConfigError) as exc:
        ModelGateway(environ={}, client=httpx.AsyncClient())
    assert exc.value.code == "CONFIG_MISSING_CREDENTIAL"
    assert "MODEL_BASE_URL" in str(exc.value)


def test_gateway_legal_response_and_audit_four_elements():
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        return _response(_legal_payload())

    gw, audits, _sleeps, client = _gateway(handler)
    result = _complete(gw, _legal_payload())
    assert result.data["event_type"] == "leave_start"
    assert result.data["evidence_span"] == "3月5日下午外出"
    assert seen_requests[0].url.path == "/v1/chat/completions"
    assert seen_requests[0].headers["Authorization"] == "Bearer test-key"
    body = json.loads(seen_requests[0].content)
    assert body["response_format"] == {"type": "json_object"}

    entry = audits[0]
    assert entry.model == "bedday-extract"
    assert entry.elapsed_ms > 0
    assert entry.prompt_tokens == 12 and entry.completion_tokens == 8
    assert len(entry.request_digest) == 16 and entry.validation_result == "pass"
    asyncio.run(client.aclose())


def test_gateway_timeout_retries_twice_with_backoff():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.TimeoutException("boom", request=request)

    gw, audits, sleeps, client = _gateway(handler)
    with pytest.raises(GatewayError) as exc:
        _complete(gw, _legal_payload())
    assert exc.value.code == GATEWAY_TIMEOUT
    assert calls["n"] == 3  # 首次 + 2 次重试
    assert len(audits) == 3 and all(a.error_code == GATEWAY_TIMEOUT for a in audits)
    assert len(sleeps) == 2 and sleeps[1] > sleeps[0]  # 指数退避
    asyncio.run(client.aclose())


def test_gateway_5xx_retries_then_success():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return _response(status=503, raw='{"error":"busy"}')
        return _response(_legal_payload())

    gw, audits, _sleeps, client = _gateway(handler)
    result = _complete(gw, _legal_payload())
    assert result.data["confidence"] == 0.9
    assert calls["n"] == 3
    assert [a.error_code for a in audits] == [GATEWAY_5XX, GATEWAY_5XX, None]
    asyncio.run(client.aclose())


def test_gateway_5xx_exhausted():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return _response(status=500, raw='{"error":"down"}')

    gw, _audits, _sleeps, client = _gateway(handler)
    with pytest.raises(GatewayError) as exc:
        _complete(gw, _legal_payload())
    assert exc.value.code == GATEWAY_5XX and calls["n"] == 3
    asyncio.run(client.aclose())


def test_gateway_schema_validation_fail_no_retry():
    calls = {"n": 0}
    bad = dict(_legal_payload())
    del bad["evidence_span"]  # 缺字段

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return _response(bad)

    gw, audits, sleeps, client = _gateway(handler)
    with pytest.raises(GatewayError) as exc:
        _complete(gw, bad)
    assert exc.value.code == GATEWAY_VALIDATION
    assert calls["n"] == 1 and sleeps == []
    assert audits[0].validation_result == "fail" and audits[0].error_code == GATEWAY_VALIDATION
    asyncio.run(client.aclose())


def test_gateway_illegal_json_is_validation_failure():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return _response(raw="{not json")

    gw, _audits, sleeps, client = _gateway(handler)
    with pytest.raises(GatewayError) as exc:
        _complete(gw, _legal_payload())
    assert exc.value.code == GATEWAY_VALIDATION
    assert calls["n"] == 1 and sleeps == []
    asyncio.run(client.aclose())


def test_gateway_connection_error_no_retry():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.ConnectError("refused", request=request)

    gw, audits, sleeps, client = _gateway(handler)
    with pytest.raises(GatewayError) as exc:
        _complete(gw, _legal_payload())
    assert exc.value.code == GATEWAY_CONNECTION
    assert calls["n"] == 1 and sleeps == []
    assert audits[0].error_code == GATEWAY_CONNECTION
    asyncio.run(client.aclose())


def test_gateway_auth_4xx_no_retry():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return _response(status=401, raw='{"error":"bad key"}')

    gw, _audits, sleeps, client = _gateway(handler)
    with pytest.raises(GatewayError) as exc:
        _complete(gw, _legal_payload())
    assert exc.value.code == GATEWAY_4XX and calls["n"] == 1 and sleeps == []
    asyncio.run(client.aclose())


def test_business_layer_has_no_vendor_sdk_import():
    """业务层不 import 任何厂商 SDK；网关只用 httpx 标准协议。"""
    forbidden = ("openai", "anthropic", "langchain", "dashscope", "zhipuai", "qianfan", "generativeai")
    files = sorted(SRC.rglob("*.py"))
    offenders = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            if not (stripped.startswith("import ") or stripped.startswith("from ")):
                continue
            if any(token in stripped.lower() for token in forbidden):
                offenders.append(f"{path.name}: {stripped}")
    assert offenders == []
    gateway_text = (SRC / "extract" / "gateway.py").read_text(encoding="utf-8")
    assert "httpx" in gateway_text and "/chat/completions" in gateway_text


def test_audit_store_jsonl_roundtrip(tmp_path: Path):
    store = AuditStore(tmp_path / "extract-audit.jsonl")
    entry = CallAudit(
        model="m", task="t", elapsed_ms=12.3, prompt_tokens=1, completion_tokens=2,
        request_digest="abcdef", validation_result="pass",
    )
    store.write(entry)
    rows = store.entries()
    assert len(rows) == 1
    assert rows[0]["model"] == "m" and rows[0]["validation_result"] == "pass"
    assert rows[0]["elapsed_ms"] == 12.3
