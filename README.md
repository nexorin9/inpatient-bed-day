# 住院按日计费天数核算系统

> 夜班日结后把护理站登记本与 HIS 费用明细跑一遍，拿到逐人的按日计费天数差异表——每条写明该计几天、实算几天、差几天，并指回是入科单第几行还是外出登记第几行；护士长回填裁定、主管签署后，把《费用更正单》幂等写回 HIS。

住院收费处每天要核对按日计费项目（床位费、监护费……）的收费天数：HIS 记了多少天，
病人实际在床几天。现在这件事靠人工翻入出转记录、外出登记、费用明细三处，
逐人逐行对，十几分钟一个人，还容易漏、还不留痕。

本系统把这三处材料归到一起，还原「当时那版」占床天数，与 HIS 的计费天数求差，
产出可以直接交给护士长回填、主管签署、再回写 HIS 的差异表。

**改的是钱，不是清单。**

---

## 适用场景 / 目标岗位

| 岗位 | 什么时候用 | 得到什么 |
|---|---|---|
| 住院收费处结算审核岗 | 夜班日结后，每晚一批 15–30 名住院 | 逐人差异表：该计几天、实算几天、差几天，每条带单据行号 |
| 病区护士长 | 差异行提示两份单据说法不一致、或口径待定时 | 待确认清单：哪一行要裁定、缺什么依据，裁定结论回填在导出包里 |
| 收费处主管 | 提交费用更正单之前 | 已裁定且已签署的差异行清单与签署栏 |
| 财务科 / 医保办 | 次日对账、年度抽查 | 同一份导出包即对账底稿与迎检证据，含运行审计与依据出处 |

## 能力要点

- **把逐人翻三处单据的人工核对压成一条命令**：一批 15–30 名住院一次跑完，差异表直接落盘，不用再开三个系统对照着看。
- **每条差异都能点回原始行**：不只告诉你差几天，还告诉你按哪张单据的哪一行改——`登记本#3 | 登记本#4 | 费用明细#2`。
- **判定带文号与条款**：结论引用《医疗保障基金使用监督管理条例》（国务院令第735号）第38条第3项与医保违规负面清单 §3.3，不是只给一个结论标签。
- **不确定就不下结论**：口径没有院内书面确认、或证据不足时**拒判**进待确认清单，不把可能合规的住院判成违规，也不把差异悄悄抹成 0。
- **手工台账的脏样子照样吃得下**：两行合并表头、合并单元格、GB18030 编码、「3月5日下午」这类相对时间、漏填行与重复导出行都逐条处理并留痕。
- **写回 HIS 是幂等的**：同一行重复提交拿到同一个单号，不会二次冲正。

## 快速开始

### 依赖

- Python ≥ 3.10
- 无需数据库、无需常驻服务、无对外端口
- HIS 侧：开放接口只读账号 + 写回账号（读侧也可先只用「目录投递」形态，见「对接现有系统」）

### 安装

```bash
cd inpatient-bed-day
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
```

### 配置

复制 `.env.example` 为 `.env` 并按院内实际填写；凭据只从环境变量读取，源码内不硬编码。

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `HIS_API_BASE_URL` | 空 | HIS 开放接口基址，读床位事件流与写费用更正单共用 |
| `HIS_API_TOKEN` | 空 | HIS 访问令牌，出站请求用 `Authorization: Bearer` 携带 |
| `MODEL_BASE_URL` | 空 | OpenAI 兼容端点基址（院内自建端点亦可），须以 `/v1` 结尾 |
| `MODEL_API_KEY` | 空 | 模型访问密钥 |
| `MODEL_NAME` | 空 | 模型名 |
| `MODEL_TIMEOUT_SECONDS` | `30` | 单次模型调用超时（秒） |
| `BEDDAY_REFERENCE_TIME` | 空 | 批次参考时点（出账口径时点）；留空则取本批费用明细最晚账期止当日 23:59:59 |
| `BEDDAY_REFERENCE_TZ` | `+08:00` | 批次参考时区，院内默认东八区 |

### 构建与验证

```bash
# 1. 竖切回归：真实形态投递文件 → 带依据的判定 → 落盘产物
python3 -m pytest tests/test_vertical_slice.py -q

# 2. 跑一遍演示批次，看导出包
python3 -m inpatient_bed_day.cli nightly --inbox tests/samples/bed-inbox/demo-day --out out/

# 3. 看差异表
head -3 out/verdicts.csv
```

### 主命令速查

```bash
bedday nightly --inbox bed-inbox/2026-03-13 --out out/   # 跑完一批：摄入→归一→切分→判定→落导出包
bedday nightly --help                                     # 查看全部参数
python3 -m pytest tests/ -q                               # 跑回归
```

**定时触发**（批处理守护形态：跑完即退出，产品内不含常驻调度器）：

```bash
# cron：每天 01:30 跑前一夜的日结批次
30 1 * * * cd /opt/bedday && /opt/bedday/.venv/bin/bedday nightly \
         --inbox /data/bed-inbox/$(date -d yesterday +\%F) --out /data/out/$(date +\%F)
```

```powershell
# Windows 任务计划：每日 01:30
bedday nightly --inbox D:\bed-inbox\%DATE:~-1,0% --out D:\out
```

## 命令 / API / 配置说明

### 关键配置项

见上文「快速开始 → 配置」表。另有两项运行期口径参数用于本轮未确认的院内口径
（`T-1` 跨零点如何拆、`T-2` 外出请假是否占床计费、`T-3` 转科当日归属、`T-4` 借用床是否计费）：
相关差异行一律标 `口径待定`，**不进写回清单**，待院内书面确认后由配置开关接管，代码不改。

### CLI 子命令 / 接口端点

| 命令或路径 | 用途 | 关键参数 |
|------------|------|----------|
| `bedday nightly` | 跑完一批：摄入 → 归一 → 按零点切分 → 判定 → 落导出包 | `--inbox` 投递目录（必填）、`--out` 导出包目录、`--reference-time` 批次参考时点、`--plain` 纯文本输出 |
| `bedday render-demo` | 打印终端三屏骨架：批次摘要 / 差异表 / 依据片段（固定样例数据，只看信息架构） | `--plain` 无色纯文本、`--state ready\|loading\|empty\|error` 演示三态容器、`--rows-per-page` 差异表每页行数（表头随分页重复） |
| `bedday ingest` | 只摄入三形态数据并落事实库，不出差异 | `--inbox` 投递目录（必填）、`--source file_drop\|sql_view\|his_api\|all`、`--dry-run` 只预览不落库 |
| `bedday reconcile` | 只核算差异并出导出包，不提交更正单 | `--inbox`（必填）、`--out`、`--reference-time`、`--dry-run` 只预览不落盘 |
| `bedday submit` | 幂等提交《费用更正单》回 HIS | `--sheet` 签署后的回填表 xlsx（必填）、`--batch-id`（必填）、`--dry-run` 只校验预览不发出请求 |
| `bedday export` | 从投递数据重新打包完整导出包（六类文件 + 摘要六数） | `--inbox`（必填）、`--out`、`--reference-time`、`--dry-run` |
| `bedday explain <row_id>` | 按行号双向展开：判定 → 单据行号 → 原始文件行 | `--root` 原始文件根目录；文件被覆盖时回退到固化的原文片段 |
| `GET {HIS_BASE_URL}/api/v1/inpatient-encounters/{encounter_no}/bed-occupancy` | 读 HIS 床位事件流（分页游标） | `Authorization: Bearer $HIS_API_TOKEN`；`from` / `to` 查询窗；缺凭据报 `CONFIG_MISSING_CREDENTIAL` |
| `POST {HIS_BASE_URL}/api/v1/fee-day-corrections` | 写回《费用更正单》（真实出站路径） | `Authorization: Bearer $HIS_API_TOKEN`、`Idempotency-Key: sha256(encounter_no\|fee_item_code\|period_start)`；业务拒绝与 4xx 不重试 |

### 错误与降级

| 场景 | 表现 | 处理方式 |
|------|------|----------|
| 投递目录里的表解析失败 | 该文件其余文件照常处理 | 单文件失败隔离，原因与排查建议记入脏行清单，不中断同批 |
| 文件编码非 UTF-8 | 按 UTF-8 → GB18030 → GBK 逐级解码 | 命中即用；三级都解不出则报 `ADAPTER_ENCODING_UNKNOWN`，**不允许乱码入库** |
| 缺关键列（住院号 / 登记类型 / 计费天数） | 该行进脏行清单 | 不进主表；住院号缺失的行按实体锚规则**拒绝合并**，绝不按姓名匹配 |
| 重复导出行 | 与已有行内容重复 | 只留最早出现的一行，其余记入脏行清单并注明与第几行重复 |
| 相对时间表述（如「3月5日下午」） | 时刻置空，原文留在相对时间字段 | 标 `unparsed`；该住院**拒判**进待确认清单，不臆测日期、不猜不改数 |
| 末行未出院（开口区间） | 按批次参考时点截断 | 标暂算，**不进写回清单** |
| 口径未经院内书面确认 | 相关差异行标 `口径待定` | 拒判进待确认清单，由护士长裁定后再走签署流程 |
| HIS 接口超时 / 凭据失效 | 该住院标 `data_unavailable` | **不判差异**；不自动重试凭据失效，明确提示检查令牌与数据权限 |
| 模型不可达 | 整批标 `MODEL_DEGRADED` | 全部文本段进 unparsed 表，`submit` 拒绝执行并返回非 0 退出码，**业务状态不被推进** |

### 对接现有系统

**读侧三形态，产出同一个内部结构**（换院内取数形态不改内核）：

| 形态 | 现场 | 字段与协议 | 凭据 |
|---|---|---|---|
| 数据库视图 / 只读 SQL | HIS 的 `V_INPATIENT_BED_OCCUPANCY` | 按住院号 + 日期窗参数化查询；库编码 GBK | 只读账号，`HIS_API_BASE_URL` + `HIS_API_TOKEN` |
| 文件投递 | 护理站把登记本放进 `bed-inbox/<YYYY-MM-DD>/` | xlsx / csv；两行合并表头、合并单元格、GB18030 | 无（文件投递不需要凭据） |
| 正式接口 | HIS 开放接口 | `GET {HIS_BASE_URL}/api/v1/inpatient-encounters/{encounter_no}/bed-occupancy?from=&to=`，Bearer 鉴权、分页游标 | `HIS_API_TOKEN` |

**写侧**：只写《费用更正单》
`POST {HIS_BASE_URL}/api/v1/fee-day-corrections`，请求体含
`encounter_no / fee_item_code / fee_item_name / period_start / period_end /
billed_days / restored_days / diff_days / basis_refs[] / adjudication{} / batch_id`，
回执 `correction_no / status / accepted_days / reason` 落审计。**不改 HIS 原始床位与费用数据。**

**凭据一律读环境变量**，源码与导出包内不含密钥；脱敏替身只出现在 `tests/` 数据层，
不是最终对接方式。

## 典型场景

### 场景 1：收费处夜班日结后跑一批

1. 护理站把当天登记本放进 `bed-inbox/2026-03-13/`，HIS 把费用明细导出到同一目录；
2. 收费处结算审核岗跑一条命令；
3. 拿到差异表：每条写明该计几天、实算几天、差几天，并指回是入科单第几行还是外出登记第几行。

```bash
bedday nightly --inbox bed-inbox/2026-03-13 --out out/2026-03-13
head -3 out/2026-03-13/verdicts.csv
```

### 场景 2：护士长在导出包里回填裁定

1. 差异表里带「口径待定 / 证据不足」的行，说明两份单据说法不一致或某段时间没写清；
2. 护士长在导出包的裁定回填列里填「裁定人 / 结论 / 说明」，主管在签署列签字；
3. 结论非「认可差异」或未签署的行，**不会**进入提交清单。

```bash
# 导出包中的裁定回填表与待确认清单（Phase 4 后续 task 补齐：裁定回填表生成与解析）
less out/2026-03-13/pending.csv
```

### 场景 3：主管签署后由下一轮提交写回 HIS

1. 下一轮批处理读取已回填并签署的导出包；
2. 只提交「认可差异且已签署」的行；
3. 同一行重复提交拿到同一个单号，不会二次冲正。

```bash
# 幂等提交《费用更正单》回 HIS（Phase 4 后续 task 补齐：幂等写回与回执解析）
bedday submit --package out/2026-03-13
```

## 输出样例

### 差异表 `out/verdicts.csv`

脱敏样例（演示批次，住院号为占位串）：

| 行号 | 住院号 | 费用项目 | 计费天数 | 还原占床天数 | 差值天数 | 判定 | 依据行号 |
|---|---|---|---|---|---|---|---|
| 1 | ENC-DEMO-001 | 床位费（按日） | 13 | 10 | 3 | 命中 | 登记本#3 \| 登记本#4 \| 费用明细#2 |
| 2 | ENC-DEMO-001 | 监护费（按日） | 11 | 10 | 1 | 命中 | 登记本#3 \| 登记本#4 \| 费用明细#3 |

完整列：`行号 / 住院号 / 费用项目编码 / 费用项目名称 / 账期起 / 账期止 / 计费天数 /
还原占床天数 / 差值天数 / 判定 / 违规类型 / 判定依据 / 依据条款 / 依据出处 /
依据行号 / 依据文件 / 依据原文 / 口径版本 / 批次参考时点 / 数据状态`。

### 待确认清单 `out/pending.csv`

口径待定或证据不足的行进这里，**不进写回清单**：

```csv
住院号,费用项目编码,费用项目名称,账期起,账期止,计费天数,暂算占床天数,数据状态,拒判原因,依据出处,依据行号,口径版本,批次参考时点
ENC-DEMO-002,FI-DEMO-MON,监护费（按日）,2026-03-02,2026-03-08,7,8,证据不足,外出/归返记录含未解析的相对时间表述（3月5日下午@第6行）,…,…,policy-2026.11-r1,…
```

### 脏行清单 `out/dirty-rows.csv`

```csv
文件,行号,原因,说明
外出请假与借用床登记.xlsx,9,缺关键列,住院号为空（登记类型=入科），按实体锚规则拒绝合并
外出请假与借用床登记.xlsx,10,重复导出行,与第 3 行内容重复，保留最早出现的一行
```

### 运行审计 `out/run-audit.jsonl`

每行一条事件：批次开始（口径版本 + 天数口径）、输入清单（文件名 + sha256 + 字节数）、
还原结果（占床天数 + 占床日清单）、判定（三个天数 + 依据 + 出处）、拒判（原因）、
脏行、批次结束（六项计数）。

### 终端输出

```
批次参考时点：2026-03-13T23:59:59+08:00
口径版本：policy-2026.11-r1
住院人数：3　判定条数：2　待确认条数：1　脏行数：2

差异表：
  ENC-DEMO-001　床位费（按日）　计费 13 天 / 还原 10 天 / 差 +3 天　命中
    依据：外出请假与借用床登记.xlsx#3(入科时刻); 外出请假与借用床登记.xlsx#4(出院时刻); 床位费明细.csv#2(计费天数)
    依据：《医疗保障基金使用监督管理条例》（国务院令第735号）第38条第3项；医保违规负面清单 §3.3「按日计费项目收费数量大于实际住院天数」
```

## 概念 / 实测对照

### 视觉目标

结构化视觉目标卡见 [`docs/concepts/visual-target.md`](docs/concepts/visual-target.md)：
三个状态（起始态 / 首个可用瞬间 / 成形态）、配色语义、字体与信息层级、留白密度，
以及**必须可达的约束**（不引图表库、不用 emoji 当图标、非 TTY 自动降级为纯文本）。
本轮运行环境不具备图像生成能力，因此**不伪造概念图**，只保留目标卡。

### 实测证据

以下截图全部由真实终端会话跑出（`scripts/capture_screenshots.py`，
`BEDDAY_FORCE_COLOR=1 COLUMNS=140`，截图前全量回归与金标准混淆矩阵均通过），
非设计稿、非概念图：

| 截图 | 真实内容 |
|---|---|
| ![批次摘要屏](docs/screenshots/01-batch-summary.png) | 批次摘要 + 差异表满数据 + 依据片段三屏，命中行红／未命中行绿 |
| ![差异表满数据](docs/screenshots/02-diff-table-full.png) | 差异表逐条差值与依据行号 |
| ![依据片段](docs/screenshots/03-evidence.png) | 判定 → 单据行 → 原始文件行的出处链与四时间窗 |
| ![加载态](docs/screenshots/04-loading-state.png) | 三屏加载态容器（现状 + 下一步） |
| ![空态](docs/screenshots/05-empty-state.png) | 三屏空态与行动入口 |
| ![错态](docs/screenshots/06-error-state.png) | 三屏错态与排查建议 |
| ![夜班跑批](docs/screenshots/07-nightly-verdicts.png) | `bedday nightly` 真实终端回显 |
| ![差异表片段](docs/screenshots/08-verdict-csv.png) | 真实导出的差异表内容 |

> **诚实标注**：视觉目标是 `docs/concepts/visual-target.md` 的结构化卡片，
> 实测证据是 `docs/screenshots/` 的真实终端截图。目标描述**排版意图**，
> 实测反映**当前实现**——两者在视觉细节上必然有差距（截图的等宽字体渲染与
> 目标卡的间距描述不完全等同），此处只如实并列，**不用事后效果图抹平差异**。

## 架构与数据流

```
 护理站登记本 xlsx          HIS 费用明细 csv           HIS 只读视图 / 开放接口
（两行表头·合并单元格）      （GB18030 编码导出）          （本轮后续任务接入）
        │                        │                              │
        └──────────────┬─────────┴──────────────┬───────────────┘
                       ▼                        ▼
              ingest_xlsx.py            adapters/（三形态统一契约
              归一为 OccupancyEvent        fetch(encounter_no, window)）
              （带 source_file/row_no/field 行级出处）
                       │
                       ▼
              timeline.py：按零点切分 → 还原占床天数
              （口径 policy-2026.11-r1，未确认口径 → 拒判）
                       │
          ┌────────────┴────────────┐
          ▼                         ▼
   rules.py：R1 判定            拒判 → pending.csv
   （带文号与条款）              （口径待定 / 证据不足）
          │
          ▼
   verdicts.csv（差异表）+ dirty-rows.csv（脏行）+ run-audit.jsonl（审计）
          │
          ▼  护士长回填裁定 → 主管签署
   submit：幂等提交《费用更正单》回 HIS（Idempotency-Key 防二次冲正）
```

### 关键不变量

- **住院号是唯一实体锚**：缺失或重复一律拒绝合并，绝不按姓名匹配；床号与病区码不得作主键（转科即变）。
- **取事实是纯过滤**：按出账时点取当时那版占床事实（`valid_at ≤ on < invalid_at`），不经模型，结论可复现。
- **判定只用确定性规则**：R1/R2 属医保负面清单明列的「数据可比对型」，模型只负责把自由文本变成可核对的候选事件，不参与违规定性。
- **拒判不下结论**：口径待定 / 证据不足 / 字段缺失 / 住院号重复四类一律进待确认清单，不得降级成「没问题」。
- **幂等键固定**：`sha256(encounter_no|fee_item_code|period_start)`，同一行重复提交返回同一单号，不产生第二次冲正。
- **失败不静默改数据**：接口超时、编码异常、模型不可达时只标记不推进；降级批次零写回。

## 安全与合规边界

- 本产品只做**费用天数核算与差异提示**，不出具诊断或治疗建议，不生成临床文书，不代签任何结论。
- 判定依据引用公开的医保监管条款；口径未经院内书面确认的差异一律拒判，不进写回清单，须经护士长裁定与主管签署后才写回。
- 不采集患者姓名、身份证号等身份信息；**住院号是唯一实体锚**，缺失或重复时拒绝合并而非按姓名匹配。
- 凭据只从环境变量读取，源码与导出包内不含密钥；导出包按批次分区，可按院内要求留存与销毁。
- 写回 HIS 只写《费用更正单》，**不改 HIS 原始床位与费用数据**。

## 验收与自检

| 验收项 | 命令 | 期望结果 |
|--------|------|----------|
| 依赖安装 | `pip install -e .` | 安装成功，`bedday` 命令可用 |
| 竖切跑通 | `python3 -m inpatient_bed_day.cli nightly --inbox tests/samples/bed-inbox/demo-day --out out/` | `out/verdicts.csv` 生成，含 2 行判定，每行带 计费天数 / 还原占床天数 / 差值天数 / 依据行号 |
| 依据可溯源 | `head -2 out/verdicts.csv` | 判定依据含「第38条第3项」与「按日计费项目收费数量大于实际住院天数」；依据出处指回 `登记本#3`、`费用明细#2` |
| 拒判不误判 | `cat out/pending.csv` | `ENC-DEMO-002` 在待确认清单（数据状态=证据不足），**不**出现在 `verdicts.csv` |
| 脏行隔离 | `cat out/dirty-rows.csv` | 缺关键列 1 条（住院号漏填）、重复导出行 1 条，均注明行号 |
| 编码回退 | `python3 -m pytest tests/test_vertical_slice.py -q` | 7 passed；GB18030 费用明细读出后生僻字不乱码 |
| 相对时间不臆测 | `python3 -m pytest tests/test_vertical_slice.py -q` | 「3月5日下午」时刻置空、原文留档、标 `unparsed`，不产生臆测日期 |
| 中文不乱码 | `head -1 out/verdicts.csv` | 中文正常（导出包以 `utf-8-sig` 写出，Excel 双击可读） |
| 定时触发 | `crontab -l` | 夜班日结后一条定时任务，跑完即退出无常驻进程 |

## 项目结构

源码在 `src/inpatient_bed_day/`，分为 `adapters/`（三形态取数）、`extract/`（文本抽取）、
`facts/`（时点内核与规则）、`workflow/`（裁定与写回）、`export/`（导出包）、
`render/`（终端渲染）六个子包，另有 `config.py` / `models.py` / `orchestrator.py` /
`explain.py` 四个共享模块。脚本在 `scripts/`，实测证据在 `reports/`。

完整目录树与逐文件职责见 [`docs/architecture.md`](docs/architecture.md)。

## License

MIT

---

## 关注我们

欢迎扫码关注公众号，获取项目更新与交流加群：

![关注我们](qrcode.jpg)