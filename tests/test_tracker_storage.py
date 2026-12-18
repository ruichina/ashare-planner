"""第四步单元测试：SQLite 持久化、模拟交易状态机（买入/加仓/止损/MA20破位/分批止盈/移动止盈）、胜率统计与高亮输出。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ashare_planner.config import load_config  # noqa: E402
from ashare_planner.storage import Storage  # noqa: E402
from ashare_planner.tracker import LEVEL_STYLE, PlanTracker  # noqa: E402
from ashare_planner.tracker.simulator import PaperTrader  # noqa: E402


@pytest.fixture()
def cfg() -> dict:
    return load_config(ROOT / "config.yaml")


def make_plan(code="600335", name="国机汽车", ma20=4.89, trigger=5.76, high=5.93, stop=5.47, actionable=True, alloc=16.0, **overrides):
    plan = {
        "plan_id": f"{code}@2026-12-17", "code": code, "name": name, "actionable": actionable, "allocated_position_pct": alloc if actionable else 0.0,
        "current_price": 5.56, "entry_trigger_price": trigger, "entry_range_low": trigger, "entry_range_high": high,
        "stop_loss_price": stop, "trade_date": "2026-12-17", "metrics": {"ma20": ma20},
        "entry_batches": [{"batch": 1, "price": trigger, "shares": 800}, {"batch": 2, "price": round(trigger * 1.015, 2), "shares": 1000}, {"batch": 3, "price": round(trigger * 1.03, 2), "shares": 800}],
        "take_profit_targets": [{"batch": 1, "price": 6.34, "reduce_ratio": 0.3, "gain_pct": 10.07}, {"batch": 2, "price": 6.62, "reduce_ratio": 0.4, "gain_pct": 14.93}, {"batch": 3, "price": 7.20, "reduce_ratio": 0.3, "gain_pct": 25.0}],
        "trailing_stop": {"enabled": True, "activate_after_gain_pct": 8.0, "trail_distance_pct": 5.0, "tighten_after_gain_pct": 15.0, "tighten_distance_pct": 3.0},
    }
    plan.update(overrides)
    return plan


def make_tracker(cfg, tmp_path, plans=None):
    storage = Storage(tmp_path / "tracker.sqlite3", initial_capital=100000.0)
    if plans:
        storage.save_plans("2026-12-17", plans)
    return PlanTracker(cfg, storage), storage


def kinds(report):
    return [(e["event_type"], e["level"]) for e in report["events"] if e["level"] != "info"]


def test_storage_persists_plans_events_and_restarts(cfg, tmp_path):
    storage = Storage(tmp_path / "p.sqlite3", initial_capital=100000.0)
    plan = make_plan()
    saved = storage.save_plans("2026-12-17", [plan])
    assert saved[0]["status"] == "watching"
    # 重复保存同一代码的活跃计划 -> 沿用原计划，不重复建仓
    saved2 = storage.save_plans("2026-12-18", [plan])
    assert saved2[0]["status"] == "existing" and saved2[0]["plan_id"] == saved[0]["plan_id"]
    assert len(storage.get_all_plans()) == 1 and len(storage.get_active_plans()) == 1
    storage.close()
    # 重新打开后数据仍在
    storage2 = Storage(tmp_path / "p.sqlite3", initial_capital=100000.0)
    plans = storage2.get_active_plans()
    assert len(plans) == 1 and plans[0]["code"] == "600335" and plans[0]["entry_trigger_price"] == 5.76
    assert plans[0]["plan_id"] == "600335@2026-12-17"
    assert storage2.get_account()["cash"] == 100000.0
    storage2.close()


def test_buy_alert_then_staged_addon_and_take_profit(cfg, tmp_path):
    tracker, storage = make_tracker(cfg, tmp_path, [make_plan()])
    # 12-17 收盘 5.56 < 触发价 5.76：仅观察
    r0 = tracker.run_daily("2026-12-17", prices={"600335": 5.56})
    assert kinds(r0) == [] and r0["stats"]["holding_count"] == 0
    # 12-18 收盘 5.80 触及触发价 -> 第一批买入 800 股
    r1 = tracker.run_daily("2026-12-18", prices={"600335": 5.80})
    assert kinds(r1) == [("buy_trigger", "buy")]
    ev = [e for e in r1["events"] if e["event_type"] == "buy_trigger"][0]
    assert ev["shares"] == 800 and ev["batch"] == 1
    # 当日重复运行幂等：不重复成交
    r1b = tracker.run_daily("2026-12-18", prices={"600335": 5.80})
    assert r1b["events"] == [] and len(storage.get_trades()) == 1
    # 12-21 收盘 5.86 >= 第二批 5.85 -> 加仓 1000 股
    r2 = tracker.run_daily("2026-12-21", prices={"600335": 5.86})
    assert kinds(r2) == [("buy_trigger", "buy")]
    state = storage.get_positions("holding")[0]
    assert state["remaining_shares"] == 1800 and sum(b["filled"] for b in state["batches"]) == 2
    # 12-23 收盘 6.40 >= 第一目标 6.34 -> 减仓 30% 计划股数 700 股
    r3 = tracker.run_daily("2026-12-23", prices={"600335": 6.40})
    assert kinds(r3) == [("take_profit", "success")]
    ev3 = [e for e in r3["events"] if e["event_type"] == "take_profit"][0]
    assert ev3["shares"] == 700 and ev3["pnl"] > 0
    # 12-24 收盘 6.70 >= 第二目标 6.62 -> 再减 1000 股
    r4 = tracker.run_daily("2026-12-24", prices={"600335": 6.70})
    assert kinds(r4) == [("take_profit", "success")]
    # 12-25 收盘 7.30 >= 第三目标 7.20 -> 清仓剩余 100 股，计划 closed
    r5 = tracker.run_daily("2026-12-25", prices={"600335": 7.30})
    assert kinds(r5) == [("take_profit", "success")]
    assert storage.get_all_plans()[0]["status"] == "closed"
    stats = r5["stats"]
    assert stats["closed_count"] == 1 and stats["win_count"] == 1 and stats["win_rate_pct"] == 100.0
    assert stats["total_return_pct"] > 0 and stats["holding_count"] == 0 and stats["realized_pnl"] > 0
    # 费用被计入：收益小于毛收益
    trades = storage.get_trades()
    assert [t["side"] for t in trades] == ["buy", "buy", "sell", "sell", "sell"]
    assert all(t["fee"] >= 5.0 for t in trades)
    gross = sum((t["amount"] if t["side"] == "sell" else -t["amount"]) for t in trades)
    assert stats["realized_pnl"] == pytest.approx(gross - sum(t["fee"] for t in trades), abs=0.05)
    # 清仓后不再处理
    r6 = tracker.run_daily("2026-12-28", prices={"600335": 7.50})
    assert r6["events"] == [] and len(storage.get_trades()) == 5
    # 权益曲线逐日记录
    curve = storage.get_equity_curve()
    assert [p["trade_date"] for p in curve] == ["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-23", "2026-12-24", "2026-12-25", "2026-12-28"]


def test_hard_stop_loss_alert_and_losing_stats(cfg, tmp_path):
    tracker, storage = make_tracker(cfg, tmp_path, [make_plan()])
    tracker.run_daily("2026-12-18", prices={"600335": 5.80})
    r = tracker.run_daily("2026-12-21", prices={"600335": 5.45})
    assert kinds(r) == [("stop_loss", "danger")]
    ev = [e for e in r["events"] if e["event_type"] == "stop_loss"][0]
    assert ev["pnl"] < 0 and "硬止损" in ev["message"] and ev["shares"] == 800
    s = r["stats"]
    assert s["closed_count"] == 1 and s["win_count"] == 0 and s["win_rate_pct"] == 0.0 and s["total_return_pct"] < 0
    assert s["loss_count"] == 1 and s["realized_pnl"] == pytest.approx(ev["pnl"], abs=0.05)
    assert storage.get_all_plans()[0]["status"] == "closed"


def test_ma20_break_stop_and_trailing_stop(cfg, tmp_path):
    # MA20 破位止损：止损价在下方 5%，但收盘先跌破 MA20（5.62）却未跌破硬止损 -> 按 MA20 破位清仓
    tracker, storage = make_tracker(cfg, tmp_path, [make_plan(ma20=5.62, stop=5.30, high=6.0)])
    tracker.run_daily("2026-12-18", prices={"600335": 5.80})
    r = tracker.run_daily("2026-12-21", prices={"600335": 5.50})
    assert kinds(r) == [("stop_loss", "danger")]
    ev = [e for e in r["events"] if e["event_type"] == "stop_loss"][0]
    assert "MA20" in ev["message"] and ev["pnl"] < 0
    # 移动止盈：建仓后上涨，最高 6.95（浮盈 > 15% 收紧回撤至 3%），随后回撤到 6.55 清仓剩余
    tracker2, storage2 = make_tracker(cfg, tmp_path / "t2", [make_plan()])
    for d, px in [("2026-12-18", 5.80), ("2026-12-21", 5.86), ("2026-12-23", 6.40), ("2026-12-24", 6.95)]:
        tracker2.run_daily(d, prices={"600335": px})
    # 此时第1目标 6.34 已减 700 股、第2目标 6.62 已减 1000 股，剩余 100 股
    state = storage2.get_positions("holding")[0]
    assert state["remaining_shares"] == 100 and state["peak_close"] == 6.95
    r = tracker2.run_daily("2026-12-25", prices={"600335": 6.55})
    assert kinds(r) == [("take_profit", "success")]
    ev = [e for e in r["events"] if e["event_type"] == "take_profit"][0]
    assert "移动止盈" in ev["message"] and ev["pnl"] > 0 and ev["shares"] == 100
    assert storage2.get_all_plans()[0]["status"] == "closed"


def test_no_chase_and_observing_plan(cfg, tmp_path):
    tracker, storage = make_tracker(cfg, tmp_path, [make_plan()])
    # 跳空高开超过追高上限 5.93 -> 不追高，不成交
    r = tracker.run_daily("2026-12-18", prices={"600335": 6.20})
    assert any(e["event_type"] == "buy_skip" for e in r["events"]) and storage.get_trades() == []
    assert r["stats"]["holding_count"] == 0 and r["stats"]["watching_count"] == 1
    # 观察档（未分配仓位）即便触及触发价也不模拟建仓
    p_obs = make_plan(code="600860", name="京城股份", actionable=False)
    storage.save_plans("2026-12-17", [p_obs])
    r2 = tracker.run_daily("2026-12-21", prices={"600335": 5.80, "600860": 8.20})
    assert [t["code"] for t in storage.get_trades()] == ["600335"]
    assert any(e["code"] == "600860" and e["event_type"] == "watch" for e in r2["events"])


def test_missing_price_is_reported_and_not_traded(cfg, tmp_path):
    tracker, storage = make_tracker(cfg, tmp_path, [make_plan()])
    r = tracker.run_daily("2026-12-18", prices={})
    assert r["missing_codes"] == ["600335"] and storage.get_trades() == []
    console = tracker.render_console(r, use_color=False)
    assert "缺少最新行情" in console


def test_console_highlight_and_markdown_report(cfg, tmp_path):
    tracker, storage = make_tracker(cfg, tmp_path, [make_plan()])
    r_buy = tracker.run_daily("2026-12-18", prices={"600335": 5.80})
    colored = tracker.render_console(r_buy, use_color=True)
    assert "【触发买入】" in colored and "\033[1;92m" in colored
    plain = tracker.render_console(r_buy, use_color=False)
    assert "\033[" not in plain and "【触发买入】" in plain
    # 止损与止盈的标签/颜色常量
    assert LEVEL_STYLE["danger"][0] == "【触发止损警报】" and LEVEL_STYLE["success"][0] == "【触发止盈】"
    r_stop = tracker.run_daily("2026-12-21", prices={"600335": 5.40})
    c_stop = tracker.render_console(r_stop, use_color=True)
    assert "【触发止损警报】" in c_stop and "\033[1;91m" in c_stop
    md = tracker.render_markdown(r_stop)
    assert "【触发止损警报】" in md and "累计模拟胜率" in md and "模拟收益曲线" in md
    assert "初始资金：100,000.00 元" in md and f"总权益：{r_stop['stats']['equity']:,.2f} 元" in md
    # 落库事件与报告
    events = storage.get_events("2026-12-21")
    assert any(e["event_type"] == "stop_loss" for e in events)
    assert storage.get_tracker_runs()[-1]["trade_date"] == "2026-12-21"


def test_win_rate_mixed_trades(cfg, tmp_path):
    # 两笔计划：一笔止盈、一笔止损 -> 胜率 50%，总收益率=累计盈亏/初始资金
    plans = [make_plan(code="600335", name="国机汽车"), make_plan(code="600860", name="京城股份", trigger=8.0, high=8.24, stop=7.60,
             entry_batches=[{"batch": 1, "price": 8.0, "shares": 800}], take_profit_targets=[{"batch": 1, "price": 9.6, "reduce_ratio": 1.0, "gain_pct": 20.0}])]
    tracker, storage = make_tracker(cfg, tmp_path, plans)
    r = tracker.run_daily("2026-12-18", prices={"600335": 5.80, "600860": 8.05})
    assert sum(1 for e in r["events"] if e["event_type"] == "buy_trigger") == 2
    r = tracker.run_daily("2026-12-21", prices={"600335": 5.40, "600860": 9.70})
    s = r["stats"]
    assert s["closed_count"] == 2 and s["win_count"] == 1 and s["loss_count"] == 1 and s["win_rate_pct"] == 50.0
    assert s["total_pnl"] == pytest.approx(s["equity"] - s["initial_capital"], abs=0.05)
    assert s["total_return_pct"] == pytest.approx(s["total_pnl"] / s["initial_capital"] * 100.0, abs=0.01)
    assert s["holding_count"] == 0 and s["cash"] == pytest.approx(s["equity"], abs=0.05)


def test_fees_follow_config(cfg, tmp_path):
    storage = Storage(tmp_path / "f.sqlite3", initial_capital=100000.0)
    trader = PaperTrader(cfg, storage)
    # 佣金：万 2.5 且最低 5 元；印花税仅卖出；过户费双边
    assert trader.fee("buy", 10000.0) == pytest.approx(max(5.0, 10000 * 0.00025) + 10000 * 0.00001, abs=0.01)
    assert trader.fee("sell", 10000.0) == pytest.approx(5.0 + 10000 * 0.00001 + 10000 * 0.0005, abs=0.01)
    assert trader.fee("buy", 100000.0) == pytest.approx(25.0 + 1.0, abs=0.01)
    assert trader.fee("sell", 100000.0) == pytest.approx(25.0 + 1.0 + 50.0, abs=0.01)
    storage.close()
