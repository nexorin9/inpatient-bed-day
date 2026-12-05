"""task 4：配置与凭据位测试。"""
from __future__ import annotations

import pytest

from inpatient_bed_day import config as cfg


def test_expand_env_default(monkeypatch):
    monkeypatch.delenv("BEDDAY_TEST_X", raising=False)
    assert cfg.expand_env("${BEDDAY_TEST_X:fallback}") == "fallback"


def test_expand_env_value(monkeypatch):
    monkeypatch.setenv("BEDDAY_TEST_X", "hello")
    assert cfg.expand_env("${BEDDAY_TEST_X:fallback}") == "hello"


def test_expand_env_missing_kept(monkeypatch):
    monkeypatch.delenv("BEDDAY_TEST_X", raising=False)
    assert cfg.expand_env("${BEDDAY_TEST_X}") == "${BEDDAY_TEST_X}"


def test_missing_credential_code(monkeypatch):
    monkeypatch.delenv("HIS_API_TOKEN", raising=False)
    with pytest.raises(cfg.ConfigError) as exc:
        cfg.get_credential("HIS_API_TOKEN", environ={})
    assert exc.value.code == "CONFIG_MISSING_CREDENTIAL"
    assert "HIS_API_TOKEN" in str(exc.value)


def test_get_credential_ok():
    assert cfg.get_credential("HIS_API_TOKEN", environ={"HIS_API_TOKEN": " t "}) == "t"


def test_no_hardcoded_default_for_credential():
    # 凭据位无 default：占位符展开不会吞掉缺失凭据
    assert cfg.expand_env("${HIS_API_TOKEN}", environ={}) == "${HIS_API_TOKEN}"


def test_missing_report():
    miss = cfg.missing_credential_report(environ={})
    assert "HIS_API_TOKEN" in miss and "MODEL_API_KEY" in miss


def test_conventions_all_unconfirmed():
    c = cfg.ConventionConfig()
    assert set(c.unconfirmed_items()) == {"T-1", "T-2", "T-3", "T-4"}
    assert not c.is_confirmed("T-2")


def test_conventions_override(monkeypatch):
    monkeypatch.setenv("BEDDAY_CONVENTION_T2", "deduct")
    c = cfg.load_conventions(environ={"BEDDAY_CONVENTION_T2": "deduct"})
    assert c.is_confirmed("T-2")
    assert "T-2" not in c.unconfirmed_items()


def test_policy_facts_as_facts():
    facts = cfg.ConventionConfig().as_facts()
    assert len(facts) == 4
    assert all(f["policy_value"] == "unconfirmed" for f in facts)


def test_unknown_convention():
    with pytest.raises(cfg.ConfigError) as exc:
        cfg.convention_is_confirmed("T-9")
    assert exc.value.code == "CONFIG_UNKNOWN_CONVENTION"
