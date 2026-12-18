"""交易计划与交易制度生成模块（第三步实现）。

子模块：
    models.py         TradePlan 数据结构
    planner.py        TradePlanner：建仓触发、3:4:3 分批、止损、分批止盈（盈亏比 >= 2:1）、仓位红线、Markdown 渲染
    market_regime.py  evaluate_market_regime：大盘均线环境过滤（risk_on/reduce/empty/unknown）
"""

from __future__ import annotations

from .market_regime import evaluate_market_regime
from .models import TradePlan
from .planner import TradePlanner

__all__ = ["TradePlanner", "TradePlan", "evaluate_market_regime"]
