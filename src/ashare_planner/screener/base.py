"""选股策略插件接口（第三步实现）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class Strategy(ABC):
    """所有选股策略的统一接口；新增策略只需继承并注册到 ScreenerEngine。"""

    name: str = "base"

    @abstractmethod
    def prepare(self, df: Any, config: dict) -> Any:
        """计算均线、量比、换手等派生指标，返回增强后的 DataFrame。"""

    @abstractmethod
    def evaluate(self, df: Any, config: dict) -> Any:
        """返回带评分与命中原因的候选列表（pandas.DataFrame，按分数降序）。"""


def strategy_config(config: dict, name: str | None = None) -> dict[str, Any]:
    """从完整配置中取出指定策略的阈值配置；缺失时抛 ValueError。"""
    scr = config.get("screener", config)
    active = name or scr.get("active_strategy", "volume_price_breakout")
    strategies = scr.get("strategies") or {}
    if active not in strategies:
        raise ValueError(f"未找到策略配置: {active}")
    cfg = dict(strategies[active])
    if not cfg.get("enabled", True):
        raise ValueError(f"策略已禁用: {active}")
    return cfg
