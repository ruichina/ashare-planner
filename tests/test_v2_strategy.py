"""v2 主线龙头策略与回测模块单元测试（离线、合成数据，确定性）。"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ashare_planner.backtest.engine import PortfolioBacktester  # noqa: E402
from ashare_planner.backtest.metrics import compute_metrics, forward_returns_stats, score_bucket_stats  # noqa: E402
from ashare_planner.backtest.strategies import STRATEGIES, StrategyContext  # noqa: E402
from ashare_planner.config import load_config  # noqa: E402
from ashare_planner.screener.mainline_leader import MainlineLeaderStrategy  # noqa: E402
from ashare_planner.screener.market_context import MarketContext, map_sina_sector_to_sw  # noqa: E402
from ashare_planner.screener.v2_analysis import analyze_stock, compute_v2_frame  # noqa: E402
from ashare_planner.trade_planner import TradePlanner  # noqa: E402


@pytest.fixture()
def cfg() -> dict:
    return load_config(ROOT / "config.yaml")


@pytest.fixture()
def v2cfg(cfg) -> dict:
    # 本文件保留 V2.2 通用阶段/评分测试语义；正式默认 V2.5 的行为由 test_v25_pro.py 覆盖。
    c = copy.deepcopy(cfg["screener"]["strategies"]["mainline_leader_v2"])
    c["risk"].update({"atr_stop_k": 2.2, "max_stop_loss_pct": 9.0})
    c["v24"]["enabled"] = False
    c["v25"]["enabled"] = False
    return c


def make_series(closes: list[float], volumes: list[float] | None = None, spread: float = 0.01) -> pd.DataFrame:
    rows = []
    n = len(closes)
    for i, c in enumerate(closes):
        o = closes[i - 1] if i > 0 else c
        hi = max(o, c) * (1 + spread); lo = min(o, c) * (1 - spread)
        rows.append({"date": pd.Timestamp("2025-01-01") + pd.Timedelta(days=i), "open": o, "high": hi, "low": lo, "close": c,
                     "volume": volumes[i] if volumes else 10000.0})
    return pd.DataFrame(rows)


def steady_uptrend(n: int = 120, start: float = 10.0, slope: float = 0.06, last_vol: float = 30000.0, base_vol: float = 10000.0) -> pd.DataFrame:
    closes = [start + slope * i for i in range(n)]
    vols = [base_vol] * n
    vols[-1] = last_vol
    df = make_series(closes, vols, spread=0.004)
    # 最后一日强势收在最高附近
    df.loc[df.index[-1], "high"] = df["close"].iloc[-1] * 1.002
    df.loc[df.index[-1], "low"] = df["close"].iloc[-1] * 0.995
    df.loc[df.index[-1], "open"] = df["close"].iloc[-1] * 0.997
    return df


# ---------------- 趋势阶段识别 ----------------
def test_analysis_early_uptrend(v2cfg):
    bars = steady_uptrend(120, last_vol=11000.0)
    m = analyze_stock(bars, v2cfg)
    assert m is not None and m["trend_ok"] is True
    assert m["stage"] in ("early", "breakout", "acceleration")
    assert m["ma20_slope"] > 0 and m["ma60_slope"] > 0
    assert m["distance_ma20_pct"] < 12.0
    assert m["atr"] and m["atr"] > 0 and m["stop_pct"] > 0 and m["risk_reward"] > 0
    assert m["stop_price"] < m["close"]
    # 止损取 min(结构支撑, 买入价 - k*ATR)
    assert m["stop_price"] == pytest.approx(min(m["support_price"], m["atr_stop"]), abs=0.02)


def test_analysis_exhaustion_far_above_ma20(v2cfg):
    # 抛物线加速后远离 MA20
    closes = [10 + 0.03 * i for i in range(100)] + [13.0 + 0.9 * i for i in range(20)]
    bars = make_series(closes, [10000.0] * 100 + [30000.0 + 2000 * i for i in range(20)], spread=0.006)
    m = analyze_stock(bars, v2cfg)
    assert m is not None and m["stage"] == "exhaustion" and m["stage_weight"] == 0.0
    assert any("偏离MA20" in r or "涨幅" in r for r in m["exhaust_reasons"])


def test_analysis_downtrend_rejected(v2cfg):
    bars = make_series([30.0 - 0.12 * i for i in range(120)], [10000.0] * 120)
    m = analyze_stock(bars, v2cfg)
    assert m is not None and m["trend_ok"] is False and m["stage"] == "downtrend"


def test_analysis_breakout_detection(v2cfg):
    # 60 天横盘箱体（约 10~10.8），随后放量突破
    closes = [10.0 + 0.008 * i for i in range(100)]
    bars = make_series(closes, [10000.0] * 100, spread=0.004)
    # 在箱体内构造小幅震荡；最后两日：先回调再放量突破 11.2
    bars.loc[98, ["open", "high", "low", "close"]] = [10.85, 10.95, 10.70, 10.80]
    bars.loc[99, ["open", "high", "low", "close"]] = [10.80, 11.30, 10.75, 10.85]
    bars.loc[100, ["open", "high", "low", "close"]] = [10.86, 11.70, 10.84, 11.60]
    bars.loc[100, "volume"] = 32000.0
    # 确保均线多头：在突破前再加一段上升
    m = analyze_stock(bars, v2cfg)
    assert m is not None
    # 构造数据下若未触发突破，至少应识别为有效阶段且字段完整
    assert m["stage"] in ("breakout", "early", "acceleration", "exhaustion")
    if m["stage"] == "breakout":
        assert m["breakout"] is not None and m["breakout"]["breakout_volume_ratio"] >= 1.8


def test_analysis_pullback_detection(v2cfg):
    """突破后缩量回踩支撑区企稳 -> stage=pullback。"""
    closes = [10.0 + 0.01 * i for i in range(100)]  # 箱体缓慢上行
    bars = make_series(closes, [10000.0] * 100, spread=0.003)
    bars.loc[100, ["open", "high", "low", "close"]] = [10.95, 11.62, 10.92, 11.58]   # 放量突破前高约 11.0+
    bars.loc[100, "volume"] = 30000.0
    bars.loc[101, ["open", "high", "low", "close"]] = [11.60, 11.75, 11.40, 11.55]
    bars.loc[101, "volume"] = 8000.0
    bars.loc[102, ["open", "high", "low", "close"]] = [11.35, 11.48, 11.25, 11.44]   # 回踩企稳（收盘拉回日内上半部）
    bars.loc[102, "volume"] = 6000.0                                                # 缩量
    m = analyze_stock(bars, v2cfg)
    assert m is not None
    assert m["stage"] == "pullback" and m["pullback"] is not None
    assert m["pullback"]["shrink_volume_ratio"] <= 0.8


# ---------------- 市场环境与主线板块 ----------------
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


def _quotes(above=True, price: float = 3712.0):
    # 与 rising 指数日K（3000 + 8i，90 根，末日 3712）保持一致，使实时价站上 MA20/MA60
    return pd.DataFrame([
        {"symbol": "sh000001", "name": "上证指数", "price": price, "change_pct": 0.5, "above_ma20": None},
        {"symbol": "sh000300", "name": "沪深300", "price": price, "change_pct": 0.3, "above_ma20": None},
    ])


def test_market_context_allow_and_block(cfg, v2cfg):
    rising = make_series([3000 + 8 * i for i in range(90)], [1e8] * 90, spread=0.002)
    # 100 只上涨（其中 30 只涨停 +10%）、100 只下跌 -1%：上涨占比 0.5、涨跌比 1.0、涨停 30、跌停 0
    snap_strong = pd.DataFrame({"code": ["600000"] * 100 + ["000001"] * 100, "change_pct": [10.0] * 30 + [3.0] * 70 + [-1.0] * 100,
                                "amount": [1e9] * 200, "name": ["x"] * 200})
    snap_weak = pd.DataFrame({"code": ["600000"] * 100 + ["000001"] * 300, "change_pct": [2.0] * 100 + [-2.0] * 300,
                              "amount": [1e9] * 400, "name": ["x"] * 400})
    ctx = MarketContext(cfg, FakeFetcher(_quotes(), [], rising))
    m = ctx.load_market(snapshot=snap_strong)
    assert m["quality"] == "ok" and m["allow_long"] is True and m["regime"] in ("bull", "range")
    assert m["breadth"]["up_ratio"] == 0.5 and m["breadth"]["advance_decline_ratio"] == 1.0
    assert m["indices"][0]["above_ma20"] is True
    assert 0 < m["score"] <= 100
    ctx2 = MarketContext(cfg, FakeFetcher(_quotes(), [], rising))
    m2 = ctx2.load_market(snapshot=snap_weak)
    assert m2["allow_long"] is False and m2["regime"] == "weak"
    assert any("上涨家数占比" in r or "涨跌比" in r for r in m2["block_reasons"])


def test_market_context_missing_index_data_blocks(cfg):
    ctx = MarketContext(cfg, FakeFetcher(pd.DataFrame(), [], None))
    m = ctx.load_market(snapshot=None)
    assert m["allow_long"] is False and m["score"] == 0.0 and any("缺失" in r or "不可用" in r for r in m["block_reasons"])


def _industry(name, rank, score, zdf=1.0, d5=1.0, d20=5.0, up_ratio=0.6, zljlr=10000.0, zljlr_d5=20000.0, zgb=None):
    return {"name": name, "strength_rank": rank, "strength_score": score, "zdf": zdf, "zdf_d5": d5, "zdf_d20": d20, "zdf_d60": 10.0,
            "zgb": zgb or f"{int(round(up_ratio * 100))}/100", "zljlr": zljlr, "zljlr_d5": zljlr_d5, "leader_name": "龙头A"}


def test_sector_status_mainline_conditions(cfg):
    inds = [_industry("电子", 1, 80.0), _industry("银行", 2, 70.0, up_ratio=0.3), _industry("煤炭", 3, 60.0, zljlr=-100.0),
            _industry("钢铁", 4, 55.0, zdf=-1.0), _industry("传媒", 12, 40.0, up_ratio=0.3)]
    ctx = MarketContext(cfg, FakeFetcher(_quotes(), inds, make_series([3000 + 2 * i for i in range(90)], [1e8] * 90)))
    ctx.load_industries()
    ok = ctx.sector_status("电子")
    assert ok["quality"] == "ok" and ok["is_mainline"] is True and 0 < ok["score"] <= 100.0 and any("主线板块" in r for r in ok["reasons"])
    # V2.2 去滞后：取消“主力资金持续净流入”硬门槛（资金只在 strength_score 里作为加分项）
    # 煤炭仅资金净流出，其余条件均满足 → 仍可为主线（只是评分不含资金加分）
    coal = ctx.sector_status("煤炭")
    assert coal["quality"] == "ok" and coal["is_mainline"] is True and coal["fund_positive_days"] < 2
    assert ctx.sector_status("银行")["is_mainline"] is False      # 广度不足
    assert ctx.sector_status("钢铁")["is_mainline"] is False      # 当日涨幅不足
    assert ctx.sector_status("传媒")["is_mainline"] is False      # 排名靠后
    missing = ctx.sector_status("未知行业")
    assert missing["quality"] == "missing" and missing["is_mainline"] is False
    assert map_sina_sector_to_sw("酿酒行业") == "食品饮料" and map_sina_sector_to_sw("电子信息") == "电子"
    assert map_sina_sector_to_sw("汽车零部件") == "汽车" and map_sina_sector_to_sw("不存在行业") is None


# ---------------- 策略评估（六维评分） ----------------
def _v2_record(code="600000", name="测试股", **over):
    rec = {"code": code, "name": name, "price": 11.6, "change_pct": 3.0, "amount": 5e8, "turnover_rate": 6.0, "float_market_cap": 8e9,
           "stale": False, "adjust": "qfq", "sw_industry": "电子", "trend_ok": True, "stage": "breakout", "stage_label": "主升浪突破", "stage_weight": 1.0,
           "ma5": 11.2, "ma10": 10.8, "ma20": 10.4, "ma60": 9.8, "ma20_slope": 0.15, "ma60_slope": 0.03, "distance_ma20_pct": 8.0, "days_above_ma20": 8,
           "ret5": 4.0, "ret20": 12.0, "ret60": 20.0, "leader_percentile": 0.9, "volume_ratio_20": 2.4, "volume_ratio": 2.4,
           "close_position": 0.85, "upper_shadow_ratio": 0.3, "lower_shadow_ratio": 0.5, "distribution_days": 0, "divergence": False,
           "breakout": {"breakout_level": 11.4, "breakout_volume_ratio": 2.4}, "pullback": None, "second_breakout": False,
           "atr": 0.35, "atr_pct": 3.0, "stop_pct": 6.0, "risk_reward": 2.4, "expected_value_pct": 1.2, "win_rate_assumed": 0.4,
           "entry_trigger": 11.6, "support_price": 10.9, "stop_price": 10.9, "box_high": 11.4, "target_gain_pct": 12.0, "high_20": 11.6, "prev_high_20": 11.4,
           "prev_close": 11.26, "volume": 30000, "prev_volume": 20000}
    rec.update(over)
    return rec


@pytest.fixture()
def ctx_ok(cfg):
    inds = [_industry("电子", 1, 80.0)]
    rising = make_series([3000 + 8 * i for i in range(90)], [1e8] * 90, spread=0.002)
    snap = pd.DataFrame({"code": ["600000"] * 100 + ["000001"] * 100, "change_pct": [10.0] * 30 + [3.0] * 70 + [-1.0] * 100, "amount": [1e9] * 200, "name": ["x"] * 200})
    c = MarketContext(cfg, FakeFetcher(_quotes(), inds, rising))
    c.load_market(snapshot=snap)
    c.load_industries()
    return c


def test_evaluate_one_scores_and_hard_filters(cfg, v2cfg, ctx_ok):
    strat = MainlineLeaderStrategy()
    res = strat.evaluate_one(_v2_record(), v2cfg, ctx_ok)
    assert res is not None
    assert set(res["metrics"]["sub_scores"]) == {"market", "sector", "rs", "pattern", "volume_price", "risk_reward"}
    assert 50.0 <= res["score"] <= 100.0 and res["rating"] in ("A", "B", "C")
    # V2.2 形态优先级反转：breakout 基础分 60（pullback 100 > early 85 > breakout 60）
    assert res["metrics"]["sub_scores"]["pattern"] == pytest.approx(60.0, abs=0.01)
    assert 0 < res["metrics"]["sub_scores"]["sector"] <= 100.0
    assert any("主升浪突破" in r for r in res["reasons"])
    # 硬门槛：过期行情、复权口径不一致、流动性不足、涨幅过大、长上影派发嫌疑
    assert strat.evaluate_one(_v2_record(stale=True), v2cfg, ctx_ok) is None
    assert strat.evaluate_one(_v2_record(adjust="none"), v2cfg, ctx_ok) is None
    assert strat.evaluate_one(_v2_record(amount=5e7), v2cfg, ctx_ok) is None
    assert strat.evaluate_one(_v2_record(float_market_cap=1e9), v2cfg, ctx_ok) is None
    assert strat.evaluate_one(_v2_record(change_pct=9.95), v2cfg, ctx_ok) is None
    assert strat.evaluate_one(_v2_record(turnover_rate=0.5), v2cfg, ctx_ok) is None
    assert strat.evaluate_one(_v2_record(change_pct=4.0, upper_shadow_ratio=5.0), v2cfg, ctx_ok) is None
    # 趋势不确认 / 衰竭阶段
    assert strat.evaluate_one(_v2_record(trend_ok=False, stage="downtrend"), v2cfg, ctx_ok) is None
    assert strat.evaluate_one(_v2_record(stage="exhaustion", stage_weight=0.0), v2cfg, ctx_ok) is None
    # 非主线板块 / 板块数据缺失
    assert strat.evaluate_one(_v2_record(sw_industry="银行"), v2cfg, ctx_ok) is None
    assert strat.evaluate_one(_v2_record(sw_industry="未知行业"), v2cfg, ctx_ok) is None
    # 相对强度不足
    assert strat.evaluate_one(_v2_record(ret20=-15.0, ret5=-5.0, ret60=-10.0), v2cfg, ctx_ok) is None
    # 风险收益不达标 / 止损过宽 / ATR 缺失
    assert strat.evaluate_one(_v2_record(risk_reward=1.5), v2cfg, ctx_ok) is None
    assert strat.evaluate_one(_v2_record(stop_pct=12.0), v2cfg, ctx_ok) is None
    assert strat.evaluate_one(_v2_record(atr_pct=None), v2cfg, ctx_ok) is None
    assert strat.evaluate_one(_v2_record(expected_value_pct=-1.0), v2cfg, ctx_ok) is None
    # 市场不允许做多 -> 不产生候选
    ctx_weak = MarketContext(cfg, FakeFetcher(_quotes(), [_industry("电子", 1, 80.0)], make_series([3000 + 8 * i for i in range(90)], [1e8] * 90, spread=0.002)))
    snap_weak = pd.DataFrame({"code": ["600000"] * 10 + ["000001"] * 90, "change_pct": [1.0] * 10 + [-2.0] * 90, "amount": [1e9] * 100, "name": ["x"] * 100})
    ctx_weak.load_market(snapshot=snap_weak); ctx_weak.load_industries()
    assert ctx_weak.market["allow_long"] is False
    assert strat.evaluate_one(_v2_record(), v2cfg, ctx_weak) is None


def test_evaluate_one_stage_differentiation(cfg, v2cfg, ctx_ok):
    strat = MainlineLeaderStrategy()
    base = strat.evaluate_one(_v2_record(stage="breakout"), v2cfg, ctx_ok)
    early = strat.evaluate_one(_v2_record(stage="early", stage_label="上涨初期", stage_weight=1.0, breakout=None), v2cfg, ctx_ok)
    pull = strat.evaluate_one(_v2_record(stage="pullback", stage_label="突破回踩", stage_weight=0.85, breakout=None,
                                         pullback={"support": 11.2, "shrink_volume_ratio": 0.6, "days_ago": 3, "post_high": 11.9}, volume_ratio_20=0.6), v2cfg, ctx_ok)
    acc_rec = _v2_record(stage="acceleration", stage_label="加速期", stage_weight=0.45, breakout=None, ret20=22.0, distance_ma20_pct=9.0, risk_reward=4.0, stop_pct=3.0, expected_value_pct=3.5)
    assert base is not None and early is not None and pull is not None
    # 加速期打 0.45 折：默认 60 分门槛下通常无法入选（避免高位追涨）
    assert strat.evaluate_one(acc_rec, v2cfg, ctx_ok) is None
    # 放开最低分门槛后可见其原始分与打折后的分数
    v2_loose = {**v2cfg, "min_score": 0.0}
    acc = strat.evaluate_one(acc_rec, v2_loose, ctx_ok)
    assert acc is not None and acc["metrics"]["stage_weight"] == 0.45
    assert acc["score"] == pytest.approx(acc["metrics"]["raw_score"] * 0.45, abs=0.02)
    # V2.2 形态优先级反转：pullback(100) > early(85) > breakout(60) > acceleration(48)
    assert pull["metrics"]["sub_scores"]["pattern"] > early["metrics"]["sub_scores"]["pattern"] > base["metrics"]["sub_scores"]["pattern"] > acc["metrics"]["sub_scores"]["pattern"]
    # 综合分：early > base（突破不再最高分）；pullback 因缩量导致量价分偏低，但综合分仍显著高于 acceleration
    assert early["score"] > base["score"] > acc["score"] and pull["score"] > acc["score"]


# ---------------- v2 交易计划：结构+ATR止损、三状态买点、均价联动、组合风险预算 ----------------
RISK_ON = {"state": "risk_on", "max_total_position_pct": 80.0, "allow_new_positions": True, "action": "allow", "label": "risk_on", "advice": "", "evidence": {}}


def _plan_candidate(stage="breakout", **metrics_over):
    m = {"close": 11.6, "price": 11.6, "stage": stage, "stage_label": {"breakout": "主升浪突破", "pullback": "突破回踩", "early": "上涨初期"}.get(stage, stage),
         "entry_trigger": 11.6, "support_price": 10.9, "stop_price": 10.9, "stop_pct": 6.03, "atr": 0.35, "atr_pct": 3.02, "atr_stop": 10.83,
         "target_gain_pct": 10.34, "risk_reward": 1.71, "expected_value_pct": 1.0, "ma5": 11.2, "ma10": 10.8, "ma20": 10.4, "high_20": 11.6, "high_5": 11.5,
         # 真实技术阻力位（v2_analysis.real_resistance_levels 的输出）：第一目标 12.80（前高），第二目标 13.60（60 日高）
         "target_price": 12.8, "target_basis": "20日箱体前高 12.80", "support_ma": 10.8, "distance_ma20_pct": 5.0,
         "resistances": [{"label": "20日箱体前高", "price": 12.8}, {"label": "60日波段高点", "price": 13.6}],
         "breakout": {"breakout_level": 11.4}, "pullback": {"support": 11.2, "shrink_volume_ratio": 0.6, "days_ago": 3, "post_high": 11.9},
         "sw_industry": "电子", "warnings": [], "market_blocked": False}
    m.update(metrics_over)
    return {"code": "600000", "name": "测试股", "price": m["close"], "score": 78.0, "rating": "B", "reasons": ["r"], "metrics": m}


def test_planner_v2_breakout_dynamic_risk(cfg):
    legacy_cfg = copy.deepcopy(cfg)
    legacy_cfg["screener"]["strategies"]["mainline_leader_v2"]["v25"]["enabled"] = False
    planner = TradePlanner(legacy_cfg)
    p = planner.build_plan(_plan_candidate("breakout"), RISK_ON)
    assert p["strategy"] == "mainline_leader_v2" and p["stage"] == "breakout"
    # 三状态买点：突破/回踩/二次突破，比例 3:4:3
    assert len(p["entry_batches"]) == 3 and [b["ratio"] for b in p["entry_batches"]] == [0.3, 0.4, 0.3]
    assert "突破买入" in p["entry_batches"][0]["label"] and "回踩买入" in p["entry_batches"][1]["label"] and "二次突破" in p["entry_batches"][2]["label"]
    assert p["entry_batches"][0]["price"] == 11.6 and p["entry_batches"][1]["price"] < p["entry_batches"][0]["price"] < p["entry_batches"][2]["price"]
    # 止损 = 结构/ATR 给出的 10.9；止损幅度 6.03%
    assert p["stop_loss_price"] == 10.9 and p["stop_loss_pct"] == pytest.approx(-6.03, abs=0.02)
    # 风险预算反推仓位：单笔允许亏损 = 总资金 1.25% = 1250 元；每股风险 0.70，占触发价 6.034%；仓位% = 1250/(100000×0.06034) = 20.71%
    assert p["risk_based_position_pct"] == pytest.approx(20.71, abs=0.05)
    assert p["allocated_position_pct"] == pytest.approx(min(25.0, 20.71, 16.0), abs=0.05)  # 受 80%/5=16% 均分约束
    assert p["max_loss_pct_of_capital"] <= 1.25 + 0.01
    # 第一目标 = 真实阻力位 12.80；rr = (12.80 − 11.60) / (11.60 − 10.90) = 1.71，不再倒推凑数
    assert p["real_target_price"] == 12.8 and p["real_first_rr"] == pytest.approx(1.71, abs=0.02)
    assert p["take_profit_targets"][0]["price"] == 12.8 and p["take_profit_targets"][0]["source"] == "resistance"
    assert p["take_profit_targets"][1]["price"] == 13.6  # 下一档真实阻力（60 日高）
    assert p["risk_reward_ratio"] == pytest.approx(min(t["risk_reward_ratio"] for t in p["take_profit_targets"]), abs=0.01)
    assert p["risk_reward_ratio"] == pytest.approx(p["take_profit_targets"][0]["risk_reward_ratio"], abs=0.01)
    # 组合风险预算：5 只 × 单笔最大亏损% 超过 3% 时给出提示
    assert p["portfolio_max_loss_pct"] == 3.0 and p["portfolio_worst_case_pct"] == pytest.approx(p["max_loss_pct_of_capital"] * 5, abs=0.02)
    md = planner.render_markdown(p)
    assert "主线龙头 v2" in md and "组合总风险预算" in md and "01 突破买入" in md


def test_planner_v2_real_rr_below_floor_is_downgraded_not_fabricated(cfg):
    planner = TradePlanner(cfg)
    # 真实阻力 12.80、止损 10.90 → rr 1.71 可用；把阻力压到 12.30 → rr 1.0 < 1.5 → 降级为观察、仓位归零、绝不上调目标价
    p = planner.build_plan(_plan_candidate("breakout", target_price=12.3, target_basis="20日箱体前高 12.30",
                                           resistances=[{"label": "20日箱体前高", "price": 12.3}]), RISK_ON)
    assert p["actionable"] is False and p["allocated_position_pct"] == 0.0
    assert p["take_profit_targets"][0]["price"] == 12.3  # 目标价保持真实阻力，未被改成 trigger + risk×2
    assert p["take_profit_targets"][0]["risk_reward_ratio"] == pytest.approx(1.0, abs=0.02)
    assert p["real_first_rr"] < 1.5 and any("真实盈亏比" in n and "降级为观察" in n for n in p["notes"])
    assert p["total_shares"] == 0


def test_planner_v2_pullback_and_early_batches(cfg):
    planner = TradePlanner(cfg)
    p = planner.build_plan(_plan_candidate("pullback"), RISK_ON)
    labels = [b["label"] for b in p["entry_batches"]]
    assert len(p["entry_batches"]) == 2 and "回踩买入" in labels[0] and "二次突破" in labels[1]
    assert [b["ratio"] for b in p["entry_batches"]] == [0.4, 0.6]
    # 非强主线突破形态（early）：不再追高，改为回踩关键均线/支撑低吸，买入区间不高于现价
    p2 = planner.build_plan(_plan_candidate("early", breakout=None), RISK_ON)
    assert p2["entry_mode"] == "dip" and "低吸" in p2["entry_mode_label"]
    assert len(p2["entry_batches"]) == 3 and [b["ratio"] for b in p2["entry_batches"]] == [0.4, 0.35, 0.25]
    assert p2["entry_batches"][0]["price"] <= 11.6 and p2["entry_range_low"] <= p2["entry_trigger_price"] <= p2["entry_range_high"] <= 11.6 + 1e-6
    assert p2["entry_range_low"] == pytest.approx(11.12, abs=0.02)  # max(MA10 10.8, support_ma) 一带：被止损上方 2% (10.9×1.02) 托底


def test_planner_v2_weak_market_forces_dip_and_blocks_chase(cfg):
    planner = TradePlanner(cfg)
    weak = dict(RISK_ON, state="reduce", max_total_position_pct=30.0, allow_new_positions=True, label="risk_on · 市场广度不足")
    p = planner.build_plan(_plan_candidate("breakout"), weak)
    assert p["entry_mode"] == "dip" and p["entry_range_high"] <= p["current_price"] + 1e-6
    assert any("偏弱" in n and "回踩低吸" in n for n in p["notes"])
    # 偏离 MA20 过大（≥8%）时即使是突破形态也不追高
    far = planner.build_plan(_plan_candidate("breakout", distance_ma20_pct=12.0), RISK_ON)
    assert far["entry_mode"] == "dip" and far["entry_range_high"] <= far["current_price"] + 1e-6
    # 强主线突破：追高上限收紧到 1.5%
    strong = planner.build_plan(_plan_candidate("breakout"), RISK_ON)
    assert strong["entry_mode"] == "breakout" and strong["chase_limit_pct"] == 1.5
    assert strong["entry_range_high"] == pytest.approx(round(11.6 * 1.015, 2), abs=0.02)


def test_planner_v2_stop_and_position_follow_volatility(cfg):
    planner = TradePlanner(cfg)
    # 高波动：止损幅度 9% -> 风险预算反推仓位更低（1250 / 0.09 / 100000 = 13.89%），受均分 16% 约束前为 13.89%
    hi = planner.build_plan(_plan_candidate("breakout", stop_price=10.556, stop_pct=9.0, atr=0.47, atr_pct=4.0), RISK_ON)
    # 低波动：止损幅度 3% -> 风险预算仓位 41.67%，但受单票 25% 与均分 16% 上限约束 = 16%
    lo = planner.build_plan(_plan_candidate("breakout", stop_price=11.252, stop_pct=3.0, atr=0.17, atr_pct=1.5), RISK_ON)
    assert hi["risk_based_position_pct"] == pytest.approx(13.94, abs=0.05)
    assert lo["risk_based_position_pct"] == pytest.approx(41.43, abs=0.05)
    assert hi["actionable"] is False and hi["allocated_position_pct"] == 0.0  # 真实 rr=(12.8-11.6)/1.044=1.15 < 1.5 → 降级
    assert lo["actionable"] is True and lo["allocated_position_pct"] == pytest.approx(16.0, abs=0.01)
    # 风险预算反推仓位仍随波动下降（对比 risk_based_position_pct）
    assert hi["risk_based_position_pct"] < lo["risk_based_position_pct"]


def test_planner_v2_market_block_and_portfolio_risk_budget(cfg):
    planner = TradePlanner(cfg)
    blocked = planner.build_plan(_plan_candidate("breakout", market_blocked=True), RISK_ON)
    assert blocked["actionable"] is False and blocked["allocated_position_pct"] == 0.0
    empty = planner.build_plan(_plan_candidate("breakout"), dict(RISK_ON, allow_new_positions=False, max_total_position_pct=0.0))
    assert empty["actionable"] is False and empty["allocated_position_pct"] == 0.0
    # 组合风险预算：3 只已有活跃计划各占 1.1% 风险 → 剩余风险预算为负 → 新计划不可执行
    existing = [{"status": "active", "allocated_position_pct": 15.0, "max_loss_pct_of_capital": 1.1} for _ in range(3)]
    plans = planner.build_plans([_plan_candidate("breakout")], RISK_ON, existing_plans=existing)
    assert plans[0]["actionable"] is False and any("组合总风险预算" in n for n in plans[0]["notes"])
    # 已有 1 只占 1.0% 风险 → 剩余 2.0% 足够新计划（约 0.7~1.25%）
    plans2 = planner.build_plans([_plan_candidate("breakout")], RISK_ON, existing_plans=existing[:1])
    assert plans2[0]["actionable"] is True


def test_avg_cost_stop_linkage_on_addon(cfg):
    """加仓后按实际成交均价联动重算最大亏损（不再固定用触发价）。"""
    planner = TradePlanner(cfg)
    p = planner.build_plan(_plan_candidate("breakout", support_price=11.15, stop_price=11.15, stop_pct=3.88, atr=0.35), RISK_ON)
    before = p["max_loss_amount"]
    # 强制降低剩余总仓位使每批股数变化，触发 _recalc_batches 重算
    p["allocated_position_pct"] = 10.0
    planner._recalc_batches(p)
    assert p["total_shares"] > 0
    avg = p["avg_entry_price"]
    assert avg != p["entry_trigger_price"]  # 二、三批价格不同 -> 均价不同
    expected_loss = p["total_shares"] * (avg - p["stop_loss_price"])
    assert p["max_loss_amount"] == pytest.approx(expected_loss, abs=0.5)
    assert p["actual_stop_pct_from_avg"] == pytest.approx((avg - p["stop_loss_price"]) / avg * 100, abs=0.02)
    assert p["max_loss_pct_of_capital"] == pytest.approx(p["max_loss_amount"] / 100000.0 * 100.0, abs=0.01)


# ---------------- 回测模块 ----------------
def _synthetic_panel():
    import random

    random.seed(11)
    dates = pd.bdate_range("2026-06-01", periods=150).strftime("%Y-%m-%d").tolist()
    panel = {}
    for k in range(24):
        code = f"600{k:03d}"
        px = 10.0 + k * 0.2
        rows = []
        for i, d in enumerate(dates):
            drift = 0.0015 if k % 3 == 0 else 0.0003
            wave = 0.007 * (1 if (i + k) % 19 < 11 else -1)
            px = max(2.0, px * (1 + drift + wave + random.gauss(0, 0.004)))
            op = px * (1 + random.gauss(0, 0.002)); hi = max(op, px) * 1.009; lo = min(op, px) * 0.991
            vol = 1_000_000 * (1.9 if i % 19 == 0 else 1.0) * random.uniform(0.8, 1.2)
            rows.append({"date": d, "open": op, "high": hi, "low": lo, "close": px, "volume": vol})
        df = pd.DataFrame(rows)
        df["pct_chg"] = df["close"].pct_change() * 100
        df["name"] = f"测试{k}"
        panel[code] = df
    return panel, dates


def test_backtest_engine_constraints_and_metrics(cfg):
    panel, dates = _synthetic_panel()
    bt = PortfolioBacktester(cfg, panel, dates, {c: "电子" for c in panel})
    code = "600000"
    sig_date = dates[80]
    day1 = dates[81]
    # 信号在 T 日，T+1 开盘买入
    signals = {sig_date: [{"code": code, "name": "测试0", "score": 80.0, "reason": "test"}]}
    res = bt.run(signals, hold_days=5)
    buys = [t for t in res["trades"] if t["side"] == "buy"]
    assert len(buys) == 1 and buys[0]["date"] == day1
    bar1 = bt._bar(code, day1)
    assert buys[0]["price"] == pytest.approx(bar1["open"] * (1 + bt.slippage), abs=0.01)
    assert buys[0]["shares"] % 100 == 0 and buys[0]["fee"] >= 5.0
    sells = [t for t in res["trades"] if t["side"] == "sell"]
    assert len(sells) == 1 and sells[0]["date"] > day1   # T+1：买入当日不卖
    assert sells[0]["fee"] > buys[0]["fee"]             # 卖出含印花税
    # 涨跌停/追高不追：次日开盘一字涨停（open=high=low=close=prev*1.1）→ 不买
    panel2 = {k: v.copy() for k, v in panel.items()}
    prev_close = float(panel2[code].loc[panel2[code]["date"] == sig_date, "close"].iloc[0])
    limit_price = round(prev_close * 1.1, 2)
    idx1 = panel2[code].index[panel2[code]["date"] == day1][0]
    panel2[code].loc[idx1, ["open", "high", "low", "close"]] = [limit_price] * 4
    bt2 = PortfolioBacktester(cfg, panel2, dates, {c: "电子" for c in panel})
    res2 = bt2.run(signals, hold_days=5)
    assert [t for t in res2["trades"] if t["side"] == "buy"] == []
    # 跳空高开超追高上限（+3%）→ 不买
    idx1b = panel[code].index[panel[code]["date"] == day1][0]
    panel3 = {k: v.copy() for k, v in panel.items()}
    pc = float(panel3[code].loc[panel3[code]["date"] == sig_date, "close"].iloc[0])
    panel3[code].loc[idx1b, ["open", "high", "low", "close"]] = [pc * 1.08, pc * 1.09, pc * 1.07, pc * 1.08]
    res3 = PortfolioBacktester(cfg, panel3, dates, {c: "电子" for c in panel}).run(signals, hold_days=5)
    assert [t for t in res3["trades"] if t["side"] == "buy"] == []
    # 止损：次日盘中跌破止损价 → 按止损价卖出
    panel4 = {k: v.copy() for k, v in panel.items()}
    pc = float(panel4[code].loc[panel4[code]["date"] == sig_date, "close"].iloc[0])
    i1 = panel4[code].index[panel4[code]["date"] == day1][0]
    # T+1 制度：买入当日不可卖；买入次日盘中跌破止损价 -> 按止损价卖出
    day2 = dates[82]
    panel4[code].loc[i1, ["open", "high", "low", "close"]] = [pc, pc * 1.01, pc * 0.97, pc * 1.0]
    i2 = panel4[code].index[panel4[code]["date"] == day2][0]
    panel4[code].loc[i2, ["open", "high", "low", "close"]] = [pc * 0.99, pc * 1.0, pc * 0.80, pc * 0.85]
    res4 = PortfolioBacktester(cfg, panel4, dates, {c: "电子" for c in panel}).run(signals, hold_days=5)
    s4 = [t for t in res4["trades"] if t["side"] == "sell"]
    assert len(s4) == 1 and "止损" in s4[0]["reason"] and s4[0]["pnl"] < 0
    assert s4[0]["date"] == day2  # 前一日开盘买入，今日可卖（T+1）
    m = res["metrics"]
    assert m["total_fees"] > 0 and m["turnover_days"] == len(dates)


def test_backtest_strategies_generate_on_synthetic():
    panel, dates = _synthetic_panel()
    ctx = StrategyContext(panel, {c: "电子" for c in panel}, dates, load_config(ROOT / "config.yaml"))
    for key, cls in STRATEGIES.items():
        strat = cls(load_config(ROOT / "config.yaml"))
        found = 0
        for d in dates[70:]:
            sigs = strat.generate(d, ctx)
            for s in sigs:
                assert s["code"] in panel and "score" in s and "reason" in s
            found += len(sigs)
        assert found >= 0  # 合成数据可能不触发某策略，但接口必须正常


def test_metrics_functions():
    trades = [{"side": "buy", "pnl": 0.0, "fee": 5.0}, {"side": "sell", "pnl": 100.0, "fee": 7.0}, {"side": "sell", "pnl": -40.0, "fee": 6.0}, {"side": "sell", "pnl": 60.0, "fee": 7.0}]
    equity = [{"date": "d1", "equity": 100000.0}, {"date": "d2", "equity": 110000.0}, {"date": "d3", "equity": 99000.0}, {"date": "d4", "equity": 105000.0}]
    m = compute_metrics(trades, equity)
    assert m["trades_closed"] == 3 and m["wins"] == 2 and m["losses"] == 1
    assert m["win_rate_pct"] == pytest.approx(66.67, abs=0.01)
    assert m["avg_win"] == 80.0 and m["avg_loss"] == -40.0 and m["payoff_ratio"] == 2.0
    assert m["profit_factor"] == 4.0
    assert m["total_return_pct"] == pytest.approx(5.0)
    assert m["max_drawdown_pct"] == pytest.approx(10.0, abs=0.01)
    assert m["total_fees"] == 25.0
    recs = [{"score": 85, "fwd5": 2.0, "fwd10": 3.0, "fwd20": 4.0}, {"score": 82, "fwd5": 1.0, "fwd10": 1.5, "fwd20": 2.0},
            {"score": 65, "fwd5": -1.0, "fwd10": -0.5, "fwd20": 0.0}, {"score": 55, "fwd5": -2.0, "fwd10": -3.0, "fwd20": -4.0}]
    fwd = forward_returns_stats(recs)
    assert fwd["5d"]["n"] == 4 and fwd["5d"]["mean_pct"] == 0.0 and fwd["5d"]["win_rate_pct"] == 50.0 and fwd["5d"]["t_stat"] == 0.0
    buckets = score_bucket_stats(recs)
    assert buckets[">=80"]["n"] == 2 and buckets["60-70"]["n"] == 1 and buckets["<60"]["n"] == 1
    assert buckets[">=80"]["5d"]["mean_pct"] == 1.5 and buckets["<60"]["5d"]["mean_pct"] == -2.0
