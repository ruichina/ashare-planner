"""持仓策略引擎（position_strategy）测试：清仓 / 减仓 / 加仓 / 做T 四类方案，纯函数不联网。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from ashare_planner import position_analysis as pa  # noqa: E402
from ashare_planner import position_strategy as ps  # noqa: E402

IND = {"ma5": 25.25, "ma10": 23.58, "ma20": 18.37, "ma60": 15.57, "atr": 1.875, "high_20": 28.6, "low_20": 11.13, "ret20": 134.0,
       "volume_ratio": 2.36, "swing_pct": 9.06, "above_ma20": True, "ma_aligned": True, "stage": "accelerating"}
QUOTE = {"price": 27.57, "change_pct": 5.96, "prev_close": 26.02, "open": 27.3, "high": 28.6, "low": 26.86, "amplitude": 6.69,
         "volume_ratio": 1.31, "turnover_rate": 22.72, "limit_up": 30.0, "limit_down": 24.0, "quote_time": "2026-12-18 16:14:33", "source": "tencent", "is_today": False}
MARKET_WEAK = {"allow_new_positions": False, "max_total_position_pct": 0.0, "label": "弱势空仓", "state": "weak", "score": 63.3}
MARKET_OK = {"allow_new_positions": True, "max_total_position_pct": 80.0, "label": "强势做多", "state": "bull", "score": 78.0}
LEVELS = {"stop_loss": 24.26, "take_profit_targets": [
    {"batch": 1, "label": "第一目标", "price": 28.6, "gain_pct": 3.74, "reduce_ratio": 0.3, "anchor": "5 日高点"},
    {"batch": 2, "label": "第二目标", "price": 32.26, "gain_pct": 17.0, "reduce_ratio": 0.4, "anchor": "2.5×ATR"},
    {"batch": 3, "label": "第三目标", "price": 36.95, "gain_pct": 34.0, "reduce_ratio": 0.3, "anchor": "5×ATR"},
]}


def _pos(**kw):
    base = {"id": "rp_002268", "code": "002268", "name": "电科网安", "cost_price": 22.82, "shares": 600, "last_price": 27.57, "stop_loss": 24.26, "take_profit": 28.6}
    base.update(kw)
    return base


def _pf(**kw):
    base = {"cash": 42.69, "market_value": 22426.0, "total_assets": 22468.69, "max_single_position_pct": 25.0, "max_total_position_pct": 80.0, "min_cash_reserve_pct": 20.0}
    base.update(kw)
    return base


def test_clear_triggers_on_stop_and_breakdown():
    # 现价跌破止损 → 清仓触发
    s = ps.build_strategy(_pos(), quote=dict(QUOTE, price=24.0, high=24.5, low=23.8), indicators=dict(IND, above_ma20=False, ma_aligned=False, ma5=26, ma10=27, ma20=28), levels={**LEVELS, "stop_loss": 24.26}, mode="close", market=MARKET_WEAK, portfolio=_pf())
    c = s["clear"]
    assert c["eligible"] is True and c["label"] == "清仓"
    assert c["shares"] == 600 and c["price"] == 24.0 and "≤ 止损价" in c["reason"]
    assert c["pnl_amt"] == round((24.0 - 22.82) * 600, 2)
    assert "需清仓" in s["badges"]
    # 未触发
    s2 = ps.build_strategy(_pos(), quote=QUOTE, indicators=IND, levels=LEVELS, mode="close", market=MARKET_WEAK, portfolio=_pf())
    assert s2["clear"]["eligible"] is False and "未触发" in s2["clear"]["reason"]


def test_clear_on_deep_loss_below_ma20():
    ind = dict(IND, ma5=26.0, ma10=27.0, ma20=28.0, above_ma20=False, ma_aligned=False, low_20=20.0)
    s = ps.build_strategy(_pos(cost_price=32.0), quote=dict(QUOTE, price=26.0, high=26.5, low=25.8), indicators=ind, levels={**LEVELS, "stop_loss": 22.0}, mode="close", market=MARKET_WEAK, portfolio=_pf())
    assert s["clear"]["eligible"] is True
    assert "跌破 MA20" in s["clear"]["reason"] and "≤ -5%" in s["clear"]["reason"]


def test_reduce_tiers_and_triggers():
    # 现价 29.0 站上第一目标 28.6 → 第一档已触发；第二/三档未到
    s = ps.build_strategy(_pos(), quote=dict(QUOTE, price=29.0, high=29.2), indicators=IND, levels=LEVELS, mode="close", market=MARKET_WEAK, portfolio=_pf())
    r = s["reduce"]
    assert r["eligible"] is True
    target_tiers = [t for t in r["tiers"] if t["kind"] == "target"]
    assert [t["shares"] for t in target_tiers] == [100, 200, 100]
    assert target_tiers[0]["hit"] is True and target_tiers[1]["hit"] is False
    assert r["triggered"] and r["triggered"][0]["shares"] == 100
    assert "建议减仓" in s["badges"]
    # 加速段浮盈≥25% → 追加 1/3 锁利档（成本 21.0 → 浮盈 31.3%）
    s2 = ps.build_strategy(_pos(cost_price=21.0), quote=QUOTE, indicators=IND, levels=LEVELS, mode="close", market=MARKET_WEAK, portfolio=_pf())
    kinds = [t["kind"] for t in s2["reduce"]["tiers"]]
    assert "profit_lock" in kinds and s2["reduce"]["triggered"]
    assert any(t["kind"] == "profit_lock" and t["shares"] == 200 for t in s2["reduce"]["tiers"])
    # 持仓 200 股：每档不足 1 手 → 不可减仓并给出原因
    s3 = ps.build_strategy(_pos(shares=200), quote=QUOTE, indicators=IND, levels=LEVELS, mode="close", market=MARKET_WEAK, portfolio=_pf())
    assert s3["reduce"]["eligible"] is False and len(s3["reduce"]["skipped"]) == 3
    assert "不足 1 手" in s3["reduce"]["skipped"][0]["note"]


def test_reduce_intraday_fade_and_break():
    ind = dict(IND, stage="early", above_ma20=True)
    q = dict(QUOTE, price=27.0, high=28.0, open=27.2, is_today=True, change_pct=3.8)
    s = ps.build_strategy(_pos(), quote=q, indicators=ind, levels=LEVELS, mode="intraday", market=MARKET_WEAK, portfolio=_pf())
    assert any(t["kind"] == "intraday_fade" for t in s["reduce"]["tiers"])
    # 浮盈≥5% 但跌破 MA20 → 减半
    ind2 = dict(IND, stage="early", above_ma20=False, ma_aligned=False, ma20=28.0, ma10=27.5, ma5=27.0)
    s2 = ps.build_strategy(_pos(), quote=dict(QUOTE, price=27.0, high=27.3, low=26.8), indicators=ind2, levels={**LEVELS, "stop_loss": 22.0}, mode="close", market=MARKET_WEAK, portfolio=_pf())
    assert any(t["kind"] == "trend_break" and t["shares"] == 300 for t in s2["reduce"]["tiers"])


def test_add_eligible_only_when_all_gates_pass():
    ind = dict(IND, stage="early", ma5=27.0, ma10=26.6, ma20=24.0, ma60=20.0, above_ma20=True, ma_aligned=True)
    # 多票组合：该票市值 16380 / 总持仓 50000 = 32.8% 仍 > 25% → 用更分散的持仓（该票 16380 / 80000 = 20.5%）
    pos = _pos(shares=600, cost_price=22.82, stop_loss=24.26, take_profit=28.6)
    pf = _pf(cash=60000.0, market_value=80000.0, total_assets=140000.0)
    s = ps.build_strategy(pos, quote=dict(QUOTE, price=27.3, high=27.5, low=27.0), indicators=ind, levels=LEVELS, mode="close", market=MARKET_OK, portfolio=pf)
    a = s["add"]
    assert a["eligible"] is True and not a["blockers"]
    assert a["first_tier"]["shares"] == 100 and a["first_tier"]["price"] == 27.0
    assert a["new_avg_cost"] and a["new_stop"] and a["new_stop"] < a["new_avg_cost"]
    assert "可加仓" in s["badges"]


def test_add_blockers_weak_market_weight_cash_and_loss():
    ind = dict(IND, stage="early", ma5=27.0, ma10=26.6, ma20=24.0, ma60=20.0, above_ma20=True, ma_aligned=True)
    # 弱势市场 → 大盘闸门 blocker
    s = ps.build_strategy(_pos(), quote=dict(QUOTE, price=27.3, high=27.5, low=27.0), indicators=ind, levels=LEVELS, mode="close", market=MARKET_WEAK, portfolio=_pf(cash=60000.0, market_value=22426.0, total_assets=82426.0))
    assert s["add"]["eligible"] is False
    assert any("大盘风控" in b for b in s["add"]["blockers"]) and any("总仓位上限" in b for b in s["add"]["blockers"])
    # 单票权重 73.8% ≥ 25% / 现金不足 / 总仓位过高
    s2 = ps.build_strategy(_pos(), quote=dict(QUOTE, price=27.3, high=27.5, low=27.0), indicators=ind, levels=LEVELS, mode="close", market=MARKET_OK, portfolio=_pf())
    bl = "；".join(s2["add"]["blockers"])
    assert "单票占持仓市值" in bl and "可用现金" in bl and "总仓位" in bl
    # 未回踩支撑：价格远离 MA5/MA10/MA20
    ind_far = dict(ind, ma5=24.0, ma10=23.5, ma20=23.0)
    s3 = ps.build_strategy(_pos(), quote=dict(QUOTE, price=27.3, high=27.5, low=27.0), indicators=ind_far, levels=LEVELS, mode="close", market=MARKET_OK, portfolio=_pf(cash=60000.0, market_value=22426.0, total_assets=82426.0))
    assert any("未回踩" in b for b in s3["add"]["blockers"])
    # 浮亏 ≤ -3% 不摊薄
    s4 = ps.build_strategy(_pos(cost_price=29.0), quote=dict(QUOTE, price=27.3, high=27.5, low=27.0), indicators=ind, levels=LEVELS, mode="close", market=MARKET_OK, portfolio=_pf(cash=60000.0, market_value=22426.0, total_assets=82426.0))
    assert any("不补仓摊薄" in b for b in s4["add"]["blockers"])


def test_t_trade_reverse_fees_and_blockers():
    s = ps.build_strategy(_pos(), quote=QUOTE, indicators=IND, levels=LEVELS, mode="close", market=MARKET_WEAK, portfolio=_pf())
    t = s["t_trade"]
    assert t["eligible"] is True and t["t_type"] == "reverse_t"
    assert t["shares"] == 200 and t["sell_price"] == 28.4 and t["buy_price"] == 26.74
    assert t["est_fee"] > 0 and t["est_net"] == round(t["gross_profit"] - t["est_fee"], 2)
    assert t["est_net_after_slippage"] < t["est_net"]
    joined = " ".join(t["conditions"])
    assert "T+1" in joined and "失败应对" in joined and "次日做 T 预案" in t["reason"]
    assert "可做T" in s["badges"]
    # 涨停 → 不做 T
    s2 = ps.build_strategy(_pos(), quote=dict(QUOTE, price=27.57, limit_up=27.57), indicators=IND, levels=LEVELS, mode="close", market=MARKET_WEAK, portfolio=_pf())
    assert s2["t_trade"]["eligible"] is False and "涨停" in s2["t_trade"]["reason"]
    # 持股不足 200 股 → 不做 T
    s3 = ps.build_strategy(_pos(shares=100), quote=QUOTE, indicators=IND, levels=LEVELS, mode="close", market=MARKET_WEAK, portfolio=_pf())
    assert s3["t_trade"]["eligible"] is False and "不足 200 股" in s3["t_trade"]["reason"]
    # 振幅不足 → 不做 T
    s4 = ps.build_strategy(_pos(), quote=QUOTE, indicators=dict(IND, swing_pct=1.2), levels=LEVELS, mode="close", market=MARKET_WEAK, portfolio=_pf())
    assert s4["t_trade"]["eligible"] is False and "振幅" in s4["t_trade"]["reason"]
    # 距止损不足 1% → 不做 T
    s5 = ps.build_strategy(_pos(), quote=dict(QUOTE, price=24.4), indicators=IND, levels={**LEVELS, "stop_loss": 24.26}, mode="close", market=MARKET_WEAK, portfolio=_pf())
    assert s5["t_trade"]["eligible"] is False and "止损区" in s5["t_trade"]["reason"]


def test_analysis_integrates_strategy_and_summary_counts():
    r = pa.analyze_position(_pos(), quote=QUOTE, indicators=IND, mode="close", index_chg=0.5, market=MARKET_WEAK, portfolio=_pf())
    assert "strategy" in r and set(r["strategy"]) >= {"clear", "reduce", "add", "t_trade", "badges", "summary"}
    assert r["strategy"]["clear"]["eligible"] is False and r["strategy"]["add"]["eligible"] is False
    assert r["t_ok"] is True and r["t_plan"]["sell_price"] == 28.4
    s = pa.summarize_portfolio({"cash": 42.69, "positions": []}, [r], "close", pa.session_phase(), market=MARKET_WEAK)
    assert s["strategy_counts"] == {"clear": 0, "reduce": 0, "add": 0, "t_trade": 1}
    assert any("策略方案汇总" in a["text"] for a in s["alerts"])
    assert s["action_list"][0]["badges"] and "strategy_summary" in s["action_list"][0]
