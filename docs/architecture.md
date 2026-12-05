# 架构与目录结构

本文是 README「项目结构」一节的外移详情，逐文件说明职责。README 只保留速查入口。

## 目录树

```
inpatient-bed-day/
├── README.md                     # 产品说明：安装 → 配置 → 使用 → 验证
├── requirements.txt              # 运行期与开发期依赖清单
├── pyproject.toml                # 包元数据与 bedday 命令入口
├── .env.example                  # 凭据与端点占位（.env 不入库）
├── .gitignore                    # 排除凭据、缓存、运行时产物
├── qrcode.jpg                    # 关注公众号二维码
├── docs/
│   ├── DESIGN.md                 # 设计说明
│   ├── architecture.md           # 本文件
│   ├── concepts/visual-target.md # 结构化视觉目标卡（三态 / 配色 / 层级 / 约束）
│   └── screenshots/              # 真实终端截图（任务 55 采集，png + txt）
├── design-system/                # 设计令牌（tokens.css / tokens.json，唯一真源）
├── scripts/
│   ├── build_gold_matrix.py      # 金标准混淆矩阵（任务 11/43）
│   ├── capture_screenshots.py    # 真实终端截图采集（任务 55）
│   ├── fetch_public_datasets.py  # 公开数据集取数脚本
│   └── run_benchmark.py          # 人工基线对照 benchmark（任务 14）
├── reports/                      # 实测证据：gold-matrix / benchmark / scale-perf / parity / datasets-check
├── src/inpatient_bed_day/
│   ├── __init__.py               # 包入口与版本号
│   ├── config.py                 # ${VAR} 展开、凭据位、T-1…T-4 版本化口径配置
│   ├── models.py                 # 共享契约：OccupancyEvent / FeeLine / Fact / BasisRef / Adjudication / Correction / DirtyRow
│   ├── ingest_xlsx.py            # 取数：护理站登记本 xlsx + GB18030 费用明细 csv
│   ├── theme.py                  # 设计令牌唯一取值口（终端着色与导出底纹共用语义四色）
│   ├── explain.py                # 行级出处索引：正向追溯与反向定位
│   ├── orchestrator.py           # nightly 编排：摄入 → 归一 → 还原 → 判定 → 导出
│   ├── cli.py                    # click 入口：nightly / ingest / reconcile / submit / export / explain / render-demo
│   ├── adapters/                 # 三形态取数统一契约
│   │   ├── base.py               # fetch(encounter_no, window) → OccupancyEvent
│   │   ├── sql_view.py           # HIS 只读视图
│   │   ├── file_drop.py          # 文件投递
│   │   ├── his_api.py            # HIS 开放接口
│   │   └── merge.py              # 跨形态归并去重
│   ├── extract/                  # 自由文本 → 可核对候选事件
│   │   ├── gateway.py            # 单一 OpenAI-compatible ModelGateway
│   │   ├── schema.py             # 结构化输出契约
│   │   ├── pipeline.py           # 抽取流水线
│   │   ├── relative_time.py      # 相对时间识别（不臆测）
│   │   ├── confidence.py         # 置信度与拒判信号
│   │   ├── conflict.py           # 事实冲突检测
│   │   └── audit.py              # 抽取审计
│   ├── facts/                    # 时点内核与确定性规则
│   │   ├── store.py              # SQLite 事实库（六业务表 + 口径表 + 时间窗索引）
│   │   ├── timeline.py           # 跨零点切分、重叠归并、开口区间、还原占床天数
│   │   ├── policy.py             # 事件类型 → 未确认口径项（T-2/T-3/T-4）
│   │   └── rules.py              # R1/R2/R5 判定、拒判分类、混淆矩阵
│   ├── workflow/                 # 裁定状态机与幂等写回
│   │   ├── state_machine.py      # detected → pending → adjudicated → submitted → accepted/rejected
│   │   ├── adjudication.py       # 裁定记录
│   │   ├── guard.py              # 写回前置门禁（口径待定拦截）
│   │   ├── submit.py             # Idempotency-Key 幂等提交
│   │   └── receipt.py            # 回执归一
│   ├── export/                   # 导出包
│   │   ├── sheets.py             # csv/xlsx 双份、冻结表头、语义底纹、数字右对齐
│   │   └── package.py            # 六类文件 + 首页口径说明 + 运行摘要六数
│   └── render/                   # 终端渲染
│       ├── rich_view.py          # truecolor Console（非 TTY 降级）
│       ├── screens.py            # 批次摘要 / 差异表 / 依据片段
│       ├── states.py             # 加载 / 空 / 错三态容器
│       ├── enhance.py            # 七态打磨：进度、空态行动、错态错误码、焦点、禁用
│       ├── plain.py              # 无 ANSI 纯文本
│       ├── demo.py               # 演示渲染
│       └── samples.py            # 样例数据
└── tests/
    ├── samples/
    │   ├── build_demo_day.py     # 生成真实形态样例（可重跑，产物确定）
    │   └── bed-inbox/demo-day/   # 演示批次：登记本 xlsx + 费用明细 csv（GB18030）
    ├── gold/                     # 金标准夹具（人工标注，63 例）
    ├── stress/                   # 压力集（生成数据，不参与通过判定）
    ├── datasets/                 # 公开数据集核验
    ├── test_vertical_slice.py    # 竖切回归：读入 → 判定 → 产物 → 拒判 → 脏行
    └── test_render.py            # 三屏骨架回归：三屏齐备 / 无色降级 / 着色语义
```

## 分层原则

1. **取数层只归一，不判定**：`adapters/` 把 SQL 视图、文件投递、HIS 接口三种形态统一成
   `OccupancyEvent`，跨形态归并去重后交给内核；业务层不感知厂商 SDK。
2. **抽取层不碰违规定性**：`extract/` 只把自由文本变成可核对候选事件，保留行级出处
   (`source_file + row_no + field + excerpt`)，相对时间无法解析时标 `unparsed` 而非猜测。
3. **内核只用确定性规则**：`facts/` 按出账时点纯过滤四时间窗事实，判 R1/R2/R5；
   判定模式下未确认口径记入 `pending_conventions`，不下 hit/no_hit 硬结论。
4. **门禁与判定分离**：`workflow/guard.py` 在写回前拦截口径待定与证据不足行；
   判定内核本身可以给出 hit/no_hit，但不能绕过门禁直接写回。
5. **渲染只读令牌**：`theme.py` 是颜色唯一读取口，`design-system/default/tokens.json`
   是真源；终端与 xlsx 导出共用语义四色，非 TTY / `NO_COLOR` / `--plain` 自动降级。
