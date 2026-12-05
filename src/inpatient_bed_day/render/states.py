"""三态容器位置：加载 / 空 / 错。

任务 3 只落**容器与文案骨架**：每屏每态给一句现状说明、一句下一步动作，
渲染出来是一个能看的框（有说明、有动作），不是空函数、也不是未实现分支。
任务 54 在同一位置填入真实内容——加载态骨架条、空态图标与行动入口、
错误详情与重试按钮。

**容器状态与业务判定状态是两套东西**：这里只讲「这一屏现在拿不到东西」，
不讲「这条差异判不判违规」。判定状态（命中 / 未命中 / 口径待定 / 证据不足）
由 ``theme.status_semantic`` 单独承载，两套不混用。

三态用**文字 + 符号 + 颜色**三重编码，色盲与黑白打印都读得出；
符号取 ``design-system/default/tokens.json`` 的 ``terminal`` 组，非 emoji。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..theme import TERMINAL

__all__ = [
    "EMPTY",
    "ERROR",
    "LOADING",
    "READY",
    "SCREEN_TITLES",
    "STATES",
    "StateSlot",
    "screen_title",
    "state_slot",
]

READY = "ready"
LOADING = "loading"
EMPTY = "empty"
ERROR = "error"

#: 一屏可能处的状态（``ready`` 是有数据，不占容器）。
STATES: tuple[str, ...] = (READY, LOADING, EMPTY, ERROR)

#: 屏名 → 给人看的中文屏名（终端上不出现 summary / diff_table 这种内部键）。
SCREEN_TITLES: dict[str, str] = {
    "summary": "批次摘要",
    "diff_table": "差异表",
    "evidence": "依据片段",
}


def screen_title(name: str) -> str:
    """内部屏名 → 中文屏名；未登记的屏名原样返回。"""
    return SCREEN_TITLES.get(name, name)


@dataclass(frozen=True)
class StateSlot:
    """一个三态容器：屏名 + 状态 + 一句现状 + 一句下一步 + 语义色 + 文本符号。"""

    screen: str
    state: str
    headline: str
    hint: str
    action: str
    semantic: str
    symbol: str


#: 语义色一律取令牌里的色名；``muted-foreground`` 是中性灰阶，用来表达「没有内容」。
_SLOTS: dict[tuple[str, str], StateSlot] = {
    ("summary", LOADING): StateSlot(
        screen="summary",
        state=LOADING,
        headline="正在读取本批投递文件",
        hint="读取登记本与费用明细，逐名还原占床天数",
        action="等这一屏出数即可，其余两屏稍后就位",
        semantic="info",
        symbol=TERMINAL["symbol-note"],
    ),
    ("summary", EMPTY): StateSlot(
        screen="summary",
        state=EMPTY,
        headline="本批没有可核算的住院",
        hint="投递目录里没有登记本，或登记本里没有住院号",
        action="检查投递目录 bed-inbox/<日期>/ 下的登记本文件名与住院号列",
        semantic="muted-foreground",
        symbol=TERMINAL["row-marker"],
    ),
    ("summary", ERROR): StateSlot(
        screen="summary",
        state=ERROR,
        headline="这一屏没取到数",
        hint="取数或渲染出错，不影响已落盘的导出包",
        action="看运行审计 run-audit.jsonl 里的失败原因再重跑本批",
        semantic="danger",
        symbol=TERMINAL["symbol-hit"],
    ),
    ("diff_table", LOADING): StateSlot(
        screen="diff_table",
        state=LOADING,
        headline="正在比对计费天数与还原占床天数",
        hint="逐条住院回查入出转记录、外出登记与费用明细三处",
        action="等这一屏出数即可",
        semantic="info",
        symbol=TERMINAL["symbol-note"],
    ),
    ("diff_table", EMPTY): StateSlot(
        screen="diff_table",
        state=EMPTY,
        headline="本批没有差异行",
        hint="每条按日计费项目的计费天数都等于还原占床天数",
        action="无需护士长裁定，直接归档导出包",
        semantic="muted-foreground",
        symbol=TERMINAL["row-marker"],
    ),
    ("diff_table", ERROR): StateSlot(
        screen="diff_table",
        state=ERROR,
        headline="差异表没取到数",
        hint="批次事实库不可读，或口径版本与本批不一致",
        action="看运行审计 run-audit.jsonl 里的失败原因再重跑本批",
        semantic="danger",
        symbol=TERMINAL["symbol-hit"],
    ),
    ("evidence", LOADING): StateSlot(
        screen="evidence",
        state=LOADING,
        headline="正在展开单据原文",
        hint="按住院号回查登记本与费用明细的原始行",
        action="等这一屏出数即可",
        semantic="info",
        symbol=TERMINAL["symbol-note"],
    ),
    ("evidence", EMPTY): StateSlot(
        screen="evidence",
        state=EMPTY,
        headline="这一行没有可展开的出处",
        hint="该差异行没有登记入出处（脏行，或口径待定未判定）",
        action="改看待确认清单 pending.csv 里的拒判原因",
        semantic="muted-foreground",
        symbol=TERMINAL["row-marker"],
    ),
    ("evidence", ERROR): StateSlot(
        screen="evidence",
        state=ERROR,
        headline="原文没取到",
        hint="原始文件已被覆盖或路径失效，索引还在但内容读不出",
        action="按「依据出处」里的文件名与行号去原始单据翻",
        semantic="danger",
        symbol=TERMINAL["symbol-hit"],
    ),
}


def state_slot(screen: str, state: str) -> StateSlot | None:
    """取某屏某态的容器。

    未登记的组合返回该屏的「空」态容器（而不是抛错）：三态容器是给人看的，
    缺一个格子不该让整屏崩掉。``state == READY`` 返回 ``None``（有数据，不需要容器）。
    """
    if state == READY:
        return None
    slot = _SLOTS.get((screen, state))
    if slot is not None:
        return slot
    fallback = _SLOTS.get((screen, EMPTY))
    if fallback is None:
        raise KeyError(f"未登记的屏幕容器：{screen}")
    return StateSlot(
        screen=screen,
        state=state,
        headline=fallback.headline,
        hint=fallback.hint,
        action=fallback.action,
        semantic=fallback.semantic,
        symbol=fallback.symbol,
    )
