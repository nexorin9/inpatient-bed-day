# 设计令牌与视觉基线

> 住院按日计费天数核算系统只有一个主角屏：**逐人差异表**。终端（rich）把它打印出来，
> 导出包（xlsx）把它交出去给护士长与财务科。两个面必须长得像同一个系统 ——
> 所以颜色、字号、间距、圆角、动效时长只存在一份：`design-system/default/tokens.json`。

- 硬约束：`uis/UI_BASELINE.md`
- 令牌真源：`design-system/default/tokens.json`（机器可读）→ `tokens.css`（人读）
- 代码唯一取值口：`src/inpatient_bed_day/theme.py`（**不散写色值**）
- 机检：`python3 cf_ui_ref.py --audit .`（error 必须为 0）

---

## 1. 令牌表

### 1.1 语义四色（正常 / 警告 / 错误 / 信息）

| 语义 | 令牌 | 值 | 场景 | 终端符号 |
|------|------|----|------|----------|
| 错误 | `--color-danger` | `#B42318` | 命中违规、必须处理 | `×` |
| 警告 | `--color-warning` | `#B54708` | 待确认、口径待定、证据不足 | `▲` |
| 正常 | `--color-success` | `#067647` | 未命中、已闭环 | `√` |
| 信息 | `--color-info` | `#175CD3` | 暂算、说明、依据出处 | `■` |

语义四色**只做状态用**，不得挪作装饰色；全项目语义色总数 ≤ 5（含主色）。
浅底（导出 xlsx 底纹）另立令牌：`--tint-danger #FEF3F2` / `--tint-warning #FFFAEB` /
`--tint-success #ECFDF3` / `--tint-info #EFF8FF`。

### 1.2 中性灰阶与主色

| 角色 | 令牌 | 值 |
|------|------|----|
| 主色（机构识别色，深蓝） | `--color-primary` | `#1E3A5F` |
| 主色按下态 | `--color-primary-strong` | `#16304E` |
| 主色上文字 | `--color-on-primary` | `#FFFFFF` |
| 页面底 | `--color-background` | `#F7F8F8` |
| 卡片底 | `--color-card` | `#FFFFFF` |
| 表头底 | `--color-surface` | `#F1F3F5` |
| 正文 | `--color-foreground` | `#1A1F24` |
| 次要文字（说明 / 时间 / 来源） | `--color-muted-foreground` | `#5B6670` |
| 占位与禁用文字 | `--color-placeholder` | `#98A2AC` |
| 分隔线（1px hairline） | `--color-border` | `#E3E7EA` |
| 焦点环 | `--color-ring` | `#1E3A5F` |

正文对比度 ≥ 4.5:1（`#1A1F24` on `#F7F8F8` ≈ 14:1；`#5B6670` on `#F7F8F8` ≈ 5.5:1；
四个语义色 on `#FFFFFF` 均 ≥ 5.4:1）。

### 1.3 字体

| 令牌 | 值 | 用途 |
|------|----|------|
| `--font-sans` | `-apple-system, BlinkMacSystemFont, "PingFang SC", "HarmonyOS Sans SC", "Source Han Sans SC", "Microsoft YaHei", system-ui, sans-serif` | 全部中文正文与表格 |
| `--font-mono` | `ui-monospace, "SF Mono", Menlo, Consolas, "Courier New", monospace` | 天数、金额、计数的等宽对齐 |

字体一律走**中文系统字体栈**，院内网通常出不去，**不加载任何联网字体**。

### 1.4 字号阶梯与行高

| 令牌 | 值 | 用途 |
|------|----|------|
| `--text-2xs` | `0.6875rem`（11px） | 单位、辅助标记 |
| `--text-xs` | `0.75rem`（12px） | 表头、标签、辅助说明 |
| `--text-sm` | `0.8125rem`（13px） | 表格正文、紧凑列表 |
| `--text-base` | `0.875rem`（14px） | 正文、按钮 |
| `--text-lg` | `1rem`（16px） | 区块标题 |
| `--text-xl` | `1.25rem`（20px） | 小节标题 |
| `--text-2xl` | `1.625rem`（26px） | 页面主标题 |
| `--text-3xl` | `2rem`（32px） | 概览数字 |

行高：标题 `1.25`、正文 `1.5`、表格 `1.35`、概览数字 `1.1`；字重只用 `400 / 500 / 600`
（中文 700 以上会糊）。Web 端字号用 `rem`，不写死 `px`。

### 1.5 间距栅格、圆角、阴影

| 令牌 | 值 | 用途 |
|------|----|------|
| `--space-1 … --space-10` | `4 / 8 / 12 / 16 / 20 / 24 / 32 / 40px` | 4 为基数、8 为主格 |
| `--radius-sm / md / lg / pill` | `4 / 6 / 10 / 999px` | 标签 / 控件 / 卡片 / 状态药丸 |
| `--shadow-card` | `0 1px 2px rgba(26,31,36,.06)` | 卡片（分层靠 hairline，不靠重阴影） |
| `--shadow-overlay` | `0 4px 12px rgba(26,31,36,.12)` | 浮层 |
| `--shadow-modal` | `0 12px 32px rgba(26,31,36,.18)` | 模态 |

表格度量：`--table-header-height 40px`、`--table-row-height 36px`（紧凑 32px）。

### 1.6 动效四档

| 令牌 | 值 | 用途 |
|------|----|------|
| `--duration-1` | `120ms` | 按钮、开关 |
| `--duration-2` | `180ms` | 悬停、展开 |
| `--duration-3` | `240ms` | 面板、浮层 |
| `--duration-4` | `320ms` | 视图切换 |

缓动：入场 `cubic-bezier(.2,.8,.2,1)`、出场 `cubic-bezier(.4,0,1,1)`、位移 `ease-in-out`；
位移幅度 ≤ 24px，动 `transform` / `opacity`，不动 `width` / `height`。

---

## 2. 终端 ↔ 导出对应关系

同一份令牌驱动两个渲染面，改一次两边同时变：

| 语义 | 令牌 | 终端（rich） | 导出（xlsx） |
|------|------|-------------|-------------|
| 命中违规 | `danger` | 判定列文字染 `--color-danger`，前置 `×` | 该行底纹 `--tint-danger`，字体色 `--color-danger` |
| 待确认 | `warning` | 数据状态列文字染 `--color-warning`，前置 `▲` | 该行底纹 `--tint-warning` |
| 未命中 / 已闭环 | `success` | 文字染 `--color-success`，前置 `√` | 底纹 `--tint-success` |
| 暂算 / 说明 | `info` | 文字染 `--color-info`，前置 `■` | 底纹 `--tint-info` |
| 表头 | `primary` | 表头 `bold` + `--color-primary` | 表头底纹 `--tint-neutral`，字体色 `--color-foreground` |
| 数值列 | `font-mono` + `tabular-nums` | 差异表三列右对齐 | 数值列右对齐 + 等宽字体 |

对应关系由 `theme.py` 的 `rich_markup()` / `rich_style()` / `xlsx_fill()` / `xlsx_font()`
四个函数保证，业务代码不直接碰色值。

### 2.1 终端三屏与信息层级

终端只有三屏，各有各的活（渲染层在 `src/inpatient_bed_day/render/`）：

| 屏 | 放什么 | 谁最显眼 | 容器 |
|---|---|---|---|
| 批次摘要 | 批次标识、批次参考时点、口径版本、模型状态灯 + 住院人数 / 差异条数 / 待确认条数 / 脏行条数 | **差异条数**（带边框、加粗、上主色）；其余三个指标同权重 | 加载 / 空 / 错 |
| 差异表 | 住院号、费用项目、账期、计费天数、还原占床天数、差值天数、判定、依据行号 | **差值天数**列（正数 = 错误色，零与负数 = 正常色）；数字列右对齐，表头随分页重复 | 加载 / 空 / 错 |
| 依据片段 | 判定规则与依据原文 + 出处链（差异行 → 单据行 → 原始文件行）+ 当时那版事实的四时间窗 | 出处列（信息色）与原文片段（次要文字） | 加载 / 空 / 错 |

- **焦点行**：终端没有鼠标悬停，`▸` 标记 + 加粗是交互式选中行的落位，
  依据片段屏默认展开焦点行的出处链；
- **状态灯**：模型状态用「文字 + 符号 + 颜色」三重编码
  （模型可用 `√` / 模型降级 `▲` / 未接入模型 `■`）；
- **降级**：`--plain`、`NO_COLOR`、`TERM=dumb`、非 TTY 一律走无色纯文本
  （`render/plain.py` 按显示宽度对齐，表格不错位），着色与无色**画的是同一屏**。

---

## 3. 状态编码：颜色不单独承载含义

状态一律 **文字 + 符号 + 颜色** 三重编码（WCAG 1.4.1）。红绿不分的用户靠符号读，
黑白打印靠文字读：

| 状态 | 文字 | 符号 | 语义色 |
|------|------|------|--------|
| 命中 | 命中 | `×` | danger |
| 未命中 | 未命中 | `√` | success |
| 口径待定 | 口径待定 | `▲` | warning |
| 证据不足 | 证据不足 | `▲` | warning |
| 暂算 | 暂算 | `■` | info |
| 已闭合 | 已闭合 | `√` | success |
| 异常 | 异常 | `×` | danger |

---

## 4. 禁用项

- **禁止 emoji 当图标。** 终端只用文本符号 `· ■ ▲ √ ×`；界面类图标走图标库（本产品不引图标库）。
- **禁止裸色值。** 代码里除 `0`、`1px`、`100%` 外不出现裸色值 / 裸字号 / 裸时长；
  令牌真源只有 `design-system/default/tokens.json`。
- **禁止纯黑 `#000` 做正文**（用 `#1A1F24`），禁止大面积纯白配纯黑。
- **禁止饱和原色**（`#FF0000` 一类）与渐变页面背景、霓虹描边、玻璃拟态。
- **禁止用颜色单独表达状态**，必须带符号与文字。
- **禁止一个屏幕出现两个同权重主角**：批次摘要只让「差异条数」一个数字最大，其余同权重。

---

## 5. 降级

| 场景 | 行为 |
|------|------|
| Web / 界面类 | `@media (prefers-reduced-motion: reduce)` 把四档时长归零，只保留透明度变化 |
| 终端 | `NO_COLOR` 环境变量、`TERM=dumb`、非 TTY、`--plain` 一律走无色纯文本路径（`theme.supports_color()` 判定） |
| 终端无色 | 状态仍带符号与文字，信息不丢失 |
| 导出 xlsx | 无动效；底纹仅用浅底令牌，保证黑白打印仍可读 |

---

## 6. 自检

```bash
# 令牌与代码里无裸色值
grep -rnE '#[0-9a-fA-F]{6}\b' src/ && echo "src/ 存在裸色值" || echo "src/ 裸色值 0 处"

# 界面体检（error 必须为 0）
python3 cf_ui_ref.py --audit .

# 令牌文件与读取口一致
python3 -c "from inpatient_bed_day import theme; print(theme.TOKEN_PATH, theme.color('danger'))"
```
