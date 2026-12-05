"""task46：撤回重填旧结论留档、同批次重跑不重复、产物 sha256 稳定、已有裁定不覆盖。

替身说明：内存 SQLite + 固定时钟注入，保证同一输入重复跑的可复现性；
此处不发出 HTTP 请求，HTTP 替身只在 test_submit_client.py 的 tests/ 数据层。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from inpatient_bed_day.facts.store import FactStore
from inpatient_bed_day.models import Adjudication
from inpatient_bed_day.workflow.adjudication import (
    dedup_rows,
    preserve_existing_adjudication,
    row_key,
    stable_sha256,
    write_stable_csv,
)
from inpatient_bed_day.workflow.state_machine import (
    STATE_ADJUDICATED,
    STATE_PENDING,
    WorkflowError,
    StateMachine,
)

FIXED = datetime(2026, 3, 14, 10, 0, tzinfo=timezone(timedelta(hours=8)))
ROW = "ENC-R001|BED-DAY-A|2026-03-01"
BATCH = "B20260314-01"


def _machine():
    store = FactStore()
    return store, StateMachine(store, clock=lambda: FIXED)


def _adjud(conclusion="认可差异", note="入科单第 3 行"):
    return Adjudication(
        row_id=ROW, adjudicator="nurse_zhang", conclusion=conclusion, note=note,
        signer="supervisor_li", signed=True, state=STATE_ADJUDICATED,
    )


def _row(enc="ENC-R001", item="BED-DAY-A", period="2026-03-01", billed=5):
    return {
        "encounter_no": enc, "fee_item_code": item, "period_start": period,
        "fee_item_name": "床位费", "period_end": "2026-03-05",
        "billed_days": billed, "restored_days": 3.5, "diff_days": 1.5,
        "changed_at": FIXED.isoformat(),
    }


def test_withdraw_refill_keeps_old_conclusion_in_history():
    """护士长改判：撤回重填后旧结论仍在 adjudications 历史，不被覆盖。"""
    store, sm = _machine()
    sm.transition(ROW, BATCH, STATE_PENDING, operator="clerk_wang")
    sm.transition(ROW, BATCH, STATE_ADJUDICATED, operator="nurse_zhang", adjudication=_adjud())
    sm.withdraw(ROW, BATCH, operator="nurse_zhang", reason="护士长改判")
    sm.transition(
        ROW, BATCH, STATE_ADJUDICATED, operator="nurse_zhang",
        adjudication=_adjud("不认可", "复核后认定未超收"),
    )
    conclusions = [entry["conclusion"] for entry in sm.history(ROW, BATCH)]
    assert "认可差异" in conclusions and "不认可" in conclusions
    assert sm.current(ROW, BATCH) == STATE_ADJUDICATED
    current = store.conn.execute(
        "SELECT conclusion FROM adjudications WHERE row_id=? AND batch_id=?", (ROW, BATCH)
    ).fetchone()
    assert current["conclusion"] == "不认可"
    store.close()


def test_dedup_rows_same_batch_keeps_first_only():
    rows = [_row(billed=5), _row(billed=6), _row(enc="ENC-R002")]
    unique, duplicates = dedup_rows(rows)
    assert len(unique) == 2 and len(duplicates) == 1
    assert unique[0]["billed_days"] == 5  # 保留首次出现，不累加
    assert duplicates[0]["billed_days"] == 6


def test_row_key_distinguishes_item_and_period():
    assert row_key(_row()) == ("ENC-R001", "BED-DAY-A", "2026-03-01")
    keys = {
        row_key(_row()),
        row_key(_row(item="BED-DAY-B")),
        row_key(_row(period="2026-03-02")),
        row_key(_row(enc="ENC-R002")),
    }
    assert len(keys) == 4


def test_stable_sha256_ignores_timestamp_fields():
    first = [_row()]
    second = [{**_row(), "changed_at": "2099-01-01T00:00:00+08:00", "submitted_at": "anything"}]
    assert stable_sha256(first) == stable_sha256(second)


def test_stable_sha256_changes_with_business_content():
    assert stable_sha256([_row(billed=5)]) != stable_sha256([_row(billed=6)])


def test_written_csv_is_byte_identical_across_reruns(tmp_path):
    first_path = tmp_path / "first" / "verdicts.csv"
    second_path = tmp_path / "second" / "verdicts.csv"
    fields = ["encounter_no", "fee_item_code", "period_start", "billed_days", "changed_at"]
    digest_a = write_stable_csv(first_path, [_row()], fields)
    digest_b = write_stable_csv(second_path, [{**_row(), "changed_at": "2099-01-01"}], fields)
    assert digest_a == digest_b
    assert first_path.read_bytes() == second_path.read_bytes()
    assert "changed_at" not in first_path.read_text(encoding="utf-8-sig").splitlines()[0]


def test_existing_signed_adjudication_not_overwritten_on_replay():
    store, _ = _machine()
    assert preserve_existing_adjudication(store, ROW, BATCH, _adjud("认可差异")) is True
    changed = _adjud("不认可", "重跑想改")
    assert preserve_existing_adjudication(store, ROW, BATCH, changed) is False
    saved = store.conn.execute(
        "SELECT conclusion, note FROM adjudications WHERE row_id=? AND batch_id=?", (ROW, BATCH)
    ).fetchone()
    assert saved["conclusion"] == "认可差异"
    assert saved["note"] == "入科单第 3 行"
    store.close()


def test_replay_after_partial_run_does_not_duplicate_state_rows():
    """中断后重跑已完成行：状态主表仍只有一行，不能再次推进 detected→pending。"""
    store, sm = _machine()
    sm.transition(ROW, BATCH, STATE_PENDING, operator="clerk_wang")
    assert store.conn.execute(
        "SELECT COUNT(*) FROM adjudications WHERE row_id=? AND batch_id=?", (ROW, BATCH)
    ).fetchone()[0] == 1
    try:
        sm.transition(ROW, BATCH, STATE_PENDING, operator="clerk_wang")
    except WorkflowError as exc:
        assert exc.code == "WORKFLOW_ILLEGAL_TRANSITION"
    else:
        raise AssertionError("重复推进未完成拦截")
    assert store.conn.execute(
        "SELECT COUNT(*) FROM adjudications WHERE row_id=? AND batch_id=?", (ROW, BATCH)
    ).fetchone()[0] == 1
    store.close()


def test_replay_preserves_signature_and_conclusion_from_filled_sheet():
    """重跑解析回填表时，保留已有签署结论，不覆盖。"""
    store, sm = _machine()
    sm.transition(ROW, BATCH, STATE_PENDING, operator="clerk_wang")
    sm.transition(ROW, BATCH, STATE_ADJUDICATED, operator="nurse_zhang", adjudication=_adjud())
    parsed = _adjud("不认可", "重跑的新结论")
    assert preserve_existing_adjudication(store, ROW, BATCH, parsed) is False
    assert sm.current(ROW, BATCH) == STATE_ADJUDICATED
    row = store.conn.execute(
        "SELECT conclusion, signer, signed FROM adjudications WHERE row_id=? AND batch_id=?",
        (ROW, BATCH),
    ).fetchone()
    assert row["conclusion"] == "认可差异" and row["signer"] == "supervisor_li"
    assert row["signed"] == 1
    store.close()
