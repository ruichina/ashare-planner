"""持仓分析引擎（position_analysis）测试：纯函数，不联网。"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from ashare_planner import position_analysis as pa  # noqa: E402

IND = {"ma5": 25.25, "ma10": 23.58, "ma20": 18.37, "ma60": 15.57, "atr": 1.875, "high_5": 28.6, "high_10": 28.6, "high_20": 28.6,
       "low_20": 11.13, "high_60": 28.6, "low_60": 11.13, "ret5": 12.16, "ret20": 134.0, "volume_ratio": 2.36, "above_ma20": True, "ma_aligned": True,
       "swing_pct": 9.06, "kline_date": "2026-12-18"}
QUOTE = {"price": 27.57, "change_pct": 5.96, "prev_close": 26.02, "open": 27.3, "high": 28.6, "low": 26.86, "amplitude": 6.69,
         "volume_ratio": 1.31, "turnover_rate": 22.72, "amount": 5327800000.0, "limit_up": 28.62, "limit_down": 23.42,
         "quote_time": "2026-12-18 16:14:33", "source": "tencent", "is_today": True}


def _pos(**kw):
    base = {"id": "rp_002268", "code": "002268", "name": "电科网安", "cost_price": 22.82, "shares": 600, "last_price": 27.57, "stop_loss": 24.26, "take_profit": 28.6}
    base.update(kw)
    return base


def test_session_phase_buckets():
    tz = pa.CN_TZ
    assert pa.session_phase(datetime(2026, 12, 19, 10, 0, tzinfo=tz))["phase"] == "closed_day"  # Saturday
    assert pa.session_phase(datetime(2026, 12, 18, 10, 0, tzinfo=tz))["phase"] == "morning"      # Friday 10:00
    assert pa.session_phase(datetime(2026, 12, 18, 10, 0, tzinfo=tz))["is_trading"] is True
    assert pa.session_phase(datetime(2026, 12, 18, 10, 0, tzinfo=tz))["label"] == "盘中交易"
    assert pa.session_phase(datetime(2026, 12, 18, 12, 0, tzinfo=tz))["phase"] == "lunch"
    assert pa.session_phase(datetime(2026, 12, 18, 14, 30, tzinfo=tz))["mode"] == "intraday"
    assert pa.session_phase(datetime(2026, 12, 18, 15, 0, tzinfo=tz))["phase"] == "closed"
    assert pa.session_phase(datetime(2026, 12, 18, 8, 0, tzinfo=tz))["phase"] == "pre_open"
    assert pa.session_phase(datetime(2026, 12, 18, 9, 20, tzinfo=tz))["phase"] == "auction"
    # auto resolves to phase mode; explicit override wins
    phase = pa.session_phase(datetime(2026, 12, 18, 10, 0, tzinfo=tz))
    assert pa.resolve_mode("auto", phase) == "intraday"
    assert pa.resolve_mode("close", phase) == "close"
    assert pa.resolve_mode("intraday", pa.session_phase(datetime(2026, 12, 18, 16, 0, tzinfo=tz))) == "intraday"


def test_close_mode_hold_with_trend_and_scores():
    r = pa.analyze_position(_pos(), quote=QUOTE, indicators=IND, mode="close", index_chg=0.5)
    assert r["ok"] is True
    assert r["score"] == sum(r["scores"].values()) and 0 <= r["score"] <= 100
    assert set(r["scores"]) == {"trend", "momentum", "relative", "risk_reward", "profit"}
    assert r["scores"]["trend"] == 30 and r["scores"]["momentum"] == 20
    assert r["verdict"]["action"] == "hold"
    assert r["verdict"]["action_label"] == "持有观察"
    assert r["stop_loss"] > 0 and r["stop_loss"] < r["price"]
    assert len(r["take_profit_targets"]) == 3
    assert r["verdict"]["triggers"] and r["reasons"] and r["risks"]
    assert r["range"]["high"] > r["range"]["low"]


def test_stop_loss_hit_gives_stop_action():
    q = dict(QUOTE, price=23.0, change_pct=-8.0, high=24.0, low=22.8)
    r = pa.analyze_position(_pos(), quote=q, indicators=dict(IND, above_ma20=False, ma_aligned=False), mode="close")
    # recommend_levels may give a different stop; force price below it
    assert r["verdict"]["action"] == "stop" or r["price"] > r["stop_loss"]
    r2 = pa.analyze_position(_pos(cost_price=40.0), quote=dict(q, price=12.0), indicators=dict(IND, above_ma20=False, ma_aligned=False, ma5=15, ma10=16, ma20=18, ma60=20, low_20=10), mode="close")
    assert r2["verdict"]["action"] == "stop" and r2["verdict"]["action_label"] == "止损/清仓"


def test_take_profit_hit_and_intraday_high_touch():
    # price above TP1 (28.60) → take_profit
    r = pa.analyze_position(_pos(), quote=dict(QUOTE, price=29.0, high=29.2), indicators=IND, mode="close")
    assert r["verdict"]["action"] == "take_profit"
    assert "第一目标" in r["verdict"]["one_liner"]
    # intraday: today's high touched the saved plan TP1 (28.60) while price fell back to 27.57 → take_profit
    r2 = pa.analyze_position(_pos(), quote=dict(QUOTE, price=27.57, high=28.9, is_today=True), indicators=IND, mode="intraday")
    assert r2["verdict"]["action"] == "take_profit"
    # stale quote (not today) must NOT treat the old high as an intraday touch
    r3 = pa.analyze_position(_pos(take_profit=None), quote=dict(QUOTE, price=27.57, high=28.9, is_today=False), indicators=IND, mode="intraday")
    assert r3["verdict"]["action"] != "take_profit"
    # no saved plan target: recalculated TP1 = 5-day high 28.60; today's high 28.30 did not reach it
    r4 = pa.analyze_position(_pos(take_profit=None), quote=dict(QUOTE, price=27.57, high=28.3, is_today=True), indicators=IND, mode="intraday")
    assert r4["verdict"]["action"] != "take_profit"


def test_intraday_trim_on_spike_fade():
    q = dict(QUOTE, price=27.0, high=28.0, open=27.2, prev_close=26.02, change_pct=3.8, is_today=True)
    r = pa.analyze_position(_pos(take_profit=None), quote=q, indicators=IND, mode="intraday")
    assert r["verdict"]["action"] == "trim"
    assert "回落" in r["verdict"]["action_label"]


def test_broken_trend_reduce_or_watch():
    ind = dict(IND, ma5=26.5, ma10=26.0, ma20=27.0, ma60=25.0, above_ma20=False, ma_aligned=False)
    r = pa.analyze_position(_pos(cost_price=22.82), quote=dict(QUOTE, price=26.0, change_pct=-3.0), indicators=ind, mode="close")
    assert r["verdict"]["action"] == "reduce" and r["verdict"]["action_label"] == "减仓"
    # deep loss + broken → stop
    r2 = pa.analyze_position(_pos(cost_price=35.0), quote=dict(QUOTE, price=26.0, change_pct=-3.0), indicators=ind, mode="close")
    assert r2["verdict"]["action"] == "stop"


def test_intraday_hold_can_do_t():
    t_extra = {"t_ok": True, "t_plan": {"sell_price": 28.4, "buy_price": 26.74, "swing_pct": 6.0, "t_shares": 200}, "t_reason": "x"}
    r = pa.analyze_position(_pos(cost_price=22.82, take_profit=None), quote=dict(QUOTE, price=27.57, high=28.0, is_today=True), indicators=IND, mode="intraday", index_chg=0.5, t_extra=t_extra)
    assert r["verdict"]["action"] == "hold" and r["verdict"]["action_label"] == "持有·可做T"
    assert "28.40" in r["verdict"]["one_liner"] and "26.74" in r["verdict"]["one_liner"]


def test_missing_indicators_and_missing_price():
    r = pa.analyze_position(_pos(), quote={}, indicators={}, mode="close")
    assert r["ok"] is True and r["data_ok"] is False
    assert r["verdict"]["action"] in ("hold", "watch")
    bad = pa.analyze_position({"code": "002268", "cost_price": 0, "shares": 0, "last_price": 0}, quote={}, indicators={}, mode="close")
    assert bad["ok"] is False


def test_summarize_portfolio_overview_actions_and_alerts():
    items = [
        pa.analyze_position(_pos(), quote=QUOTE, indicators=IND, mode="close"),
        pa.analyze_position(_pos(code="002368", name="太极股份", cost_price=13.83, shares=200, last_price=14.32, stop_loss=None, take_profit=None), quote=dict(QUOTE, price=14.32, change_pct=9.98), indicators=dict(IND, ma5=12.5, ma10=12.0, ma20=11.98, ma60=11.0, ret20=25.0, ret5=12.0), mode="close"),
        {"ok": False, "code": "000001", "name": "坏数据", "error": "缺少现价"},
    ]
    pf = {"cash": 42.69, "positions": []}
    s = pa.summarize_portfolio(pf, items, "close", pa.session_phase(datetime(2026, 12, 19, 16, 0, tzinfo=pa.CN_TZ)), market={"allow_new_positions": False, "label": "弱势空仓", "score": 63.3})
    assert s["count"] == 2 and len(s["failed"]) == 1
    ov = s["overview"]
    assert ov["market_value"] == round(27.57 * 600 + 14.32 * 200, 2)
    assert ov["winners"] == 2 and ov["losers"] == 0
    assert ov["avg_score"] is not None and 0 < ov["avg_score"] <= 100
    assert len(s["action_list"]) == 2
    assert s["market"]["allow_new_positions"] is False
    texts = " ".join(a["text"] for a in s["alerts"])
    assert "禁止新开仓" in texts or "不允许新开仓" in texts
    # missing stop on 002368 → alert about 未设止损
    assert "尚未在台账设置止损价" in texts
    assert s["disclaimer"]
