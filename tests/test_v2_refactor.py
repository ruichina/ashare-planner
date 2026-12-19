"""V2.0 后端重构测试：真实阻力位 / 真实盈亏比 / 低吸区间 / 单日新开名额 / 跨日过期 / 实时风控熔断。"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ashare_planner.config import load_config  # noqa: E402
from ashare_planner.screener.v2_analysis import analyze_stock, real_resistance_levels  # noqa: E402
from ashare_planner.trade_planner import TradePlanner  # noqa: E402

RISK_ON = {"state": "risk_on", "max_total_position_pct": 80.0, "allow_new_positions": True, "action": "allow", "label": "risk_on", "advice": "", "evidence": {}}


@pytest.fixture()
def cfg() -> dict:
    return load_config(ROOT / "config.yaml")


def _cand(stage="breakout", **over):
    m = {"close": 11.6, "price": 11.6, "stage": stage, "stage_label": {"breakout": "主升浪突破", "pullback": "突破回踩", "early": "上涨初期"}.get(stage, stage),
         "entry_trigger": 11.6, "support_price": 10.9, "stop_price": 10.9, "stop_pct": 6.03, "atr": 0.35, "atr_pct": 3.02, "atr_stop": 10.83,
         "target_gain_pct": 10.34, "risk_reward": 1.71, "expected_value_pct": 1.0, "ma5": 11.2, "ma10": 10.8, "ma20": 10.4, "high_20": 11.6, "high_5": 11.5,
         "target_price": 12.8, "target_basis": "20日箱体前高 12.80", "support_ma": 10.8, "distance_ma20_pct": 5.0,
         "resistances": [{"label": "20日箱体前高", "price": 12.8}, {"label": "60日波段高点", "price": 13.6}],
         "breakout": {"breakout_level": 11.4}, "pullback": {"support": 11.2, "shrink_volume_ratio": 0.6, "days_ago": 3, "post_high": 11.9},
         "sw_industry": "电子", "warnings": [], "market_blocked": False}
    m.update(over)
    return {"code": "600000", "name": "测试股", "price": m["close"], "score": 78.0, "rating": "B", "reasons": ["r"], "metrics": m}


def test_real_resistance_levels_are_real_and_above_price():
    levels = real_resistance_levels(11.6, high_20=12.8, prev_high_20=11.9, high_60=13.6, boll_upper=12.2)
    prices = [x["price"] for x in levels]
    assert prices == sorted(prices) and all(p > 11.6 for p in prices)
    assert levels[0]["price"] == 11.9  # 最近的真实阻力位（昨日20日高点）优先
    assert all("整数关口" not in x["label"] for x in levels)  # 有真实结构位时不用整数关口凑
    # 无任何结构阻力时才退回最近整数关口
    only = real_resistance_levels(11.6, high_20=None, prev_high_20=None, high_60=None, boll_upper=None)
    assert only == [{"label": "12 元整数关口", "price": 12.0}]


def test_planner_uses_real_resistance_not_fabricated_rr(cfg):
    planner = TradePlanner(cfg)
    p = planner.build_plan(_cand("breakout"), RISK_ON)
    t1 = p["take_profit_targets"][0]
    assert t1["price"] == 12.8 and t1["source"] == "resistance" and "前高" in t1["basis"]
    # rr 由真实阻力计算：(12.8-11.6)/(11.6-10.9)=1.71，绝非 2.0
    assert t1["risk_reward_ratio"] == pytest.approx(1.71, abs=0.02)
    assert p["risk_reward_ratio"] != 2.0
    # 不再出现“上调至”“最低盈亏比”之类凑数备注
    assert not any("上调至" in n for n in p["notes"])
    # 真实 rr 不足 1.5 → 降级观察，仓位归零，但目标价保持真实阻力
    low = planner.build_plan(_cand("breakout", target_price=12.2, resistances=[{"label": "20日箱体前高", "price": 12.2}]), RISK_ON)
    assert low["actionable"] is False and low["allocated_position_pct"] == 0.0
    assert low["take_profit_targets"][0]["price"] == 12.2
    assert low["real_first_rr"] < 1.5


def test_daily_new_position_quota_counts_existing_same_day_plans(cfg):
    planner = TradePlanner(cfg)
    # 同一天已经生成了 2 只可执行计划（run_date=today）→ 再生成必须全部降级，不能再放行第 3 只
    existing = [dict(planner.build_plan(_cand("breakout"), RISK_ON)) for _ in range(2)]
    for e in existing:
        e["status"] = "watching"
        e["trade_date"] = "2026-12-19"
    existing[0]["allocated_position_pct"] = 16.0
    existing[1]["allocated_position_pct"] = 16.0
    regime = dict(RISK_ON, trade_date="2026-12-19")
    plans = planner.build_plans([_cand("breakout") for _ in range(3)], regime, existing_plans=existing)
    assert all(not p["actionable"] and p["allocated_position_pct"] == 0.0 and p["total_shares"] == 0 for p in plans)
    assert all(any("单日新开仓上限" in n for n in p["notes"]) for p in plans)
    # 跨日（旧计划是昨天的）：不占今日名额，今日仍可放行 2 只，第 3 只降级
    old = copy.deepcopy(existing)
    for e in old:
        e["trade_date"] = "2026-12-18"
    plans2 = planner.build_plans([_cand("breakout") for _ in range(4)], dict(RISK_ON, trade_date="2026-12-19"), existing_plans=old)
    act = [p for p in plans2 if p["actionable"]]
    assert len(act) == 2 and all(p["allocated_position_pct"] > 0 for p in act)
    assert all(not p["actionable"] and p["allocated_position_pct"] == 0.0 for p in plans2[2:])


def test_realtime_risk_brake_zeroes_all_new_plans(cfg):
    planner = TradePlanner(cfg)
    # 与顶部状态栏同口径：allow_new_positions=False 或 总仓位上限 ≤ 0 → 全部强制不可执行
    for regime in (dict(RISK_ON, allow_new_positions=False, max_total_position_pct=0.0, state="reduce", label="大盘站上均线 · 市场广度不足（禁止新开仓）"),
                   dict(RISK_ON, allow_new_positions=True, max_total_position_pct=0.0, state="empty"),
                   dict(RISK_ON, allow_new_positions=False, max_total_position_pct=80.0, state="risk_on")):
        plans = planner.build_plans([_cand("breakout") for _ in range(3)], regime)
        assert all(not p["actionable"] and p["allocated_position_pct"] == 0.0 and p["total_shares"] == 0 for p in plans), regime
        assert all(any("禁止新开仓" in n or "仓位归零" in n for n in p["notes"]) for p in plans)


def test_entry_mode_switches_between_dip_and_breakout(cfg):
    planner = TradePlanner(cfg)
    strong = planner.build_plan(_cand("breakout"), RISK_ON)
    assert strong["entry_mode"] == "breakout" and strong["chase_limit_pct"] == 1.5
    assert strong["entry_range_low"] == strong["entry_trigger_price"]
    assert strong["entry_range_high"] == pytest.approx(round(11.6 * 1.015, 2), abs=0.02)  # 追高上限从 3% 收紧到 1.5%
    weak = planner.build_plan(_cand("breakout"), dict(RISK_ON, state="reduce", max_total_position_pct=30.0, allow_new_positions=True, label="risk_on · 市场广度不足"))
    assert weak["entry_mode"] == "dip" and weak["trigger_type"] == "dip"
    assert weak["entry_range_low"] < weak["entry_trigger_price"] == weak["entry_range_high"] <= weak["current_price"] + 1e-6
    assert weak["entry_batches"][0]["price"] <= weak["current_price"] and all(b["price"] <= weak["current_price"] + 1e-6 for b in weak["entry_batches"])
    # 偏离 MA20 ≥ 8%：突破形态也改低吸
    far = planner.build_plan(_cand("breakout", distance_ma20_pct=10.0), RISK_ON)
    assert far["entry_mode"] == "dip" and far["entry_range_high"] <= far["current_price"] + 1e-6


def test_expire_stale_plans_marks_old_untriggered_only(tmp_path):
    from ashare_planner.storage.db import Storage

    st = Storage(tmp_path / "t.sqlite3", initial_capital=100000.0)
    base = {"code": "600000", "name": "甲", "actionable": True, "allocated_position_pct": 16.0, "current_price": 10.0, "entry_trigger_price": 10.0,
            "entry_range_low": 10.0, "entry_range_high": 10.15, "stop_loss_price": 9.5, "entry_batches": [], "take_profit_targets": [], "metrics": {}}
    st.save_plans("2026-12-17", [{**base, "code": "600000", "name": "旧观察", "actionable": False, "allocated_position_pct": 0.0},
                                  {**base, "code": "600001", "name": "旧持仓", "actionable": True},
                                  {**base, "code": "600002", "name": "旧已清仓", "actionable": True}])
    st.set_plan_status("600002@2026-12-17", "closed")
    st.set_plan_status("600001@2026-12-17", "holding")  # 追踪器在成交首批后会把计划置为 holding
    st.save_position("600001@2026-12-17", {"plan_id": "600001@2026-12-17", "code": "600001", "name": "旧持仓", "status": "holding", "remaining_shares": 100, "original_shares": 100, "batches": [], "targets": []})
    st.save_plans("2026-12-19", [{**base, "code": "600003", "name": "今日计划"}])
    n = st.expire_plans_before("2026-12-19")
    assert n == 1  # 只有 600000（旧、未触发、非持仓）
    rows = {r["code"]: r["status"] for r in st._conn.execute("SELECT code, status FROM trade_plans").fetchall()}
    assert rows == {"600000": "expired", "600001": "holding", "600002": "closed", "600003": "watching"}
    # 再次执行幂等
    assert st.expire_plans_before("2026-12-19") == 0
    st.close()
