"""V2.2 重构单元测试：大盘情绪熔断 / 板块去滞后 / 倒U型RS / 首次突破限流 / 隔夜高开过滤 / ATR自适应止盈 / 因子IC。"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ashare_planner.backtest.metrics import factor_ic_analysis, spearman_ic  # noqa: E402
from ashare_planner.config import load_config  # noqa: E402
from ashare_planner.screener.mainline_leader import MainlineLeaderStrategy  # noqa: E402
from ashare_planner.screener.market_context import MarketContext  # noqa: E402
from ashare_planner.screener.v2_analysis import analyze_stock, is_first_breakout  # noqa: E402
from ashare_planner.storage import Storage  # noqa: E402
from ashare_planner.tracker.simulator import PaperTrader  # noqa: E402
from ashare_planner.trade_planner import TradePlanner  # noqa: E402


@pytest.fixture()
def cfg() -> dict:
    return load_config(ROOT / "config.yaml")


class FakeFetcher:
    def __init__(self, quotes: pd.DataFrame | None = None, industries: list[dict] | None = None, index_bars: pd.DataFrame | None = None):
        self._quotes = quotes if quotes is not None else pd.DataFrame()
        self._industries = industries or []
        self._index_bars = index_bars

    def fetch_index_realtime(self, symbols):
        return self._quotes[self._quotes["symbol"].isin(symbols)] if not self._quotes.empty else self._quotes

    def fetch_index_daily_bars(self, symbol, count=80, use_cache=True):
        if self._index_bars is not None:
            return self._index_bars
        raise RuntimeError("no index bars")

    def fetch_tencent_industry_rank(self, count=40):
        return list(self._industries)


def _quotes(price: float = 3712.0) -> pd.DataFrame:
    return pd.DataFrame([
        {"symbol": "sh000001", "name": "上证指数", "price": price, "change_pct": 0.5, "above_ma20": None},
        {"symbol": "sh000300", "name": "沪深300", "price": price, "change_pct": 0.3, "above_ma20": None},
    ])


def _rising_index(n: int = 90) -> pd.DataFrame:
    rows = []
    for i in range(n):
        c = 3000 + 8 * i
        rows.append({"date": pd.Timestamp("2025-01-01") + pd.Timedelta(days=i), "open": c, "high": c * 1.002, "low": c * 0.998, "close": c, "volume": 1e8})
    return pd.DataFrame(rows)


def _snap(n_up: int = 100, n_limit: int = 30, n_down: int = 100, amount: float = 1e9) -> pd.DataFrame:
    # 每行带 high/prev_close/limit_up 供炸板率与涨跌停判定
    codes = ["600000"] * n_up + ["000001"] * n_down
    chg = [10.0] * n_limit + [3.0] * (n_up - n_limit) + [-1.0] * n_down
    rows = []
    for c, p in zip(codes, chg):
        rows.append({"code": c, "name": "x", "price": 11.0 if p >= 10 else 10.0, "prev_close": 10.0, "high": 11.0 if p >= 10 else 10.3,
                     "change_pct": p, "amount": amount, "limit_up": 11.0})
    return pd.DataFrame(rows)


def test_market_volume_ratio_blocks_breakout_and_downgrades(cfg):
    """缩量（量能比 < 0.90）强制降级 bull → range 并输出 force_dip_only。"""
    # 当日全市场成交额 2000 亿（200 只 × 10 亿），历史 5 日均额 1 万亿 → 量能比 0.2 < 0.90（缩量）
    snap = _snap(n_up=100, n_limit=30, n_down=100, amount=1e9)
    ctx = MarketContext(cfg, FakeFetcher(_quotes(), [], _rising_index()))
    m = ctx.load_market(snapshot=snap, turnover_history=[1e12] * 5, record_history=False)
    assert m["allow_long"] is True
    assert m["volume_ratio_5d"] == pytest.approx(0.2, abs=0.01)
    assert m["regime"] == "range" and m["force_dip_only"] is True
    assert any("量能过滤" in r for r in m["dip_only_reasons"])


def test_market_broken_board_rate_forces_dip_only(cfg):
    """炸板率 > 0.35（情绪退潮）→ force_dip_only=True。"""
    snap = _snap(n_up=100, n_limit=30, n_down=100)
    # 构造 10 只炸板（high 触及涨停 11.0，但 price 回落 10.5 未封板），10 只封板
    snap.loc[0:9, "price"] = 10.5
    snap.loc[0:9, "change_pct"] = 5.0
    ctx = MarketContext(cfg, FakeFetcher(_quotes(), [], _rising_index()))
    m = ctx.load_market(snapshot=snap, turnover_history=[1e9] * 5, record_history=False)
    assert m["broken_board_stats"]["touched"] == 30
    assert m["broken_board_rate"] == pytest.approx(10 / 30, abs=0.01)
    # 再增加 5 只炸板（共 15/30 = 0.50 > 0.35）→ 情绪退潮
    snap.loc[10:14, "price"] = 10.6
    snap.loc[10:14, "change_pct"] = 6.0
    ctx2 = MarketContext(cfg, FakeFetcher(_quotes(), [], _rising_index()))
    m2 = ctx2.load_market(snapshot=snap, turnover_history=[1e9] * 5, record_history=False)
    assert m2["broken_board_rate"] == pytest.approx(15 / 30, abs=0.01)
    assert m2["broken_board_rate"] > 0.35 and m2["force_dip_only"] is True
    assert any("炸板率" in r for r in m2["dip_only_reasons"])
