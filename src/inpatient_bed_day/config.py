"""配置与凭据位：环境变量展开 + 口径参数版本化。

纪律（spec.md §6、CLAUDE.md「凭据位」）：

* 凭据（HIS / 模型 token）**一律读环境变量**，源码内不硬编码；
  缺凭据时给明确错误码与排查提示，不静默用空串连上去。
* ``${VAR}`` / ``${VAR:default}`` 展开只作用于**非凭据**配置项；
  凭据位缺 default，缺失即报错。
* 口径参数 T-1…T-4 是**版本化配置事实**：未书面确认前取 ``unconfirmed``，
  相关差异行标「口径待定」、不进写回清单；院内确认后只改配置不改代码。

本模块不依赖任何业务模块，位于依赖图最底层。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Mapping

__all__ = [
    "ConfigError",
    "CredentialSpec",
    "CONVENTIONS",
    "CONVENTION_ITEMS",
    "CREDENTIAL_SPECS",
    "expand_env",
    "get_credential",
    "has_credential",
    "convention_version",
    "convention_is_confirmed",
    "ConventionConfig",
    "load_conventions",
    "missing_credential_report",
]

#: ``${VAR}`` / ``${VAR:default}`` 占位符
_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::([^}]*))?\}")


class ConfigError(RuntimeError):
    """配置或凭据缺失。``code`` 为现场可读的错误码，``hint`` 为排查提示。"""

    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint

    def __str__(self) -> str:
        base = f"[{self.code}] {super().__str__()}"
        return f"{base}｜排查：{self.hint}" if self.hint else base


@dataclass(frozen=True)
class CredentialSpec:
    """一个凭据位的声明：环境变量名 + 用途 + 排查提示。"""

    env: str
    purpose: str
    hint: str


#: 凭据位清单：无 default，缺失即明确报错（不是回落空串）
CREDENTIAL_SPECS: dict[str, CredentialSpec] = {
    "HIS_API_BASE_URL": CredentialSpec(
        "HIS_API_BASE_URL",
        "HIS 开放接口地址",
        "在 .env 或运行环境设置 HIS_API_BASE_URL，形如 https://his.example.com",
    ),
    "HIS_API_TOKEN": CredentialSpec(
        "HIS_API_TOKEN",
        "HIS 开放接口 Bearer 凭据",
        "设置 HIS_API_TOKEN（只读取数与费用更正共用），不要写进源码或投递文件",
    ),
    "MODEL_BASE_URL": CredentialSpec(
        "MODEL_BASE_URL",
        "OpenAI-compatible 模型端点",
        "设置 MODEL_BASE_URL，形如 https://model.example.com/v1",
    ),
    "MODEL_API_KEY": CredentialSpec(
        "MODEL_API_KEY",
        "模型端点 API Key",
        "设置 MODEL_API_KEY；模型不可达时整批会标 MODEL_DEGRADED",
    ),
    "MODEL_NAME": CredentialSpec(
        "MODEL_NAME",
        "模型名",
        "设置 MODEL_NAME（OpenAI-compatible 协议里的 model 字段）",
    ),
}

#: 非凭据配置项默认值（可被 ${VAR:default} 展开覆盖）
_NON_SECRET_DEFAULTS: dict[str, str] = {
    "MODEL_TIMEOUT_SECONDS": "30",
    "MODEL_MAX_CONCURRENCY": "4",
    "HIS_PAGE_SIZE": "100",
}


def expand_env(template: str, environ: Mapping[str, str] | None = None) -> str:
    """展开 ``${VAR}`` / ``${VAR:default}``。

    未设置且无 default 的占位符保留原样（调用方决定如何报错）；
    凭据位请走 :func:`get_credential`，不要靠本函数吞掉缺失。
    """
    env = environ if environ is not None else os.environ

    def repl(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        if name in env:
            return env[name]
        return default if default is not None else match.group(0)

    return _VAR_RE.sub(repl, template)


def has_credential(name: str, environ: Mapping[str, str] | None = None) -> bool:
    """凭据位是否已设置且非空。"""
    spec = CREDENTIAL_SPECS.get(name)
    if spec is None:
        raise ConfigError("CONFIG_UNKNOWN_CREDENTIAL", f"未声明的凭据位 {name}", "见 config.CREDENTIAL_SPECS")
    env = environ if environ is not None else os.environ
    return bool((env.get(spec.env) or "").strip())


def get_credential(name: str, environ: Mapping[str, str] | None = None) -> str:
    """取凭据；缺失抛 :class:`ConfigError`（错误码 + 排查提示）。"""
    spec = CREDENTIAL_SPECS.get(name)
    if spec is None:
        raise ConfigError("CONFIG_UNKNOWN_CREDENTIAL", f"未声明的凭据位 {name}", "见 config.CREDENTIAL_SPECS")
    env = environ if environ is not None else os.environ
    value = (env.get(spec.env) or "").strip()
    if not value:
        raise ConfigError(
            "CONFIG_MISSING_CREDENTIAL",
            f"缺少凭据 {spec.env}（用途：{spec.purpose}）",
            spec.hint,
        )
    return value


def missing_credential_report(environ: Mapping[str, str] | None = None) -> list[str]:
    """列出所有缺失凭据的环境变量名，供 submit / gateway 前置校验一次性提示。"""
    return [spec.env for spec in CREDENTIAL_SPECS.values() if not has_credential(spec.env, environ)]


# --------------------------------------------------------------------------
# 口径参数版本化（T-1…T-4）
# --------------------------------------------------------------------------

#: 四项未确认口径：id → 简述（与 spec.md §4、timeline.UNCONFIRMED_CONVENTIONS 对齐）
CONVENTION_ITEMS: dict[str, str] = {
    "T-1": "跨零点如何拆",
    "T-2": "外出请假是否占床计费",
    "T-3": "转科当日归属哪一科",
    "T-4": "借用床是否计费",
}

#: 默认口径版本：全部未确认
CONVENTIONS: dict[str, str] = {key: "unconfirmed" for key in CONVENTION_ITEMS}

#: 当前口径配置版本（口径确认后递增，写进导出包与事实库）
CONVENTION_VERSION = "policy-2026.11-r1"


def convention_version() -> str:
    return CONVENTION_VERSION


def convention_is_confirmed(item: str, conventions: Mapping[str, str] | None = None) -> bool:
    """某口径项是否已有院内书面确认。"""
    if item not in CONVENTION_ITEMS:
        raise ConfigError("CONFIG_UNKNOWN_CONVENTION", f"未知口径项 {item}", "口径项只能是 T-1…T-4")
    table = conventions if conventions is not None else CONVENTIONS
    return table.get(item, "unconfirmed") != "unconfirmed"


@dataclass
class ConventionConfig:
    """口径配置的运行时快照（可被测试注入，不改全局默认值）。"""

    version: str = CONVENTION_VERSION
    items: dict[str, str] = field(default_factory=lambda: dict(CONVENTIONS))

    def is_confirmed(self, item: str) -> bool:
        return convention_is_confirmed(item, self.items)

    def unconfirmed_items(self) -> list[str]:
        """仍未取得书面确认的口径项 id 列表。"""
        return [key for key in CONVENTION_ITEMS if not self.is_confirmed(key)]

    def as_facts(self) -> list[dict]:
        """落成版本化配置事实（供 store 写入 policy_facts 表）。"""
        return [
            {
                "policy_key": key,
                "policy_value": self.items.get(key, "unconfirmed"),
                "version": self.version,
                "description": CONVENTION_ITEMS[key],
            }
            for key in CONVENTION_ITEMS
        ]


def load_conventions(environ: Mapping[str, str] | None = None) -> ConventionConfig:
    """从环境变量加载口径覆盖值。

    ``BEDDAY_CONVENTION_T2=confirmed`` 一类变量可把某项标为已确认，
    值即院内确认的口径（如 ``deduct`` / ``no_deduct``）；未设置则为 unconfirmed。
    """
    env = environ if environ is not None else os.environ
    items = dict(CONVENTIONS)
    for key in CONVENTION_ITEMS:
        env_name = f"BEDDAY_CONVENTION_{key.replace('-', '')}"
        override = (env.get(env_name) or "").strip()
        if override:
            items[key] = override
    version = (env.get("BEDDAY_POLICY_VERSION") or "").strip() or CONVENTION_VERSION
    return ConventionConfig(version=version, items=items)
