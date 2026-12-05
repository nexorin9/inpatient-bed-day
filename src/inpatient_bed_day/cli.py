"""批处理 CLI：一条 ``bedday nightly`` 跑完一批，产出可核对的导出包。

交付形态是**批处理守护**：夜班日结后由 cron / Windows 任务计划定时触发，
跑完产出导出包即退出，产品内不含常驻调度器，批次状态落库供下一轮断点续跑。

竖切（当前版本）覆盖的主路径：
护理站投递文件 → 归一为带行级出处的事件 → 按零点切分占床时段 → 还原占床天数
→ 与 HIS 计费天数求差 → R1 判定 → 落导出包。

导出包（本轮）：
* ``verdicts.csv``   差异表：每行写明该计几天、实算几天、差几天，并指回单据行号；
* ``pending.csv``    待确认清单：口径待定 / 证据不足的行，不进写回清单；
* ``dirty-rows.csv`` 脏行清单：缺列行、重复导出行；
* ``run-audit.jsonl`` 运行审计：输入清单 sha256、口径版本、判定依据、拒判原因。
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import click

from .ingest_xlsx import (
    BATCH_TZ,
    IngestError,
    read_fee_detail_by_ext,
    read_registry_workbook,
)
from .models import DirtyRow, FeeLine, OccupancyEvent
from .render import READY, STATES, render_demo
from .render.enhance import is_plain_output
from .rules import Verdict, judge_r1
from .theme import rich_markup, rich_style, status_label, status_semantic, supports_color
from .timeline import (
    DAY_CONVENTION,
    POLICY_VERSION,
    STATUS_OK,
    STATUS_PENDING_CONVENTION,
    STATUS_PENDING_EVIDENCE,
    RestoredDays,
    restore_days,
)

# 退出码约定（task 52）：0 正常 / 2 参数或配置错 / 3 拒绝执行 / 4 数据源不可得
EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_REFUSED = 3
EXIT_DATA_UNAVAILABLE = 4

VERDICT_FIELDS = [
    "行号",
    "住院号",
    "费用项目编码",
    "费用项目名称",
    "账期起",
    "账期止",
    "计费天数",
    "还原占床天数",
    "差值天数",
    "判定",
    "违规类型",
    "判定依据",
    "依据条款",
    "依据出处",
    "依据行号",
    "依据文件",
    "依据原文",
    "口径版本",
    "批次参考时点",
    "数据状态",
]

PENDING_FIELDS = [
    "住院号",
    "费用项目编码",
    "费用项目名称",
    "账期起",
    "账期止",
    "计费天数",
    "暂算占床天数",
    "数据状态",
    "拒判原因",
    "依据出处",
    "依据行号",
    "口径版本",
    "批次参考时点",
]

DIRTY_FIELDS = ["文件", "行号", "原因", "说明"]


@dataclass
class BatchResult:
    events: list[OccupancyEvent]
    fee_lines: list[FeeLine]
    dirty: list[DirtyRow]
    verdicts: list[Verdict]
    pendings: list[dict]
    restored: dict[str, RestoredDays]
    reference_time: datetime
    input_files: list[tuple[str, str, int]]  # 文件名 / sha256 / 字节数


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _reference_time(explicit: str | None, fee_lines: list[FeeLine]) -> datetime:
    """批次参考时点（出账口径时点）。

    优先级：命令行 ``--reference-time`` → 环境变量 ``BEDDAY_REFERENCE_TIME``
    → 本批费用明细中最晚的账期止当日 23:59:59。取不到时用当前时间。
    """
    raw = explicit or os.environ.get("BEDDAY_REFERENCE_TIME") or ""
    if raw:
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            raise click.ClickException(
                f"批次参考时点格式无法解析：{raw}（应为 ISO8601，如 2026-03-13T23:59:59+08:00）"
            ) from None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=BATCH_TZ)
        return parsed
    if fee_lines:
        latest = max(fee.period_end for fee in fee_lines)
        return datetime.combine(
            latest + timedelta(days=1), datetime.min.time(), tzinfo=BATCH_TZ
        ) - timedelta(seconds=1)
    return datetime.now(BATCH_TZ)


def _collect_inputs(inbox: Path) -> tuple[list[OccupancyEvent], list[FeeLine], list[DirtyRow], list[tuple[str, str, int]]]:
    """扫投递目录，按文件形态分派读取。

    一份坏表只影响它自己：单文件读取失败记脏行并继续处理同批其余文件。
    """
    events: list[OccupancyEvent] = []
    fee_lines: list[FeeLine] = []
    dirty: list[DirtyRow] = []
    manifest: list[tuple[str, str, int]] = []

    for path in sorted(inbox.iterdir()):
        if path.is_dir() or path.name.startswith("."):
            continue
        if path.suffix.lower() not in {".xlsx", ".csv"}:
            continue
        manifest.append((path.name, _sha256(path), path.stat().st_size))
        try:
            if path.suffix.lower() == ".xlsx":
                file_events, file_dirty = read_registry_workbook(path)
            else:
                file_events, file_dirty = [], []
                file_fees, fee_dirty = read_fee_detail_by_ext(path)
                if file_fees:
                    fee_lines.extend(file_fees)
                file_dirty.extend(fee_dirty)
                dirty.extend(file_dirty)
                continue
            events.extend(file_events)
            dirty.extend(file_dirty)
        except IngestError as exc:
            dirty.append(
                DirtyRow(
                    source_file=path.name,
                    row_no=0,
                    reason=exc.code,
                    detail=f"{exc}｜排查建议：{exc.hint}" if exc.hint else str(exc),
                )
            )
    return events, fee_lines, dirty, manifest


def _run_batch(
    inbox: Path,
    out_dir: Path,
    reference_time: datetime,
    collected: tuple[list[OccupancyEvent], list[FeeLine], list[DirtyRow], list[tuple[str, str, int]]],
) -> BatchResult:
    events, fee_lines, dirty, manifest = collected

    by_encounter: dict[str, list[OccupancyEvent]] = {}
    for event in events:
        by_encounter.setdefault(event.encounter_no, []).append(event)

    restored = {
        encounter_no: restore_days(encounter_no, encounter_events, reference_time)
        for encounter_no, encounter_events in by_encounter.items()
    }

    verdicts: list[Verdict] = []
    pendings: list[dict] = []
    for fee in fee_lines:
        result = restored.get(fee.encounter_no)
        if result is None:
            pendings.append(
                {
                    "住院号": fee.encounter_no,
                    "费用项目编码": fee.fee_item_code,
                    "费用项目名称": fee.fee_item_name,
                    "账期起": fee.period_start.isoformat(),
                    "账期止": fee.period_end.isoformat(),
                    "计费天数": f"{fee.billed_days:g}",
                    "暂算占床天数": "",
                    "数据状态": STATUS_PENDING_EVIDENCE,
                    "拒判原因": "本批无该住院的床位登记记录，无法还原占床天数",
                    "依据出处": f"{fee.source_file}#{fee.row_no}(计费天数)",
                    "依据行号": str(fee.row_no),
                    "口径版本": POLICY_VERSION,
                    "批次参考时点": reference_time.isoformat(),
                }
            )
            continue

        verdict = judge_r1(fee, result)
        if verdict is None:
            basis_refs, basis_rows = _pending_basis(result, fee)
            pendings.append(
                {
                    "住院号": fee.encounter_no,
                    "费用项目编码": fee.fee_item_code,
                    "费用项目名称": fee.fee_item_name,
                    "账期起": fee.period_start.isoformat(),
                    "账期止": fee.period_end.isoformat(),
                    "计费天数": f"{fee.billed_days:g}",
                    "暂算占床天数": f"{len(result.occupied_dates):g}",
                    "数据状态": result.status,
                    "拒判原因": "；".join(result.reasons) or "证据不足",
                    "依据出处": basis_refs,
                    "依据行号": basis_rows,
                    "口径版本": POLICY_VERSION,
                    "批次参考时点": reference_time.isoformat(),
                }
            )
            continue
        verdicts.append(verdict)

    verdicts.sort(key=lambda v: (v.encounter_no, v.fee_item_code))
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_verdicts(out_dir / "verdicts.csv", verdicts, reference_time)
    _write_pending(out_dir / "pending.csv", pendings)
    _write_dirty(out_dir / "dirty-rows.csv", dirty)
    _write_audit(
        out_dir / "run-audit.jsonl",
        inbox=inbox,
        manifest=manifest,
        verdicts=verdicts,
        pendings=pendings,
        dirty=dirty,
        reference_time=reference_time,
        restored=restored,
    )
    return BatchResult(
        events=events,
        fee_lines=fee_lines,
        dirty=dirty,
        verdicts=verdicts,
        pendings=pendings,
        restored=restored,
        reference_time=reference_time,
        input_files=manifest,
    )


def _pending_basis(result: RestoredDays, fee: FeeLine) -> tuple[str, str]:
    """待确认行的出处（可读串）与行号串，两者按位对齐。"""
    refs: list[str] = []
    rows: list[str] = []
    if result.admit_row is not None:
        refs.append(f"{result.admit_source_file or '登记本'}#{result.admit_row}(入科时刻)")
        rows.append(str(result.admit_row))
    if result.discharge_row is not None:
        refs.append(f"{result.discharge_source_file or '登记本'}#{result.discharge_row}(出院时刻)")
        rows.append(str(result.discharge_row))
    refs.append(f"{fee.source_file}#{fee.row_no}(计费天数)")
    rows.append(str(fee.row_no))
    return "; ".join(refs), " | ".join(rows)


def _write_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _write_verdicts(path: Path, verdicts: list[Verdict], reference_time: datetime) -> None:
    rows: list[dict] = []
    for index, verdict in enumerate(verdicts, start=1):
        rows.append(
            {
                "行号": index,
                "住院号": verdict.encounter_no,
                "费用项目编码": verdict.fee_item_code,
                "费用项目名称": verdict.fee_item_name,
                "账期起": verdict.period_start.isoformat(),
                "账期止": verdict.period_end.isoformat(),
                "计费天数": f"{verdict.billed_days:g}",
                "还原占床天数": f"{verdict.restored_days:g}",
                "差值天数": f"{verdict.diff_days:g}",
                "判定": "命中" if verdict.hit else "未命中",
                "违规类型": verdict.violation or "",
                "判定依据": verdict.basis_text,
                "依据条款": verdict.basis_clause,
                "依据出处": verdict.basis_refs,
                "依据行号": verdict.basis_rows,
                "依据文件": verdict.basis_files,
                "依据原文": verdict.basis[0].excerpt if verdict.basis else "",
                "口径版本": verdict.policy_version,
                "批次参考时点": reference_time.isoformat(),
                "数据状态": STATUS_OK,
            }
        )
    _write_csv(path, VERDICT_FIELDS, rows)


def _write_pending(path: Path, pendings: list[dict]) -> None:
    _write_csv(path, PENDING_FIELDS, pendings)


def _write_dirty(path: Path, dirty: list[DirtyRow]) -> None:
    _write_csv(
        path,
        DIRTY_FIELDS,
        [
            {
                "文件": row.source_file,
                "行号": row.row_no,
                "原因": row.reason,
                "说明": row.detail,
            }
            for row in dirty
        ],
    )


def _write_audit(
    path: Path,
    *,
    inbox: Path,
    manifest: list[tuple[str, str, int]],
    verdicts: list[Verdict],
    pendings: list[dict],
    dirty: list[DirtyRow],
    reference_time: datetime,
    restored: dict[str, RestoredDays],
) -> None:
    with path.open("w", encoding="utf-8") as handle:
        def emit(payload: dict) -> None:
            payload = {"批次参考时点": reference_time.isoformat(), **payload}
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

        emit(
            {
                "事件": "批次开始",
                "投递目录": str(inbox),
                "口径版本": POLICY_VERSION,
                "天数口径": DAY_CONVENTION,
            }
        )
        for name, digest, size in manifest:
            emit({"事件": "输入清单", "文件": name, "sha256": digest, "字节数": size})
        for encounter_no, result in sorted(restored.items()):
            emit(
                {
                    "事件": "还原结果",
                    "住院号": encounter_no,
                    "占床天数": result.days,
                    "数据状态": result.status,
                    "占床日": [d.isoformat() for d in result.occupied_dates],
                    "原因": result.reasons,
                }
            )
        for verdict in verdicts:
            emit(
                {
                    "事件": "判定",
                    "住院号": verdict.encounter_no,
                    "费用项目编码": verdict.fee_item_code,
                    "计费天数": verdict.billed_days,
                    "还原占床天数": verdict.restored_days,
                    "差值天数": verdict.diff_days,
                    "命中": verdict.hit,
                    "依据": verdict.basis_text,
                    "依据出处": verdict.basis_refs,
                }
            )
        for pending in pendings:
            emit(
                {
                    "事件": "拒判",
                    "住院号": pending["住院号"],
                    "费用项目编码": pending["费用项目编码"],
                    "数据状态": pending["数据状态"],
                    "原因": pending["拒判原因"],
                }
            )
        for row in dirty:
            emit(
                {
                    "事件": "脏行",
                    "文件": row.source_file,
                    "行号": row.row_no,
                    "原因": row.reason,
                    "说明": row.detail,
                }
            )
        emit(
            {
                "事件": "批次结束",
                "住院人数": len(restored),
                "判定条数": len(verdicts),
                "待确认条数": len(pendings),
                "脏行数": len(dirty),
            }
        )


def _render_plain(result: BatchResult, out_dir: Path) -> None:
    print(f"批次参考时点：{result.reference_time.isoformat()}")
    print(f"口径版本：{POLICY_VERSION}")
    print(f"住院人数：{len(result.restored)}　判定条数：{len(result.verdicts)}"
          f"　待确认条数：{len(result.pendings)}　脏行数：{len(result.dirty)}")
    print("")
    print("差异表：")
    for verdict in result.verdicts:
        flag = status_label("命中" if verdict.hit else "未命中")
        print(
            f"  {verdict.encounter_no}　{verdict.fee_item_name}　"
            f"计费 {verdict.billed_days:g} 天 / 还原 {verdict.restored_days:g} 天 / "
            f"差 {verdict.diff_days:+g} 天　{flag}"
        )
        print(f"    依据：{verdict.basis_refs}")
        print(f"    {verdict.basis_text}")
    if result.pendings:
        print("")
        print("待确认清单（不进写回清单）：")
        for pending in result.pendings:
            status = pending["数据状态"]
            print(
                f"  {pending['住院号']}　{pending['费用项目名称']}　"
                f"{status_label(status)}"
            )
            print(f"    原因：{pending['拒判原因']}")
    print("")
    print(f"导出包：{out_dir}")


def _render_rich(result: BatchResult, out_dir: Path) -> None:
    """终端差异表（主角屏）。颜色与符号一律走 theme 令牌，代码内不写裸色值。"""
    from rich.console import Console
    from rich.table import Table

    console = Console(highlight=False)
    title_style = rich_style("primary", bold=True)
    console.print(f"[{title_style}]住院按日计费天数核算 · 批次摘要[/]")
    console.print(f"批次参考时点 {result.reference_time.isoformat()}　口径版本 {POLICY_VERSION}")
    console.print(
        f"住院人数 {len(result.restored)}　判定条数 {len(result.verdicts)}　"
        f"待确认条数 {len(result.pendings)}　脏行数 {len(result.dirty)}"
    )

    table = Table(show_header=True, header_style=rich_style("primary", bold=True))
    table.add_column("住院号")
    table.add_column("费用项目")
    for numeric in ("计费天数", "还原占床天数", "差值"):
        table.add_column(numeric, justify="right")
    table.add_column("判定")
    table.add_column("依据出处")
    for verdict in result.verdicts:
        status = "命中" if verdict.hit else "未命中"
        table.add_row(
            verdict.encounter_no,
            verdict.fee_item_name,
            f"{verdict.billed_days:g}",
            f"{verdict.restored_days:g}",
            f"{verdict.diff_days:+g}",
            rich_markup(status_label(status), status_semantic(status)),
            verdict.basis_refs,
        )
    console.print(table)

    if result.pendings:
        pending_table = Table(show_header=True, header_style=rich_style("primary", bold=True))
        pending_table.add_column("住院号")
        pending_table.add_column("费用项目")
        pending_table.add_column("数据状态")
        pending_table.add_column("拒判原因")
        for pending in result.pendings:
            status = pending["数据状态"]
            pending_table.add_row(
                pending["住院号"],
                pending["费用项目名称"],
                rich_markup(status_label(status), status_semantic(status)),
                pending["拒判原因"],
            )
        console.print(pending_table)

    console.print(f"导出包已落盘：{out_dir}")


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(package_name="inpatient-bed-day", prog_name="bedday")
def main() -> None:
    """住院按日计费天数核算系统 —— 夜班日结后核算按日计费项目的天数差异。"""


@main.command()
@click.option(
    "--inbox",
    "inbox_dir",
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="护理站投递目录（bed-inbox/<日期>/），内含登记本 xlsx 与费用明细 csv",
)
@click.option(
    "--out",
    "out_dir",
    default="out",
    show_default=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="导出包输出目录",
)
@click.option(
    "--reference-time",
    default=None,
    help="批次参考时点（ISO8601）；缺省取本批费用明细最晚账期止当日 23:59:59",
)
@click.option("--plain", is_flag=True, help="纯文本输出，不使用终端表格排版")
def nightly(
    inbox_dir: Path,
    out_dir: Path,
    reference_time: str | None,
    plain: bool,
) -> None:
    """跑完一批：摄入 → 归一 → 切分 → 判定 → 落导出包。"""
    events, fee_lines, dirty, manifest = _collect_inputs(inbox_dir)
    reference = _reference_time(reference_time, fee_lines)
    result = _run_batch(inbox_dir, out_dir, reference, (events, fee_lines, dirty, manifest))

    if plain or not supports_color(sys.stdout):
        _render_plain(result, out_dir)
    else:
        _render_rich(result, out_dir)


@main.command(name="render-demo")
@click.option(
    "--plain",
    is_flag=True,
    help="纯文本输出，不着色；非 TTY 或 NO_COLOR 时自动降级",
)
@click.option(
    "--state",
    type=click.Choice(list(STATES)),
    default=READY,
    show_default=True,
    help="演示三态容器：加载 / 空 / 错",
)
@click.option(
    "--rows-per-page",
    default=12,
    show_default=True,
    type=int,
    help="差异表每页行数（表头随分页重复）",
)
def render_demo_cmd(plain: bool, state: str, rows_per_page: int) -> None:
    """打印三屏灰度骨架：批次摘要 / 差异表 / 依据片段。

    固定样例数据，只固定信息架构（每屏放什么、谁最显眼），不接真实批次。
    """
    render_demo(plain=plain, stream=sys.stdout, state=state, rows_per_page=rows_per_page)


# --------------------------------------------------------------------------
# 六命令（task 52）：ingest / nightly / reconcile / submit / export / explain
# nightly 与 render-demo 保持竖切版行为；下列五命令接完整编排层。
# --------------------------------------------------------------------------


def _invoke_orchestrator(inbox: Path, out: Path, reference_time: str | None, dry_run: bool):
    """调完整编排层；dry-run 只跑判定不落导出包与事实库。"""
    from .orchestrator import run_nightly

    if dry_run:
        # dry-run：只读输入 + 判定，不写导出包、不写事实库、不发提交
        events, fees, dirty, manifest = _collect_inputs(inbox)
        reference = _reference_time(reference_time, fees)
        by_enc: dict[str, list[OccupancyEvent]] = {}
        for event in events:
            by_enc.setdefault(event.encounter_no, []).append(event)
        verdicts, pendings, _ = _build_verdicts_compat(by_enc, fees, reference)
        click.echo(f"[dry-run] 差异 {len(verdicts)} 条 / 待确认 {len(pendings)} 条 / 脏行 {len(dirty)} 条；未落盘、未提交")
        return None
    return run_nightly(inbox, out, reference_time=reference_time)


def _build_verdicts_compat(by_enc, fees, reference):
    from .orchestrator import build_verdict_rows
    return build_verdict_rows(by_enc, fees, reference)


@main.command()
@click.option("--inbox", "inbox_dir", required=True, type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--out", "out_dir", default="out", show_default=True, type=click.Path(file_okay=False, path_type=Path))
@click.option("--source", type=click.Choice(["file_drop", "sql_view", "his_api", "all"]), default="file_drop", show_default=True)
@click.option("--dry-run", is_flag=True, help="只预览摄入结果，不落事实库")
@click.option("--plain", is_flag=True, help="纯文本输出")
def ingest(inbox_dir: Path, out_dir: Path, source: str, dry_run: bool, plain: bool) -> None:
    """摄入三形态取数，归一为带行级出处的事件并落事实库。"""
    try:
        if source in ("file_drop", "all"):
            from .adapters import FileDropAdapter

            adapter = FileDropAdapter(inbox_dir)
            # None 表示不按住院号过滤；传空串会被当成「只取住院号为空的行」。
            report = adapter.fetch_batch(None, None)
            click.echo(
                f"摄入[{source}]：有效 {report.summary['valid_rows']} 条 / "
                f"脏行 {report.summary['dirty_rows']} 条 / 失败文件 {report.summary['files_failed']} 个 "
                f"（{report.summary['status']}）"
            )
            if dry_run:
                click.echo("[dry-run] 未落事实库")
        else:
            click.echo(f"摄入[{source}]：需配置对应数据源凭据与连接参数（见 .env.example）", err=True)
    except Exception as exc:  # 数据源不可得 → 退出码 4
        click.echo(f"[EXIT_DATA_UNAVAILABLE] 摄入失败：{exc}", err=True)
        raise SystemExit(EXIT_DATA_UNAVAILABLE) from None


@main.command()
@click.option("--inbox", "inbox_dir", required=True, type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--out", "out_dir", default="out", show_default=True, type=click.Path(file_okay=False, path_type=Path))
@click.option("--reference-time", default=None)
@click.option("--dry-run", is_flag=True, help="只出差异预览，不落盘")
@click.option("--plain", is_flag=True, help="纯文本输出")
def reconcile(inbox_dir: Path, out_dir: Path, reference_time: str | None, dry_run: bool, plain: bool) -> None:
    """只核算差异、出导出包，不提交更正单。"""
    report = _invoke_orchestrator(inbox_dir, out_dir, reference_time, dry_run)
    if report is None:
        return
    click.echo(f"批次 {report.batch_id}：{report.summary['差异条数']} 条差异 / "
               f"{report.summary['口径待定数']} 条口径待定；未提交（reconcile 只出差异）")
    click.echo(f"导出包：{out_dir / report.batch_id}")


@main.command()
@click.option("--sheet", "sheet_path", required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="主管签署后的裁定回填表 xlsx")
@click.option("--batch-id", required=True, help="批次标识")
@click.option("--dry-run", is_flag=True, help="只做前置校验与请求预览，不发出提交请求")
@click.option("--plain", is_flag=True, help="纯文本输出")
def submit(sheet_path: Path, batch_id: str, dry_run: bool, plain: bool) -> None:
    """幂等提交费用更正单：回填 → 签署 → 前置校验 → 写回 HIS。"""
    from .config import get_credential, ConfigError
    from .workflow import (
        parse_adjudication_sheet, preflight_check, format_rejections,
        SubmitRejectedError, SubmitBlockedError,
    )

    # 解析回填表（未裁定/未签署/裁定人与签署人同一 → 校验问题）
    try:
        sheet = parse_adjudication_sheet(sheet_path)
    except Exception as exc:
        click.echo(f"[EXIT_REFUSED] 回填表解析失败：{exc}", err=True)
        raise SystemExit(EXIT_REFUSED) from None

    # 提交清单 = 认可差异 + 已签署（即裁定已完成）；转成 submit_batch 期望的 dict。
    # 回填表解析出的 Adjudication.state 固定为 detected（解析时还未落库），
    # 但能通过 submit_rows 筛选的行必然已裁定并签署，故推进到 adjudicated 态
    # 再交前置校验——这与状态机 detected→adjudicated 的合法迁移一致。
    from .workflow.state_machine import STATE_ADJUDICATED

    rows = [item.model_dump() for item in sheet.submit_rows]
    for row in rows:
        row["state"] = STATE_ADJUDICATED
    rejections = preflight_check(rows)
    if rejections:
        click.echo(format_rejections(rejections), err=True)
        raise SystemExit(EXIT_REFUSED)
    if not rows:
        click.echo("[EXIT_REFUSED] 无可提交行：需『认可差异』且已签署", err=True)
        raise SystemExit(EXIT_REFUSED)

    if dry_run:
        click.echo(f"[dry-run] {len(rows)} 行通过前置校验待提交；未发出任何提交请求")
        return

    # 凭据缺失 → 退出码 2
    try:
        get_credential("HIS_API_BASE_URL")
        get_credential("HIS_API_TOKEN")
    except ConfigError as exc:
        click.echo(f"[EXIT_CONFIG] {exc}", err=True)
        raise SystemExit(EXIT_CONFIG) from None

    from .workflow import SubmitClient, submit_batch
    from .facts.store import FactStore
    from .workflow.state_machine import StateMachine

    client = SubmitClient()
    store = FactStore()
    sm = StateMachine(store)
    try:
        result = submit_batch(client, store, sm, rows, batch_id)
        click.echo(f"提交完成：成功 {len(result.succeeded)}/{len(rows)} 行；"
                   f"跳过 {len(result.skipped)} / 失败 {len(result.failed)} 行；批次 {batch_id}")
    except (SubmitRejectedError, SubmitBlockedError) as exc:
        click.echo(f"[EXIT_REFUSED] 提交被阻断：{exc}", err=True)
        raise SystemExit(EXIT_REFUSED) from None
    finally:
        client.close()
        store.close()


@main.command(name="export")
@click.option("--inbox", "inbox_dir", required=True, type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--out", "out_dir", default="out", show_default=True, type=click.Path(file_okay=False, path_type=Path))
@click.option("--reference-time", default=None)
@click.option("--dry-run", is_flag=True)
@click.option("--plain", is_flag=True)
def export_cmd(inbox_dir: Path, out_dir: Path, reference_time: str | None, dry_run: bool, plain: bool) -> None:
    """重新打包：从投递数据重建完整导出包（六类文件 + 摘要六数）。"""
    report = _invoke_orchestrator(inbox_dir, out_dir, reference_time, dry_run)
    if report is None:
        return
    click.echo(f"导出包：{out_dir / report.batch_id}")
    for name, path in report.package_paths.items():
        click.echo(f"  {name}: {path.name}")


@main.command()
@click.argument("row_id")
@click.option("--index", "index_path", default=None,
              type=click.Path(exists=False, dir_okay=False, path_type=Path),
              help="导出包的 source-index.csv；省略时自动查找 out/ 下最近的索引")
@click.option("--root", default="tests/samples/bed-inbox/demo-day", show_default=True,
              type=click.Path(exists=False, path_type=Path), help="原始文件所在根目录")
@click.option("--plain", is_flag=True)
def explain(row_id: str, index_path: Path | None, root: Path, plain: bool) -> None:
    """按行ID展开依据：判定 → 单据行号 → 原始文件行，并可反向追溯。"""
    from .explain import EvidenceTrace, SourceIndex, SourceIndexError, read_source_line
    from .models import BasisRef

    if index_path is None:
        candidates = sorted(Path("out").glob("**/source-index.csv"),
                            key=lambda p: p.stat().st_mtime_ns, reverse=True)
        index_path = candidates[0] if candidates else Path("out/source-index.csv")
    if not index_path.is_file():
        click.echo(f"[EXIT_DATA_UNAVAILABLE] 出处索引不存在：{index_path}；先跑 nightly/reconcile/export 生成导出包", err=True)
        raise SystemExit(EXIT_DATA_UNAVAILABLE)

    index = SourceIndex(root=root)
    grouped: dict[str, list[BasisRef]] = {}
    with index_path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            ref = BasisRef(
                source_file=row.get("来源文件", ""),
                row_no=int(row.get("行号") or 0),
                field=row.get("字段", ""),
                excerpt=row.get("原文片段", ""),
            )
            grouped.setdefault(row.get("行ID", ""), []).append(ref)
    for row_id_key, refs_for_row in grouped.items():
        index.add(row_id_key, refs_for_row)
    refs = index.forward(row_id)
    if not refs:
        click.echo(f"未找到行 {row_id} 的出处索引（索引：{index_path}）", err=True)
        raise SystemExit(EXIT_DATA_UNAVAILABLE)
    trace = EvidenceTrace(
        row_id=row_id, verdict="见差异表", rule_id="R1",
        basis_clause="第38条第3项", refs=refs,
    )
    click.echo(trace.render())
    click.echo("原文回显：")
    for ref in refs:
        try:
            line = read_source_line(ref.source_file, ref.row_no, root=root)
            click.echo(f"  {ref.source_file}#{ref.row_no}: {line}")
        except SourceIndexError as exc:
            click.echo(f"  {ref.source_file}#{ref.row_no}: [无法读取原文｜{exc.code}] 固化片段：{ref.excerpt}")


if __name__ == "__main__":  # pragma: no cover
    main()
