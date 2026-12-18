"""第三步单元测试：选股引擎（universe/预筛/指标/策略评分/板块）与交易计划生成器、大盘过滤。"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ashare_planner.config import load_config  # noqa: E402
from ashare_planner.data_fetcher.base import SourceError  # noqa: E402
from ashare_planner.screener import ScreenerEngine, VolumePriceBreakoutStrategy, compute_indicators, latest_metrics  # noqa: E402
from ashare_planner.screener.base import strategy_config  # noqa: E402
from ashare_planner.trade_planner import TradePlanner, evaluate_market_regime  # noqa: E402


@pytest.fixture()
def cfg() -> dict:
    return load_config(ROOT / "config.yaml")


# ---------------- 测试数据构造 ----------------
def make_bars(n: int = 80, start: float = 8.0, slope: float = 0.05, last_volume: float = 3000.0) -> pd.DataFrame:
    """构造稳步上升的日K（收盘持续在 MA20 上方），最后一日放量。"""
    rows = []
    for i in range(n):
        close = start + slope * i
        vol = 1000.0 if i < n - 1 else last_volume
        if i == n - 2:
            vol = 900.0
        rows.append({
            "code": "600335", "symbol": "sh600335", "date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}",
            "open": round(close - 0.05, 2), "high": round(close + 0.08, 2), "low": round(close - 0.1, 2),
            "close": round(close, 2), "volume": vol, "amount": None, "source": "test", "adjust": "qfq",
        })
    return pd.DataFrame(rows)


def last_close(bars: pd.DataFrame) -> float:
    return float(bars["close"].iloc[-1])


class StubFetcher:
    """内存版 fetcher：按代码返回日K，并记录调用。"""

    def __init__(self, bars_by_code: dict[str, pd.DataFrame], quotes: dict[str, dict] | None = None):
        self.bars_by_code = bars_by_code
        self.quotes = quotes or {}
        self.calls: list[str] = []

    def fetch_daily_bars(self, code, count=120, use_cache=True, **kwargs):
        self.calls.append(code)
        if code not in self.bars_by_code:
            raise SourceError(f"no bars for {code}")
        return self.bars_by_code[code].tail(count).reset_index(drop=True)

    def fetch_quotes(self, codes, use_cache=True, **kwargs):
        rows = [self.quotes[c] for c in codes if c in self.quotes]
        return pd.DataFrame(rows)


def base_row(code: str, name: str, price: float, **overrides) -> dict:
    row = {"code": code, "name": name, "price": price, "change_pct": 3.0, "volume": 3000.0, "amount": 5e8,
           "turnover_rate": 6.0, "volume_ratio": None, "float_market_cap": 8e9, "total_market_cap": 1e10, "source": "sina"}
    row.update(overrides)
    return row




def _use_baseline(cfg: dict) -> dict:
    """旧版测试针对基线策略 volume_price_breakout：临时把激活策略切回基线。"""
    c = dict(cfg)
    c["screener"] = dict(cfg["screener"], active_strategy="volume_price_breakout")
    return c


# ---------------- 指标 ----------------
def test_compute_indicators_and_latest_metrics():
    bars = make_bars()
    df = compute_indicators(bars)
    last = df.iloc[-1]
    assert last["ma5"] == pytest.approx(df["close"].iloc[-5:].mean())
    assert last["ma20"] == pytest.approx(df["close"].iloc[-20:].mean())
    assert last["ma60"] == pytest.approx(df["close"].iloc[-60:].mean())
    assert df["ma60"].iloc[0] != df["ma60"].iloc[0]  # 前 59 行为 NaN
    assert last["volume_ratio"] == pytest.approx(3000.0 / df["volume"].iloc[-6:-1].mean())
    m = latest_metrics(bars)
    assert m["days_above_ma20"] >= 3 and m["ma20"] > 0
    assert m["high_20"] == pytest.approx(bars["high"].iloc[-20:].max())
    assert m["prev_volume"] == pytest.approx(900.0)


# ---------------- Universe 过滤 ----------------
def test_engine_universe_filter_and_strategy_config(cfg):
    engine = ScreenerEngine(cfg, fetcher=None)
    snap = pd.DataFrame([
        base_row("600335", "国机汽车", 5.56),
        base_row("000001", "平安银行", 11.78),
        base_row("002380", "科远智慧", 26.01),
        base_row("600999", "ST退市风险", 3.2),
        base_row("000888", "*ST测试", 4.5),
        base_row("600777", "退市整理股", 1.2),
        base_row("300750", "宁德时代", 206.0),
        base_row("688981", "中芯国际", 119.0),
        base_row("920001", "北交测试", 9.0),
        base_row("600001", "停牌测试", 0.0),
        base_row("600002", "高价股", 350.0),
        base_row("600003", "低价股", 1.5),
    ])
    out = engine._universe_filter(engine._normalize_snapshot(snap))
    assert list(out["code"]) == ["600335", "000001", "002380"]
    # 可配置：允许创业板
    cfg["universe"]["exclude_chinext"] = False
    out2 = engine._universe_filter(engine._normalize_snapshot(snap))
    assert "300750" in set(out2["code"])
    sc = strategy_config(cfg, "volume_price_breakout")
    assert sc["min_change_pct"] == 1.0 and sc["turnover_rate_min"] == 3.0
    with pytest.raises(ValueError):
        strategy_config(cfg, "not_exist")


# ---------------- 策略逐条过滤 ----------------
def _metrics_row(bars: pd.DataFrame, code="600335", name="国机汽车", **overrides):
    m = latest_metrics(bars)
    price = last_close(bars)
    row = {"code": code, "name": name, "price": price, "change_pct": 5.0, "volume": m["volume"], "prev_volume": m["prev_volume"],
           "amount": 5e8, "turnover_rate": 6.0, "float_market_cap": 8e9, "volume_ratio": m["volume_ratio"],
           "ma5": m["ma5"], "ma10": m["ma10"], "ma20": m["ma20"], "ma60": m["ma60"], "days_above_ma20": m["days_above_ma20"],
           "high_20": m["high_20"], "prev_high_20": m["prev_high_20"], "prev_close": m["prev_close"],
           "sector_change_pct": 1.2, "sector_rank": None, "sector_name": "汽车综合服务", "sector_net_inflow": 1e7, "sector_quality": "ok"}
    row.update(overrides)
    return row


def test_strategy_rules_and_scoring(cfg):
    bars = make_bars()
    strategy = VolumePriceBreakoutStrategy()
    sc = strategy_config(cfg, "volume_price_breakout")
    good = strategy.evaluate_one(_metrics_row(bars), sc)
    assert good is not None
    assert 60 <= good["score"] <= 100 and good["rating"] in ("A", "B", "C")
    assert set(good["metrics"]["sub_scores"]) == {"trend", "volume_price", "turnover", "sector", "liquidity"}
    assert any("站稳MA20" in r for r in good["reasons"]) and any("量价齐升" in r for r in good["reasons"])
    # 各硬性条件逐项破坏后应被剔除
    assert strategy.evaluate_one(_metrics_row(bars, change_pct=0.5), sc) is None            # 涨幅不足
    assert strategy.evaluate_one(_metrics_row(bars, change_pct=9.8), sc) is None            # 追高
    assert strategy.evaluate_one(_metrics_row(bars, turnover_rate=2.0), sc) is None          # 换手过低
    assert strategy.evaluate_one(_metrics_row(bars, turnover_rate=20.0), sc) is None         # 换手过高
    assert strategy.evaluate_one(_metrics_row(bars, volume_ratio=1.2), sc) is None           # 未放量
    assert strategy.evaluate_one(_metrics_row(bars, amount=5e7), sc) is None                 # 流动性不足
    assert strategy.evaluate_one(_metrics_row(bars, float_market_cap=1e9), sc) is None       # 市值过小
    assert strategy.evaluate_one(_metrics_row(bars, ma5=1.0), sc) is None                    # 均线未多头排列
    assert strategy.evaluate_one(_metrics_row(bars, ma20=1.0), sc) is None                   # 未站稳 MA20
    assert strategy.evaluate_one(_metrics_row(bars, days_above_ma20=1), sc) is None          # 连续站上天数不足
    # 板块涨幅不足被剔除；板块数据缺失时降级放行但板块得分为 0 并带 warning
    assert strategy.evaluate_one(_metrics_row(bars, sector_change_pct=0.1, sector_rank=None), sc) is None
    degraded = strategy.evaluate_one(_metrics_row(bars, sector_change_pct=None, sector_rank=None, sector_name="", sector_net_inflow=None, sector_quality="missing"), sc)
    assert degraded is not None and degraded["metrics"]["sub_scores"]["sector"] == 0.0
    assert any("板块深度数据缺失" in w for w in degraded["metrics"]["warnings"])
    # 板块排名靠前可替代涨幅条件
    ranked = strategy.evaluate_one(_metrics_row(bars, sector_change_pct=0.1, sector_rank=5), sc)
    assert ranked is not None


# ---------------- 引擎全流程（内存 fetcher，无网络） ----------------
def test_engine_run_pipeline_without_network(cfg):
    good_bars = make_bars()  # 稳步上升 + 最后放量
    # 让最新价满足 5.56 左右与板块条件无关
    bars_map = {"600335": good_bars, "000001": good_bars.copy(), "002380": good_bars.copy(), "600999": good_bars.copy(), "300750": good_bars.copy()}
    fetcher = StubFetcher(bars_map)
    engine = ScreenerEngine(cfg, fetcher)
    price = last_close(good_bars)
    snap = pd.DataFrame([
        base_row("600335", "国机汽车", price, change_pct=5.0, turnover_rate=6.0),
        base_row("000001", "平安银行", price, change_pct=5.0, turnover_rate=6.0),
        base_row("002380", "科远智慧", price, change_pct=5.0, turnover_rate=6.0),
        base_row("600999", "ST风险", price, change_pct=5.0, turnover_rate=6.0),
        base_row("300750", "宁德时代", price, change_pct=5.0, turnover_rate=6.0),
        base_row("600888", "缩量股", price, change_pct=5.0, turnover_rate=2.0),  # 换手不达标，预筛即剔除
    ])
    result = engine.run(snapshot=snap, attach_sector=False, use_cache=False, strategy_name="volume_price_breakout")
    st = engine.last_stats
    assert st["snapshot_total"] == 6 and st["after_universe"] == 4 and st["after_prefilter"] == 3
    assert st["after_kline"] == 3 and st["candidates"] == 3
    assert set(result["code"]) == {"600335", "000001", "002380"}
    assert "600999" not in fetcher.calls and "600888" not in fetcher.calls  # 被过滤的不拉日K
    assert list(result["score"]) == sorted(result["score"], reverse=True)
    assert list(result.columns[:7]) == ["rank", "code", "name", "price", "change_pct", "score", "rating"]
    # 板块数据缺失（未拉取）时：降级放行，板块得分为 0 且带 warning
    m = result.to_dict("records")[0]["metrics"]
    assert m["sector_quality"] == "missing" and m["sub_scores"]["sector"] == 0.0
    assert any("板块深度数据缺失" in w for w in m["warnings"])


def test_engine_sector_attachment_with_sina_mapping(cfg):
    """板块效应走新浪行业映射（_sector_membership）：命中则带板块名称/涨幅/排名，否则回退 fetch_stock_sectors。"""
    bars = make_bars()
    price = last_close(bars)

    class SinaStub(StubFetcher):
        def _sector_membership(self, use_cache=True):
            return {"600335": {"sector_code": "new_qczz", "sector_name": "汽车制造", "sector_change_pct": 1.3, "sector_rank": 4,
                               "sector_stock_count": 103, "sector_leading_stock": "北特科技", "source": "sina"}}

        def fetch_stock_sectors(self, code, use_cache=True):
            return pd.DataFrame()

    fetcher = SinaStub({"600335": bars})
    engine = ScreenerEngine(cfg, fetcher)
    snap = pd.DataFrame([base_row("600335", "国机汽车", price, change_pct=5.0, turnover_rate=6.0)])
    result = engine.run(snapshot=snap, attach_sector=True, use_cache=False, strategy_name="volume_price_breakout")
    assert len(result) == 1
    m = result.iloc[0]["metrics"]
    assert m["sector_name"] == "汽车制造" and m["sector_quality"] == "ok" and m["sector_change_pct"] == 1.3
    assert m["sector_rank"] == 4 and m["sector_net_inflow"] is None
    assert m["sub_scores"]["sector"] > 0
    assert any("板块效应" in r for r in result.iloc[0]["reasons"])


def test_sina_fund_flow_and_industry_parsers():
    from ashare_planner.data_fetcher.sina import parse_sina_f10_industry, parse_sina_fund_flow, parse_sina_industry_list

    flow_text = '[{"opendate":"2026-12-17","trade":"1512.0000","changeratio":"-0.0013342","turnover":"18.3","netamount":"30936209.9000","ratioamount":"0.00894012","r0":"2318134108.6800","r1":"1009083194.8600","r2":"133153922.4000","r3":"0.0000","r0_net":"113349780.1600","r1_net":"-71002174.8600","r2_net":"-11411395.4000","r3_net":"0.0000"}]'
    rows = parse_sina_fund_flow(flow_text, "sh600519")
    assert rows[0]["date"] == "2026-12-17" and rows[0]["main_net_inflow"] == 113349780.16
    assert rows[0]["large_net_inflow"] == -71002174.86 and rows[0]["small_net_inflow"] == 0.0
    assert rows[0]["total_net_inflow"] == 30936209.9 and rows[0]["source"] == "sina"
    assert rows[0]["main_net_inflow_ratio"] == pytest.approx(0.894, abs=0.01)
    assert parse_sina_fund_flow("null", "sh600519") == []
    with pytest.raises(Exception):
        parse_sina_fund_flow("not json", "sh600519")

    hy_text = 'var S_Finance_bankuai_sinaindustry = {"new_blhy":"new_blhy,玻璃行业,19,12.822631578947,-0.018421052631579,-0.14345438150668,263095783,4135562564,sh600629,2.582,13.510,0.340,华建集团","new_qczz":"new_qczz,汽车制造,103,8.1,0.005,0.538,123,456,sh600609,10.0,5.5,0.5,金杯汽车"};'
    inds = parse_sina_industry_list(hy_text)
    assert [x["sector_name"] for x in inds] == ["汽车制造", "玻璃行业"]  # 按涨幅降序并给出排名
    assert inds[0]["rank"] == 1 and inds[0]["stock_count"] == 103 and inds[0]["change_pct"] == 0.538
    assert inds[1]["rank"] == 2 and inds[1]["leading_stock"] == "华建集团"
    assert parse_sina_f10_industry('<table><tr><td>所属行业板块</td></tr><tr><td>白酒</td><td><a href="#">点击查看</a></td></tr></table>') == "白酒"
    assert parse_sina_f10_industry("<html>nothing</html>") is None


# ---------------- 大盘环境过滤 ----------------
def _index_bars(closes: list[float]) -> list[dict]:
    return [{"date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}", "open": c, "high": c + 5, "low": c - 5, "close": c, "volume": 1000} for i, c in enumerate(closes)]


def test_market_regime_states(cfg):
    rising = _index_bars([3500 + i for i in range(40)])
    r = evaluate_market_regime(rising, cfg)
    assert r["state"] == "risk_on" and r["max_total_position_pct"] == 80.0 and r["allow_new_positions"] is True
    # 跌破 MA20 但仍站上 MA5 -> reduce 30%
    closes = [3700] * 30 + [3700 - 5 * i for i in range(1, 21)] + [3600 + 4 * i for i in range(1, 6)]
    r2 = evaluate_market_regime(_index_bars(closes), cfg)
    ev2 = r2["evidence"]
    assert ev2["above_ma20"] is False and ev2["above_ma5"] is True and ev2["above_ma20_pct"] > -3.0
    assert r2["state"] == "reduce" and r2["max_total_position_pct"] == 30.0 and r2["allow_new_positions"] is True
    # 同时跌破 MA5 且低于 MA20 -> empty
    closes3 = [3700] * 30 + [3700 - 5 * i for i in range(1, 21)] + [3590, 3588, 3586, 3584, 3580]
    r3 = evaluate_market_regime(_index_bars(closes3), cfg)
    assert r3["evidence"]["above_ma20"] is False and r3["evidence"]["above_ma5"] is False
    assert r3["state"] == "empty" and r3["max_total_position_pct"] == 0.0 and r3["allow_new_positions"] is False
    # 低于 MA20 超过 3% -> empty（即使收盘仍略高于 MA5 也强制空仓）
    closes4 = [3700] * 30 + [3700] * 15 + [3300, 3350, 3400, 3450, 3500]
    r4 = evaluate_market_regime(_index_bars(closes4), cfg)
    assert r4["evidence"]["above_ma20_pct"] <= -3.0 and r4["evidence"]["above_ma5"] is True
    assert r4["state"] == "empty" and r4["max_total_position_pct"] == 0.0
    # 数据缺失 -> unknown + block_new
    r5 = evaluate_market_regime([], cfg)
    assert r5["state"] == "unknown" and r5["allow_new_positions"] is False and r5["max_total_position_pct"] == 0.0
    cfg["trade_planner"]["market_filter"]["data_missing_action"] = "allow"
    r6 = evaluate_market_regime([], cfg)
    assert r6["state"] == "unknown" and r6["allow_new_positions"] is True and r6["max_total_position_pct"] == 80.0


# ---------------- 交易计划 ----------------
RISK_ON = {"state": "risk_on", "max_total_position_pct": 80.0, "allow_new_positions": True, "action": "allow",
           "label": "大盘站上均线（risk_on）", "advice": "按常规总仓位上限执行", "evidence": {"benchmark": "上证指数", "close": 3616.04, "ma5": 3625.49, "ma20": 3605.73, "above_ma20_pct": 0.29}}


def _candidate(bars: pd.DataFrame, code="600335", name="国机汽车", score=70.05, **overrides) -> dict:
    m = latest_metrics(bars)
    price = last_close(bars)
    m["sector_name"] = "汽车综合服务"
    m["warnings"] = []
    m.update(overrides.pop("metrics", {}))
    cand = {"code": code, "name": name, "price": price, "score": score, "rating": "B", "reasons": ["站稳MA20", "量价齐升"], "metrics": m}
    cand.update(overrides)
    return cand


def test_trade_plan_core_numbers(cfg):
    bars = make_bars(start=5.0, slope=0.01, last_volume=5000)  # 最新收盘 ~5.79
    bars["high"] = bars["high"].round(2)
    cand = _candidate(bars)
    price = cand["price"]
    planner = TradePlanner(cfg)
    p = planner.build_plan(cand, RISK_ON)
    trigger = p["entry_trigger_price"]
    # 触发价 = max(近20日压力位*(1+0.3%), 现价)，且不高于现价*(1+追高上限)
    assert trigger >= price
    assert trigger <= round(price * 1.03, 2) + 0.02
    assert p["entry_range_low"] == trigger
    assert p["entry_range_high"] == pytest.approx(round(trigger * 1.03, 2), abs=0.011)
    # 3:4:3 分批、价格递增
    assert [b["ratio"] for b in p["entry_batches"]] == [0.3, 0.4, 0.3]
    prices = [b["price"] for b in p["entry_batches"]]
    assert prices == sorted(prices) and prices[0] == trigger
    assert all(p["entry_range_low"] <= x <= p["entry_range_high"] + 0.01 for x in prices)
    # 止损：固定 -5% 或 MA20 取较高者，且始终低于触发价
    fixed_stop = round(trigger * 0.95, 2)
    assert p["stop_loss_price"] < trigger
    assert p["stop_loss_price"] == pytest.approx(max(fixed_stop, round(cand["metrics"]["ma20"], 2)), abs=0.011)
    assert p["stop_loss_pct"] < 0
    # 分批止盈：每个目标盈亏比 >= 2.0，涨幅递增，减仓比例合计 100%
    targets = p["take_profit_targets"]
    assert len(targets) == 3
    assert all(t["risk_reward_ratio"] >= 2.0 - 1e-9 for t in targets)
    assert all(t["price"] > trigger for t in targets)
    assert [t["price"] for t in targets] == sorted(t["price"] for t in targets)
    assert sum(t["reduce_ratio"] for t in targets) == pytest.approx(1.0)
    assert p["risk_reward_ratio"] >= 2.0 and p["weighted_risk_reward_ratio"] >= 2.0
    # 仓位红线：单票 <= 25%，总仓位 <= 80%，单笔最大亏损 <= 总资金 1.25%
    assert p["allocated_position_pct"] <= 25.0 and p["allocated_position_pct"] > 0
    assert p["allocated_position_pct"] <= p["risk_based_position_pct"] + 1e-6
    assert p["max_loss_pct_of_capital"] <= 1.25 + 0.01
    assert p["actionable"] is True
    # 整手与金额
    for b in p["entry_batches"]:
        assert b["shares"] % 100 == 0
        assert b["shares"] == int(b["amount_yuan"] / b["price"] // 100 * 100)
    assert p["total_shares"] == sum(b["shares"] for b in p["entry_batches"])
    # Markdown 内容完整
    md = planner.render_markdown(p)
    for token in ("《单票交易计划表》", "建仓规则", "止损纪律", "止盈规则", "资金与风控红线", "大盘环境", "触发价", "硬性止损价", "盈亏比", "3:4:3"):
        assert token in md, token


def test_trade_plan_min_rr_adjustment_and_stop_basis(cfg):
    bars = make_bars(start=10.0, slope=0.05, last_volume=5000)
    # 使 MA20 远低于触发价 -> 止损取 MA20（高于 -5% 固定止损）
    cand = _candidate(bars, metrics={"ma20": round(last_close(bars) * 0.96, 2)})
    planner = TradePlanner(cfg)
    p = planner.build_plan(cand, RISK_ON)
    trigger = p["entry_trigger_price"]
    assert p["stop_loss_price"] == pytest.approx(round(cand["metrics"]["ma20"], 2), abs=0.01)
    assert "MA20" in p["stop_loss_basis"]
    # 每个目标的盈亏比都不低于 2
    for t in p["take_profit_targets"]:
        assert (t["price"] - trigger) / (trigger - p["stop_loss_price"]) >= 2.0 - 1e-6
        assert t["risk_reward_ratio"] >= 2.0 - 1e-9
    # MA20 离触发价太近（<2%）时退回固定比例止损，但备注仍提示 MA20 破位离场
    cand2 = _candidate(bars, metrics={"ma20": round(last_close(bars) * 1.02, 2)})
    p2 = planner.build_plan(cand2, RISK_ON)
    assert "固定比例止损" in p2["stop_loss_basis"]
    assert p2["stop_loss_price"] == pytest.approx(round(p2["entry_trigger_price"] * 0.95, 2), abs=0.011)
    assert any("收盘跌破" in n for n in p2["notes"])


def test_trade_plan_batch_level_and_regime_controls(cfg):
    bars = make_bars(start=5.0, slope=0.01, last_volume=5000)
    cands = [_candidate(bars, code=f"60000{i}", name=f"测试{i}", score=80 - i) for i in range(4)]
    planner = TradePlanner(cfg)
    plans = planner.build_plans(cands, RISK_ON)
    actionable = [p for p in plans if p["actionable"]]
    assert len(actionable) == 2  # max_new_positions_per_day = 2
    assert all(p["allocated_position_pct"] == 16.0 for p in actionable)  # min(25%, 风险预算, 80/5=16%, 40%)
    assert sum(p["allocated_position_pct"] for p in plans) <= 80.0
    for p in plans[2:]:
        assert p["allocated_position_pct"] == 0.0 and p["total_shares"] == 0
        assert any("单日新开仓上限" in n for n in p["notes"])
    # 大盘 reduce -> 总仓位上限 30%，每只均分 6%，新开名额仍为 2
    reduce_regime = dict(RISK_ON, state="reduce", max_total_position_pct=30.0)
    plans2 = planner.build_plans(cands, reduce_regime)
    act2 = [p for p in plans2 if p["actionable"]]
    assert len(act2) == 2 and all(p["allocated_position_pct"] == pytest.approx(6.0) for p in act2)
    assert all(p["market_regime"]["max_total_position_pct"] == 30.0 for p in plans2)
    # 大盘 empty -> 全部不可执行、仓位 0
    empty_regime = dict(RISK_ON, state="empty", max_total_position_pct=0.0, allow_new_positions=False, label="大盘破位强制空仓（empty）")
    plans3 = planner.build_plans(cands, empty_regime)
    assert all(not p["actionable"] and p["allocated_position_pct"] == 0.0 and p["total_shares"] == 0 for p in plans3)
    # 已有活跃计划占用仓位/名额
    plans4 = planner.build_plans(cands[:1], RISK_ON, existing_plans=actionable[:1])
    assert plans4[0]["allocated_position_pct"] == 16.0  # 仍可占用第二个名额（80-16=64 剩余，均分上限16%）
    # 汇总与 Markdown
    summary = planner.render_summary(plans, RISK_ON)
    assert "今日选股与交易计划汇总" in summary and "600000" in summary
    assert "可执行" in summary
