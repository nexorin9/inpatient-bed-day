# Design System Master File

> **Project:** 住院按日计费天数核算系统
> **Token files:** `tokens.json`（机器可读，真源） / `tokens.css`（人读副本）
> **代码入口:** `src/inpatient_bed_day/theme.py` —— 唯一取值口，业务代码不写裸色值
> **硬约束:** `uis/UI_BASELINE.md`；详细说明见 `docs/DESIGN.md`
> **Generated:** 2026-11-19（基线改写版）

---

## Global Rules

### Color Palette

| Role | Hex | CSS Variable | 说明 |
|------|-----|--------------|------|
| Primary | `#1E3A5F` | `--color-primary` | 机构识别色（深蓝），只用于主按钮 / 表头 / 焦点环 |
| On Primary | `#FFFFFF` | `--color-on-primary` | 主色上的文字 |
| Primary Strong | `#16304E` | `--color-primary-strong` | 主色按下态 |
| Secondary | `#175CD3` | `--color-secondary` | 与 info 同源，仅作次级强调 |
| Accent | `#067647` | `--color-accent` | 闭环 / 完成 |
| Background | `#F7F8F8` | `--color-background` | 页面底，比纯白柔和 |
| Surface | `#F1F3F5` | `--color-surface` | 表头 / 次级分区底 |
| Card | `#FFFFFF` | `--color-card` | 卡片底，靠 hairline 分层 |
| Foreground | `#1A1F24` | `--color-foreground` | 正文，不用纯黑 |
| Muted Foreground | `#5B6670` | `--color-muted-foreground` | 说明、时间、来源 |
| Placeholder | `#98A2AC` | `--color-placeholder` | 仅 placeholder 与禁用态 |
| Border | `#E3E7EA` | `--color-border` | 1px hairline 分隔线 |
| Ring | `#1E3A5F` | `--color-ring` | 焦点环 |

**Semantic Four (状态专用，不得挪用为装饰):**

| Role | Hex | CSS Variable | 场景 |
|------|-----|--------------|------|
| Success | `#067647` | `--color-success` | 未命中、已闭环 |
| Warning | `#B54708` | `--color-warning` | 待确认、口径待定、证据不足 |
| Danger | `#B42318` | `--color-danger` | 命中违规、必须处理 |
| Info | `#175CD3` | `--color-info` | 暂算、说明、依据出处 |

**Color Notes:** 深蓝机构色 + 低饱和语义四色。医疗告警语境下红色一律表示危险，
不与金融涨跌混用；状态一律「文字 + 符号 + 颜色」三重编码，颜色不单独承载含义。

### Typography

- **Font:** 中文系统字体栈 `-apple-system, BlinkMacSystemFont, "PingFang SC", "HarmonyOS Sans SC", "Source Han Sans SC", "Microsoft YaHei", system-ui, sans-serif`
- **Mono / 数值:** `ui-monospace, "SF Mono", Menlo, Consolas, "Courier New", monospace` + `tabular-nums`
- **不加载联网字体**：院内网通常出不去。禁止 Google Fonts / Poppins 一类外链字体。
- **Size scale:** 11 / 12 / 13 / 14 / 16 / 20 / 26 / 32（Web 端写 `rem`）
- **Weight:** 仅 400 / 500 / 600

### Spacing Variables

| Token | Value | Usage |
|-------|-------|-------|
| `--space-1` | `4px` | 图标与文字间距 |
| `--space-2` | `8px` | 相邻控件、紧凑单元格 |
| `--space-3` | `12px` | 表单行内间距 |
| `--space-4` | `16px` | 卡片内边距、常规区块间距 |
| `--space-5` | `20px` | 宽松内边距、页面边距 |
| `--space-6` | `24px` | 区块之间 |
| `--space-8` | `32px` | 大区块之间 |
| `--space-10` | `40px` | 页面顶部留白 |

### Radius / Shadow / Motion

| Token | Value | Usage |
|-------|-------|-------|
| `--radius-sm` / `md` / `lg` / `pill` | `4 / 6 / 10 / 999px` | 标签 / 控件 / 卡片 / 状态药丸 |
| `--shadow-card` / `overlay` / `modal` | 三级 | 分层靠 hairline 与轻微阴影，不靠大色块 |
| `--duration-1..4` | `120 / 180 / 240 / 320ms` | 控件 / 悬停 / 面板 / 视图切换 |
| `--easing-enter` / `exit` / `move` | 三档缓动 | 位移幅度 ≤ 24px |

### Terminal Symbols（emoji 不得作图标）

| Token | Char | 含义 |
|-------|------|------|
| `--terminal-symbol-hit` | `×` | 命中 |
| `--terminal-symbol-miss` | `√` | 未命中 / 已闭环 |
| `--terminal-symbol-pending` | `▲` | 待确认 |
| `--terminal-symbol-note` | `■` | 暂算 / 说明 |
| `--terminal-row-marker` | `·` | 行标记 |

---

## 非谈判项（源自 `uis/UI_BASELINE.md`）

1. **令牌先行** —— 代码里除 `0` / `1px` / `100%` 外不出现裸色值、裸字号、裸间距。
2. **一屏一个主角** —— 差异表是主角；批次摘要里只有「差异条数」一个数字最大。
3. **七态齐备** —— 默认 / 悬停 / 按下 / 焦点可见 / 禁用 / 加载 / 空与错（界面类任务落地）。
4. **焦点可见** —— `:focus-visible { outline: 2px solid var(--color-ring); outline-offset: 2px }`，禁止 `outline: none` 了事。
5. **降级** —— `@media (prefers-reduced-motion: reduce)` 时长归零；终端等价物为 `NO_COLOR` / 非 TTY / `--plain` 走无色纯文本。

## 校验

```bash
python3 cf_ui_ref.py --audit .        # error 必须为 0
grep -rnE '#[0-9a-fA-F]{6}\b' src/     # 必须无输出
```
