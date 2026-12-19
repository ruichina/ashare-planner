"""V2.2 规则单元测试（续）：倒U型RS / 首次突破限流 / 板块去滞后与冷却 / 隔夜高开过滤 / ATR 自适应止盈 / 统一回测执行引擎 / Rank IC。"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ashare_planner.backtest.engine import PortfolioBacktester  # noqa: E402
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


@pytest.fixture()
def v2cfg(cfg) -> dict:
    # 本文件断言 V2.2 倒U型RS/三档止盈等旧规则；正式默认 V2.5 行为由 test_v25_pro.py 覆盖。
    c = copy.deepcopy(cfg["screener"]["strategies"]["mainline_leader_v2"])
    c["risk"].update({"atr_stop_k": 2.2, "max_stop_loss_pct": 9.0})
    c["v24"]["enabled"] = False
    c["v25"]["enabled"] = False
    return c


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


def _rising_index(n: int = 90) -> pd.DataFrame:
    rows = []
    for i in range(n):
        c = 3000 + 8 * i
        rows.append({"date": pd.Timestamp("2025-01-01") + pd.Timedelta(days=i), "open": c, "high": c * 1.002, "low": c * 0.998, "close": c, "volume": 1e8})
    return pd.DataFrame(rows)


def _quotes(price: float = 3712.0) -> pd.DataFrame:
    return pd.DataFrame([
        {"symbol": "sh000001", "name": "上证指数", "price": price, "change_pct": 0.5, "above_ma20": None},
        {"symbol": "sh000300", "name": "沪深300", "price": price, "change_pct": 0.3, "above_ma20": None},
    ])


def _industry(name="电子", rank=1, score=80.0, zdf=1.2, d5=2.0, d20=8.0, up_ratio=0.6, zljlr=10000.0, zljlr_d5=20000.0):
    return {"name": name, "strength_rank": rank, "strength_score": score, "zdf": zdf, "zdf_d5": d5, "zdf_d20": d20, "zdf_d60": 10.0,
            "zgb": f"{int(round(up_ratio * 100))}/100", "zljlr": zljlr, "zljlr_d5": zljlr_d5, "leader_name": "龙头A"}


def _snap(amount: float = 1e9) -> pd.DataFrame:
    codes = ["600000"] * 100 + ["000001"] * 100
    chg = [10.0] * 30 + [3.0] * 70 + [-1.0] * 100
    return pd.DataFrame([{"code": c, "name": "x", "price": 11.0 if p >= 10 else 10.0, "prev_close": 10.0, "high": 11.0 if p >= 10 else 10.3,
                          "change_pct": p, "amount": amount, "limit_up": 11.0} for c, p in zip(codes, chg)])


def _v2_record(**over):
    rec = {"code": "600000", "name": "测试股", "price": 11.6, "change_pct": 3.0, "amount": 5e8, "turnover_rate": 6.0, "float_market_cap": 8e9,
           "stale": False, "adjust": "qfq", "sw_industry": "电子", "trend_ok": True, "stage": "early", "stage_label": "上涨初期", "stage_weight": 1.0,
           "ma5": 11.2, "ma10": 10.8, "ma20": 10.4, "ma60": 9.8, "ma20_slope": 0.15, "ma60_slope": 0.03, "distance_ma20_pct": 5.0, "days_above_ma20": 8,
           "ret5": 4.0, "ret20": 12.0, "ret60": 20.0, "leader_percentile": 0.75, "volume_ratio_20": 2.4, "volume_ratio": 2.4,
           "close_position": 0.85, "upper_shadow_ratio": 0.3, "lower_shadow_ratio": 0.5, "distribution_days": 0, "divergence": False,
           "breakout": None, "pullback": None, "second_breakout": False, "atr": 0.35, "atr_pct": 3.0, "stop_pct": 6.0, "risk_reward": 1.2, "expected_value_pct": -1.0,
           "win_rate_assumed": 0.4, "entry_trigger": 11.6, "support_price": 10.9, "stop_price": 10.9, "box_high": 11.4, "target_gain_pct": 12.0,
           "high_20": 11.6, "prev_high_20": 11.4, "prev_close": 11.26, "volume": 30000, "prev_volume": 20000,
           "target_price": 12.8, "target_basis": "20日箱体前高 12.80", "resistances": [{"label": "20日箱体前高", "price": 12.8}], "support_ma": 10.8}
    rec.update(over)
    return rec


def _ctx_ok(cfg, industries=None):
    c = MarketContext(cfg, FakeFetcher(_quotes(), industries or [_industry()], _rising_index()))
    c.load_market(snapshot=_snap())
    c.load_industries()
    return c


# ---------------- 倒 U 型 RS ----------------
def test_rs_inverted_u_shape():
    s = MainlineLeaderStrategy()
    rc = {"rs_full_lo": 0.65, "rs_full_hi": 0.85, "rs_hot_percentile": 0.90, "rs_hot_mid_score": 70.0, "rs_hot_score": 45.0}
    mid, note = s._rs_inverted_u(2.0, 1.0, 0.75, 0.10, rc)
    # 基础分 100 + 有限超额加分 1.3，但总分封顶 100；用中低分位验证有限加分（不会被超额无限推高）
    assert mid == pytest.approx(100.0, abs=0.01) and "满分区间" in note
    low, _ = s._rs_inverted_u(2.0, 0.0, 0.575, 0.10, rc)   # base 80 + min(10, 0.5×2)=1
    high, _ = s._rs_inverted_u(40.0, 0.0, 0.575, 0.10, rc)  # base 80 + 10（封顶）
    assert low == pytest.approx(81.0, abs=0.05) and high == pytest.approx(90.0, abs=0.05)
    # 分位 > 0.85 后梯度减分，> 0.90 情绪高标继续按梯度扣分（0.90→0.95: 70→57.5；0.95→1.0: 57.5→45）
    hot88, _ = s._rs_inverted_u(0.0, 0.0, 0.88, 0.10, rc)
    hot92, _ = s._rs_inverted_u(0.0, 0.0, 0.92, 0.10, rc)
    hot97, _ = s._rs_inverted_u(0.0, 0.0, 0.97, 0.10, rc)
    assert hot88 == pytest.approx(82.0, abs=0.1) and hot92 == pytest.approx(65.0, abs=0.1) and hot97 == pytest.approx(52.5, abs=0.1)
    assert mid > hot88 > hot92 > hot97
    # 超额只给有限加分：excess_market 10% 与 500% 都只 +5 分（上限 +10），且总分封顶 100（不再随超额无限上升）
    a, _ = s._rs_inverted_u(10.0, 0.0, 0.75, 0.10, rc)
    b, _ = s._rs_inverted_u(500.0, 0.0, 0.75, 0.10, rc)
    assert a == pytest.approx(100.0, abs=0.01) and b == pytest.approx(100.0, abs=0.01)
    c, _ = s._rs_inverted_u(10.0, 5.0, 0.75, 0.10, rc)
    assert c == pytest.approx(100.0, abs=0.01)  # 封顶后不会超过 100
    # ret20 > 35% 触发过热惩罚
    over, note2 = s._rs_inverted_u(2.0, 1.0, 0.75, 0.40, rc)
    assert over < mid and "过热惩罚" in note2


def test_evaluate_one_no_longer_requires_rank_ge_080(cfg, v2cfg):
    ctx = _ctx_ok(cfg)
    strat = MainlineLeaderStrategy()
    # 分位 0.60 < 0.80：旧版硬门槛会直接剔除；新版只按倒U型给分
    r = _v2_record(leader_percentile=0.60, risk_reward=1.0, expected_value_pct=-2.0, stop_pct=6.0)
    v2 = copy.deepcopy(v2cfg)
    v2["risk"].update({"min_risk_reward": 0.5, "min_expected_value_pct": -5.0})
    v2["min_score"] = 40.0
    res = strat.evaluate_one(r, v2, ctx)
    assert res is not None and 60.0 <= res["metrics"]["sub_scores"]["rs"] < 100.0
    # 板块资金为净流出（fund_positive_days<2）不再一票否决
    ctx2 = _ctx_ok(cfg, [_industry(name="煤炭", zljlr=-500.0, zljlr_d5=200.0)])
    r2 = _v2_record(sw_industry="煤炭")
    res2 = strat.evaluate_one(r2, v2, ctx2)
    assert res2 is not None and res2["metrics"]["sector_quality"] == "ok"


def test_sector_overheated_requires_two_day_top3_streak(cfg):
    rows = [_industry(name="电子", rank=1, zdf=3.0, up_ratio=0.9), _industry(name="银行", rank=2, zdf=1.0, up_ratio=0.6)]
    # 历史连续 2 日涨幅榜前 3（含今日共 3 日连续）且上涨占比 0.9 > 0.85 → overheated
    heat = [{"date": "2026-12-17", "industries": {"电子": {"turnover": 100.0, "zdf": 3.0}, "银行": {"turnover": 50.0, "zdf": 0.5}}},
            {"date": "2026-12-18", "industries": {"电子": {"turnover": 110.0, "zdf": 2.0}, "银行": {"turnover": 50.0, "zdf": 0.2}}}]
    c = MarketContext(cfg, FakeFetcher(_quotes(), rows, _rising_index()))
    c._load_heat_history = lambda: heat  # type: ignore[method-assign]
    c._save_heat_snapshot = lambda rows: None  # type: ignore[method-assign]
    c.load_industries()
    assert c.sector_status("电子")["overheated"] is True
    assert c.sector_status("银行")["overheated"] is False


# ---------------- 首次突破限流 ----------------
def test_is_first_breakout_rejects_recent_big_yang_or_limit_up():
    n = 40
    df = pd.DataFrame({"date": pd.date_range("2026-01-01", periods=n), "open": [10.0] * n, "high": [10.2] * n, "low": [9.8] * n,
                       "close": [10.0] * n, "volume": [1e5] * n, "pct_chg": [0.5] * n})
    assert is_first_breakout(df, n - 1) == (True, "")
    df.loc[n - 10, "pct_chg"] = 8.5     # >7% 大阳线
    clean, why = is_first_breakout(df, n - 1)
    assert clean is False and "大阳线" in why
    df.loc[n - 10, "pct_chg"] = 0.5
    df.loc[n - 5, "pct_chg"] = 9.9      # 涨停
    clean2, why2 = is_first_breakout(df, n - 1)
    assert clean2 is False and "涨停" in why2
    # 只检查 idx 之前（不含当日）
    df.loc[n - 5, "pct_chg"] = 0.5
    df.loc[n - 1, "pct_chg"] = 9.9
    assert is_first_breakout(df, n - 1) == (True, "")


# ---------------- 隔夜高开过滤 / ATR 自适应移动止盈 ----------------
def _breakout_plan(cfg):
    planner = TradePlanner(cfg)
    m = {"close": 11.6, "price": 11.6, "stage": "breakout", "stage_label": "主升浪突破", "entry_trigger": 11.6, "support_price": 10.9, "stop_price": 10.9,
         "stop_pct": 6.03, "atr": 0.35, "atr_pct": 3.02, "atr_stop": 10.83, "target_gain_pct": 10.34, "risk_reward": 1.71, "expected_value_pct": 1.0,
         "ma5": 11.2, "ma10": 10.8, "ma20": 10.4, "high_20": 11.6, "high_5": 11.5, "target_price": 12.8, "target_basis": "20日箱体前高 12.80",
         "support_ma": 10.8, "distance_ma20_pct": 5.0, "resistances": [{"label": "20日箱体前高", "price": 12.8}, {"label": "60日波段高点", "price": 13.6}],
         "breakout": {"breakout_level": 11.4}, "pullback": None, "sw_industry": "电子", "warnings": [], "market_blocked": False}
    risk_on = {"state": "risk_on", "max_total_position_pct": 80.0, "allow_new_positions": True, "label": "risk_on", "as_of": "2026-12-17"}
    return planner.build_plan({"code": "600000", "name": "测试股", "price": 11.6, "score": 78.0, "rating": "B", "reasons": ["r"], "metrics": m}, risk_on)


def test_overnight_gap_vetoes_breakout_chase_only(cfg, tmp_path):
    plan = _breakout_plan(cfg)
    assert plan["entry_mode"] == "breakout" and plan["overnight_gap_filter"]["max_open_gap_pct"] == 2.5
    storage = Storage(tmp_path / "gap.sqlite3", initial_capital=100000.0)
    storage.save_plans("2026-12-17", [plan])
    trader = PaperTrader(cfg, storage)
    # 次日高开 +4%（开盘 12.06 > 昨收 11.6×1.04），现价 12.1 高于触发价但未超追高上限 11.6×1.015=11.77？→ 超过上沿本身也会不追；
    # 这里用开盘 +3.0% 且现价仍 <= 上沿的情形：上沿 11.77，昨收 11.42 → 开盘 11.77 正好 +3.06%
    p = copy.deepcopy(plan)
    p["plan_id"] = "600000@2026-12-17"
    p["entry_range_high"] = 11.77
    p["entry_trigger_price"] = 11.60
    p["entry_batches"][0]["price"] = 11.60
    evs = trader.process(p, 11.65, "2026-12-18", quote={"open": 11.77, "prev_close": 11.42})
    types = [e["event_type"] for e in evs]
    assert "gap_veto" in types and "buy_trigger" not in types
    st = trader.get_state(p)
    assert st["status"] == "watching" and st["remaining_shares"] == 0 and "隔夜高开" in st["notes"][-1]
    storage.close()


def test_adaptive_trailing_distance_formula(cfg, tmp_path):
    storage = Storage(tmp_path / "trail.sqlite3", initial_capital=100000.0)
    trader = PaperTrader(cfg, storage)
    st = {"trailing": {"trail_distance_pct": 5.0, "tighten_after_gain_pct": 15.0, "tighten_distance_pct": 3.0, "adaptive_atr": True}}
    # clamp(1.2×ATR%, 4%, 8%)：ATR 2% → 2.4% 被下限拉到 4%；ATR 5% → 6%；ATR 9% → 10.8% 被上限压到 8%
    assert trader._adaptive_trailing_distance(st, 2.0, 9.0) == pytest.approx(4.0)
    assert trader._adaptive_trailing_distance(st, 5.0, 9.0) == pytest.approx(6.0)
    assert trader._adaptive_trailing_distance(st, 9.0, 9.0) == pytest.approx(8.0)
    # 浮盈 ≥15% 后收紧：dd−1.5，且不低于 3%
    assert trader._adaptive_trailing_distance(st, 5.0, 16.0) == pytest.approx(4.5)
    assert trader._adaptive_trailing_distance(st, 2.0, 16.0) == pytest.approx(3.0)
    # 无 ATR 时退回固定值
    assert trader._adaptive_trailing_distance(st, None, 9.0) == pytest.approx(5.0)
    storage.close()


# ---------------- 统一回测执行引擎 ----------------
def _tiny_panel():
    dates = list(pd.bdate_range("2026-06-01", periods=12).strftime("%Y-%m-%d"))
    rows = []
    for i, d in enumerate(dates):
        c = 10.0 + 0.05 * i
        rows.append({"date": d, "open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 1e6, "name": "测试股"})
    df = pd.DataFrame(rows)
    # 次日盘中回落到低吸区间 [10.20, 10.60] 内（开盘 10.24，最低 10.22）
    df.loc[1, ["open", "high", "low", "close"]] = [10.24, 10.32, 10.22, 10.28]
    return df, dates


def _plan_for_bt(cfg, mode="dip"):
    dates = list(pd.bdate_range("2026-06-01", periods=12).strftime("%Y-%m-%d"))
    plan = _breakout_plan(cfg)
    plan["plan_id"] = f"600000@{dates[0]}"
    plan["actionable"] = True
    plan["allocated_position_pct"] = 16.0
    plan["entry_mode"] = mode
    plan["entry_trigger_price"] = 10.50
    plan["entry_range_low"] = 10.20
    plan["entry_range_high"] = 10.60
    plan["entry_batches"] = [{"batch": 1, "price": 10.50, "shares": 500, "ratio": 0.4, "requires": "breakout"},
                             {"batch": 2, "price": 10.30, "shares": 300, "ratio": 0.3, "requires": "pullback"}]
    plan["stop_loss_price"] = 10.00
    plan["take_profit_targets"] = [{"batch": 1, "price": 10.80, "reduce_ratio": 0.5, "gain_pct": 2.86},
                                   {"batch": 2, "price": 11.20, "reduce_ratio": 0.5, "gain_pct": 6.67}]
    plan["trade_date"] = dates[0]
    return plan


def test_backtest_v2_plans_executes_trigger_t1_and_costs(cfg):
    df, dates = _tiny_panel()
    panel = {"600000": df}
    bt = PortfolioBacktester(cfg, panel, dates, {"600000": "电子"})
    plan = _plan_for_bt(cfg)
    sigs = {dates[0]: [{"code": "600000", "name": "测试股", "score": 80.0, "reason": "t", "plan": plan, "factors": {}}]}
    res = bt.run(sigs, hold_days=5)
    buys = [t for t in res["trades"] if t["side"] == "buy"]
    assert len(buys) >= 1 and buys[0]["date"] == dates[1] and buys[0]["shares"] % 100 == 0
    assert res["equity_curve"][0]["positions"] == 0   # T 日收盘出信号，T 日不成交
    # T+1 当日不能卖：最早卖出日期晚于买入日
    sells = [t for t in res["trades"] if t["side"] == "sell"]
    assert all(s["date"] > buys[0]["date"] for s in sells)
    assert res["metrics"]["total_fees"] > 0
    # 费用：佣金万 2.5（最低 5）+ 过户费 + 卖出印花税；滑点 5bp
    amt = buys[0]["amount"]
    assert buys[0]["fee"] == pytest.approx(max(5.0, amt * 0.00025) + amt * 0.00001, abs=0.02)
    # 开盘一字涨停不追
    df2 = df.copy()
    i1 = 1
    pc = float(df2.loc[i1 - 1, "close"])
    df2.loc[i1, ["open", "high", "low", "close"]] = [round(pc * 1.1, 2)] * 4
    res2 = PortfolioBacktester(cfg, {"600000": df2}, dates, {"600000": "电子"}).run(sigs, hold_days=5)
    assert [t for t in res2["trades"] if t["side"] == "buy"] == []


def test_backtest_v2_plans_gap_veto_for_breakout(cfg):
    df, dates = _tiny_panel()
    plan = _plan_for_bt(cfg, mode="breakout")
    plan["entry_trigger_price"] = 10.40
    plan["entry_range_low"] = 10.40
    plan["entry_range_high"] = 10.56   # 追高上限 +1.5%
    plan["entry_batches"][0]["price"] = 10.40
    df2 = df.copy()
    # T+1 开盘 10.75（昨收 10.05 → +6.97% > 2.5%，且低于涨停）；盘中回落触及触发价 → 仍不追
    df2.loc[1, ["open", "high", "low", "close"]] = [10.75, 10.80, 10.40, 10.50]
    sigs = {dates[0]: [{"code": "600000", "name": "测试股", "score": 80.0, "reason": "t", "plan": plan}]}
    res = PortfolioBacktester(cfg, {"600000": df2}, dates, {"600000": "电子"}).run(sigs, hold_days=5)
    assert [t for t in res["trades"] if t["side"] == "buy"] == []


# ---------------- 因子 IC ----------------
def test_spearman_and_factor_ic_analysis():
    assert spearman_ic([1, 2, 3, 4, 5], [2, 4, 6, 8, 10]) == pytest.approx(1.0)
    assert spearman_ic([1, 2, 3, 4, 5], [10, 8, 6, 4, 2]) == pytest.approx(-1.0)
    assert spearman_ic([1, 2, 3], [1, 2, 3]) is None  # 样本 <5
    recs = []
    for i in range(20):
        f = {"market": 50 + i, "sector": 80 - i, "rs": 50 + (i % 5), "pattern": 60 + i, "volume_price": 70 - i, "risk_reward": 50 + (i % 7)}
        recs.append({"factors": f, "excess5": 0.5 * i, "excess10": -0.3 * i})
    ic = factor_ic_analysis(recs, horizons=(5, 10))
    assert set(ic["factors"]) == {"market", "sector", "rs", "pattern", "vp", "rr"}
    assert ic["factors"]["market"]["5d"]["rank_ic"] == pytest.approx(1.0)
    assert ic["factors"]["market"]["10d"]["rank_ic"] == pytest.approx(-1.0)
    assert ic["factors"]["market"]["5d"]["high_minus_low_pct"] > 0
    assert ic["factors"]["sector"]["5d"]["high_minus_low_pct"] < 0
    assert ic["factors"]["rs"]["5d"]["n"] == 20
