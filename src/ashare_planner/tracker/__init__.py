"""盘后追踪与复盘模块（第四步实现）。

子模块：
    base.py       PlanTracker：盘后拉取活跃计划最新行情 -> 逐只对比计划点位 -> 事件落库 -> 控制台高亮 / Markdown 报告
    simulator.py  PaperTrader：模拟账户、3:4:3 分批买入、硬止损、跌破 MA20 止损、分批止盈、移动止盈、费用与收益统计
    storage 见 ashare_planner.storage.db.Storage（SQLite 持久化：选股、计划、事件、持仓、成交、权益曲线）
"""

from __future__ import annotations

from .base import LEVEL_STYLE, PlanTracker, colorize
from .simulator import PaperTrader

__all__ = ["PlanTracker", "PaperTrader", "LEVEL_STYLE", "colorize"]
