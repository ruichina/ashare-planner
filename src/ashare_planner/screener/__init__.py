"""多因子选股策略模块（第三步实现）。

子模块：
    base.py                    Strategy 插件接口、strategy_config
    indicators.py              compute_indicators / latest_metrics（均线、量比、连续站上天数、阶段高低点）
    volume_price_breakout.py   VolumePriceBreakoutStrategy：量价齐升 + 趋势突破（五维评分 0-100）
    engine.py                  ScreenerEngine：全市场池过滤 -> 量价预筛 -> 日K指标 -> 策略评分 -> 板块效应
"""

from __future__ import annotations

from .base import Strategy, strategy_config
from .engine import ScreenerEngine
from .indicators import compute_indicators, latest_metrics
from .volume_price_breakout import VolumePriceBreakoutStrategy

__all__ = [
    "ScreenerEngine", "Strategy", "VolumePriceBreakoutStrategy",
    "compute_indicators", "latest_metrics", "strategy_config",
]
