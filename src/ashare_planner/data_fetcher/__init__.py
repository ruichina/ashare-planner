"""多数据源采集与清洗模块（第二步已实现）。

对外入口：
    from ashare_planner.data_fetcher import MarketDataFetcher
    fetcher = MarketDataFetcher(config)
    df = fetcher.fetch_quotes(["600519", "000001"])
    bars = fetcher.fetch_daily_bars("600519", count=120)
    flow = fetcher.fetch_fund_flow("600519")

子模块：
    base.py         DataSource 抽象、SourceError/ParseError/CircuitOpenError/DataUnavailableError、代码规范化
    http_client.py  ResilientHttpClient（UA 轮换、随机抖动、指数退避重试）、CircuitBreaker
    cache.py        LocalCache（内存 + JSON 磁盘 TTL 缓存，支持 stale 回退）
    tencent.py      腾讯财经：批量实时行情（GBK）+ 前复权日K
    sina.py         新浪财经：批量实时行情（GB18030，必须带 Referer）+ 日K
    eastmoney.py    东方财富：实时行情、日K、资金流向、板块
    indicators.py   均线 MA5/10/20/60、量比等指标计算
    cleaner.py      ST/退市/板块过滤、标准化列
    manager.py      MarketDataFetcher：主备切换、缓存、标准化 DataFrame
"""

from __future__ import annotations

from .base import (
    CircuitOpenError,
    DataSource,
    DataUnavailableError,
    ParseError,
    SourceError,
    normalize_code,
    normalize_symbol,
)
from .cache import LocalCache
from .cleaner import STD_QUOTE_COLUMNS, filter_universe
from .eastmoney import EastmoneySource
from .http_client import CircuitBreaker, ResilientHttpClient
from .indicators import MA_PERIODS, add_indicators, bars_to_frame
from .manager import MarketDataFetcher
from .sina import SinaSource
from .tencent import TencentSource

__all__ = [
    "CircuitBreaker", "CircuitOpenError", "DataUnavailableError", "DataSource", "EastmoneySource",
    "LocalCache", "MA_PERIODS", "MarketDataFetcher", "ParseError", "ResilientHttpClient",
    "STD_QUOTE_COLUMNS", "SinaSource", "SourceError", "TencentSource", "add_indicators",
    "bars_to_frame", "filter_universe", "normalize_code", "normalize_symbol",
]
