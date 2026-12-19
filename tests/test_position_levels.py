"""持仓智能止损/止盈推荐引擎（position_levels）测试：纯函数，不联网。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from ashare_planner import position_levels as pl  # noqa: E402

IND = {"ma5": 25.25, "ma10": 23.58, "ma20": 18.37, "ma60": 15.57, "atr": 1.875, "high_5": 28.6, "high_10": 28.6, "high_20": 28.6,
       "low_20": 11.13, "high_60": 28.6, "ret5": 12.16, "ret20": 134.0, "volume_ratio": 2.36, "above_ma20": True, "ma_aligned": True,
       "swing_pct": 9.06, "kline_date": "2026-12-18"}


def _pos(**kw):
    base = {"code": "002268", "name": "电科网安", "cost_price": 18.4126, "shares": 200, "last_price": 27.57, "stop_loss": None, "take_profit": None}
    base.update(kw)
    return base


def test_deep_profit_accelerating_uses_ma5_trailing_and_three_targets():
    r = pl.recommend_levels(_pos(), price=27.57, indicators=IND)
    assert r["ok"] is True
    assert r["stage"] == "accelerating"
    assert r["pnl_pct"] == 49.73
    # 加速段深盈：止损上移到 MA5（max(成本, MA5)），锁定利润
    assert r["stop_loss"] == 25.25
    assert r["stop_distance_pct"] == 8.41
    assert r["locked_profit_at_stop"] > 0
    assert r["stop_gap_from_cost_pct"] > 0
    # 三档止盈逐档递增，比例合计 100%
    tg = r["take_profit_targets"]
    assert [t["price"] for t in tg] == sorted(t["price"] for t in tg)
    assert tg[0]["price"] == 28.6 and tg[0]["anchor"].startswith("5 日高点")
    assert abs(sum(t["reduce_ratio"] for t in tg) - 1.0) < 1e-9
    assert all(t["price"] > r["price"] for t in tg)
    assert r["risk_reward_ratio"] > 0 and r["risk_reward_to_tp2"] > r["risk_reward_ratio"]
    assert r["reasons"] and r["risks"]
    assert r["kline_date"] == "2026-12-18"


def test_uptrend_mid_profit_stop_at_max_of_cost_and_ma10():
    ind = dict(IND, ret20=35.0, atr=1.0)
    r = pl.recommend_levels(_pos(cost_price=24.0), price=27.0, indicators=ind)
    assert r["stage"] == "uptrend"
    # 浮盈 12.5%：止损上移到 max(成本 24, MA10 23.58) = 24
    assert r["stop_loss"] == 24.0
    assert r["stop_anchor"].startswith("浮盈≥10%")


def test_small_profit_stop_to_cost_and_loss_uses_structure():
    ind = dict(IND, atr=1.0)
    r = pl.recommend_levels(_pos(cost_price=25.0), price=26.5, indicators=ind)  # +6% → 成本线
    assert r["stop_loss"] == 25.0
    r2 = pl.recommend_levels(_pos(cost_price=29.0), price=27.57, indicators=IND)  # 浮亏
    assert r2["pnl_pct"] < 0
    # 结构位：max(low20*0.99, price-2atr, cost*0.93) 再受 3%~12% 约束
    assert r2["stop_loss"] < 27.57
    assert 3.0 <= r2["stop_distance_pct"] <= 12.0
    assert r2["action"].startswith("浮亏") or "观察" in r2["action"]


def test_stop_distance_clamped_between_3_and_12_percent():
    # 极端高浮盈、均线远低于现价时不会给出过宽止损
    ind = dict(IND, ma5=10.0, ma10=9.0, ma20=8.0, atr=5.0, high_5=None, high_10=None, high_20=None, high_60=None)
    r = pl.recommend_levels(_pos(cost_price=5.0), price=30.0, indicators=ind)
    assert 3.0 <= r["stop_distance_pct"] <= 12.0
    assert "约束" in r["stop_anchor"] or r["stop_distance_pct"] >= 3.0
    for t in r["take_profit_targets"]:
        assert t["price"] > r["price"]


def test_weak_trend_caps_targets_at_moving_average_resistance():
    ind = dict(IND, ma5=28.5, ma10=29.2, ma20=30.0, atr=1.0, above_ma20=False, ma_aligned=False, ret20=5.0)
    r = pl.recommend_levels(_pos(cost_price=25.0), price=27.0, indicators=ind)
    assert r["stage"] == "weak"
    tg = r["take_profit_targets"]
    assert tg[0]["price"] <= 28.5 + 1e-9
    assert tg[2]["price"] <= 28.5 * 1.08 + 1e-9
    assert any("弱" in x or "反抽" in x for x in r["reasons"])


def test_missing_indicators_falls_back_with_flag():
    r = pl.recommend_levels(_pos(), price=27.57, indicators={})
    assert r["ok"] is True and r["data_ok"] is False and r["stage"] == "unknown"
    assert r["stop_loss"] < r["price"]
    assert [t["price"] for t in r["take_profit_targets"]] == sorted(t["price"] for t in r["take_profit_targets"])
    assert any("不足" in x for x in r["reasons"])


def test_missing_price_falls_back_to_last_price_and_errors_on_zero():
    r = pl.recommend_levels(_pos(last_price=27.57), price=None, indicators=IND)
    assert r["ok"] is True and r["price"] == 27.57 and r["price_source"] == "台账现价"
    bad = pl.recommend_levels({"code": "002268", "cost_price": 0, "shares": 0, "last_price": 0}, price=None)
    assert bad["ok"] is False and "现价" in bad["error"]
