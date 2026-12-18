"""标准化数据模型（骨架）。

后续步骤将实现：
    Quote          实时行情标准字段
    DailyBar       日K线标准字段
    StockProfile   个股资料（名称、行业、市值等）
    ScreenCandidate 选股候选（含得分与命中原因）
    TradePlan      单票交易计划（分批建仓、止损、止盈、仓位红线）
    PlanEvent      追踪事件（买入提醒 / 止损警报 / 止盈提示）
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class Quote:
    """实时行情占位模型；字段将在第二步与解析器对齐后扩展。"""

    code: str
    name: str = ""
    price: float | None = None
    change_pct: float | None = None
    volume: float | None = None
    turnover_rate: float | None = None
    source: str = ""
    fetched_at: str = ""
    stale: bool = False
    extra: dict = field(default_factory=dict)
