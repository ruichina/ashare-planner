"""交易计划数据模型（第三步实现）。

TradePlan 是《单票交易计划表》的结构化表示；build_plan 返回的 dict 与本模型字段一一对应，
to_dict() 用于 SQLite/JSON 持久化，tracker 直接消费该 dict。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class TradePlan:
    """《单票交易计划表》。价格单位：元；比例单位：百分数（如 25.0 表示 25%）。"""

    code: str
    name: str
    created_at: str = ""
    trade_date: str = ""
    score: float | None = None
    rating: str = ""
    sector: str = ""
    current_price: float | None = None
    # 建仓
    trigger_type: str = "breakout"
    resistance: float | None = None
    entry_trigger_price: float | None = None
    entry_range_low: float | None = None
    entry_range_high: float | None = None
    entry_batches: list[dict[str, Any]] = field(default_factory=list)
    # 止损
    stop_loss_price: float | None = None
    stop_loss_basis: str = ""
    stop_loss_pct: float | None = None
    # 止盈
    take_profit_targets: list[dict[str, Any]] = field(default_factory=list)
    trailing_stop: dict[str, Any] = field(default_factory=dict)
    risk_reward_ratio: float | None = None
    # 仓位
    total_capital: float = 0.0
    max_position_pct: float | None = None      # 单票理论上限（%）
    risk_based_position_pct: float | None = None
    allocated_position_pct: float | None = None  # 组合分配后实际建议仓位（%）
    max_loss_amount: float | None = None
    max_loss_pct_of_capital: float | None = None
    # 大盘与状态
    market_regime: dict[str, Any] = field(default_factory=dict)
    actionable: bool = True
    status: str = "active"
    notes: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
