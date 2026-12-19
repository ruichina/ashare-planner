"""V2.5-Pro 正式口径与工程重构回归测试（离线、临时 SQLite）。"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ashare_planner import bridge  # noqa: E402
from ashare_planner.config import load_config  # noqa: E402
from ashare_planner.storage import Storage  # noqa: E402
from ashare_planner.trade_planner import TradePlanner  # noqa: E402


RISK_ON = {"state": "risk_on", "max_total_position_pct": 80.0, "allow_new_positions": True, "as_of": "2026-12-19", "action": "allow", "label": "risk_on"}


def _cfg() -> dict:
    return load_config(ROOT / "config.yaml")


def test_formal_default_is_v25_without_v26_v27():
    v2 = _cfg()["screener"]["strategies"]["mainline_leader_v2"]
    assert v2["v24"]["enabled"] is True and v2["v25"]["enabled"] is True
    assert v2["v25"]["risk"]["atr_stop_k"] == 1.8
    assert v2["risk"]["atr_stop_k"] == 1.8 and v2["risk"]["max_stop_loss_pct"] == 7.5
    assert "v26" not in v2 and "v27" not in v2


def _plan_candidate():
    m = {
        "close": 11.6, "price": 11.6, "stage": "pullback", "stage_label": "突破回踩",
        "entry_trigger": 11.6, "support_price": 11.0, "stop_price": 11.0, "stop_pct": 5.17,
        "atr": 0.35, "atr_pct": 3.02, "atr_stop": 10.97, "target_price": 13.14,
        "target_basis": "V2.5 第一目标 = 2.2×实际止损", "target_gain_pct": 13.28,
        "risk_reward": 2.2, "expected_value_pct": 1.8, "ma5": 11.5, "ma10": 11.3, "ma20": 11.0,
        "high_20": 11.6, "high_5": 11.5, "support_ma": 11.0, "distance_ma20_pct": 5.0,
        "resistances": [{"label": "60日波段高点", "price": 13.14}],
        "breakout": None, "pullback": {"support": 11.2, "shrink_volume_ratio": 0.6, "days_ago": 3, "post_high": 11.9,
                                        "trigger_type": "ma_hold", "trigger_label": "均线回踩企稳"},
        "sw_industry": "电子", "warnings": [], "market_blocked": False,
    }
    return {"code": "600000", "name": "测试股", "price": 11.6, "score": 78.0, "rating": "B", "reasons": ["r"], "metrics": m}


def test_v25_planning_keeps_single_trailing_target():
    p = TradePlanner(_cfg()).build_plan(_plan_candidate(), RISK_ON)
    targets = p["take_profit_targets"]
    assert len(targets) == 1
    assert targets[0]["trail_remainder"] is True
    assert p["allocated_position_pct"] > 0 and p["actionable"] is True
    assert p["risk_reward_ratio"] == pytest.approx(targets[0]["risk_reward_ratio"])


def _plan_row_fixture(code: str, batch: str, run_date: str = "2026-12-18", alloc: float = 16.0, regime: dict | None = None):
    return {
        "code": code, "name": f"测试{code}", "actionable": True, "allocated_position_pct": alloc,
        "score": 80.0, "rating": "A", "current_price": 11.6, "entry_trigger_price": 11.6,
        "stop_loss_price": 10.9, "risk_reward_ratio": 2.2, "trade_date": run_date,
        "metrics": {"sw_industry": "电子", "turnover_rate": 5.0, "change_pct": 3.2, "float_market_cap": 8e9},
        "take_profit_targets": [{"price": 13.14, "reduce_ratio": 0.3, "gain_pct": 13.28}],
        "entry_batches": [], "total_capital": 100000.0,
    }


class _FakeService:
    def __init__(self, storage: Storage, root: Path, config: dict):
        self.storage = storage
        self.root = root
        self.config = config

    def show_status(self):
        return {"stats": {}, "trades": [], "equity_curve": []}

    def _export_dir(self, sub):
        p = self.root / sub
        p.mkdir(parents=True, exist_ok=True)
        return p

    def close(self):
        self.storage.close()


def _dashboard(tmp_path, monkeypatch, *, regime: dict):
    cfg = _cfg()
    storage = Storage(tmp_path / "pro.sqlite3", initial_capital=100000.0)
    base_stats = {"strategy": "mainline_leader_v2", "market": {"allow_long": True}}
    # 旧批次（同日早些时候）与最新批次
    storage.save_screen_run("2026-12-18", [], {**base_stats, "regime": regime}, batch_id="b1")
    storage.save_plans("2026-12-18", [_plan_row_fixture("600000", "b1")], batch_id="b1")
    storage.save_screen_run("2026-12-18", [], {**base_stats, "regime": regime}, batch_id="b2")
    storage.save_plans("2026-12-18", [_plan_row_fixture("600001", "b2")], batch_id="b2")
    with storage._lock:
        storage._conn.execute("UPDATE screen_runs SET created_at='2026-12-18T10:00:00' WHERE batch_id='b1'")
        storage._conn.execute("UPDATE screen_runs SET created_at='2026-12-18T10:30:00' WHERE batch_id='b2'")
        storage._conn.commit()
    svc = _FakeService(storage, tmp_path, cfg)
    monkeypatch.setattr(bridge, "_service", lambda: svc)
    monkeypatch.setattr(bridge, "_real_portfolio_view", lambda: {"positions": []})
    out = bridge.action_dashboard({"compact": True})
    return out, tmp_path / "pro.sqlite3"


def test_dashboard_isolates_latest_batch_and_expires_old(tmp_path, monkeypatch):
    out, db_path = _dashboard(tmp_path, monkeypatch, regime={"allow_new_positions": True, "max_total_position_pct": 80.0})
    assert out["latest_batch_id"] == "b2" and out["latest_run"]["batch_id"] == "b2"
    assert [p["code"] for p in out["plans"]] == ["600001"]
    assert all(p["batch_id"] == "b2" for p in out["plans"])
    st = Storage(db_path)
    try:
        statuses = {r["code"]: r["status"] for r in st._conn.execute("SELECT code,status FROM trade_plans").fetchall()}
        assert statuses == {"600000": "expired", "600001": "watching"}
    finally:
        st.close()


def test_dashboard_risk_gate_forces_zero_allocation_and_reason(tmp_path, monkeypatch):
    out, _ = _dashboard(tmp_path, monkeypatch, regime={"allow_new_positions": False, "max_total_position_pct": 0.0})
    assert out["risk_locked"] is True
    p = out["plans"][0]
    assert p["actionable"] is False and p["allocated_position_pct"] == 0.0 and p["risk_locked"] is True
    assert "实时风控锁定" in p["blocked_reason"] and "禁止新开仓" in p["blocked_reason"]
    assert "当前建议总仓位为0%" in p["blocked_reason"]
    assert p["change_pct"] == 3.2


def test_daily_quota_counts_existing_plan_by_run_date_even_if_trade_date_differs(tmp_path):
    cfg = _cfg()
    planner = TradePlanner(cfg)
    existing = [{"plan_id": "600000@2026-12-19", "code": "600000", "name": "旧计划", "status": "watching",
                 "allocated_position_pct": 16.0, "max_loss_pct_of_capital": 1.0, "run_date": "2026-12-19",
                 "trade_date": "2026-12-18", "created_at": "2026-12-19T09:00:00", "entry_batches": []}]
    # 评分门槛等不影响本测试：只验证 build_plans 的名额计数核心逻辑。
    calls = {"n": 0}
    orig = planner.build_plan

    def fake_build(rec, market_regime):
        calls["n"] += 1
        return {"code": rec["code"], "name": rec.get("name", ""), "actionable": True, "allocated_position_pct": 16.0,
                "entry_batches": [], "total_capital": 100000.0, "entry_trigger_price": 10.0, "stop_loss_price": 9.5,
                "max_loss_pct_of_capital": 1.0, "total_shares": 0, "total_amount_yuan": 0.0}

    planner.build_plan = fake_build  # type: ignore[method-assign]
    plans = planner.build_plans([{"code": f"60000{i}", "name": f"新{i}"} for i in range(1, 4)],
                                {"state": "risk_on", "allow_new_positions": True, "max_total_position_pct": 80.0, "as_of": "2026-12-19"},
                                existing_plans=existing)
    assert calls["n"] == 3
    assert sum(1 for p in plans if p.get("actionable")) == 1
    assert plans[0]["actionable"] is True and not plans[1]["actionable"] and not plans[2]["actionable"]
    planner.build_plan = orig  # type: ignore[method-assign]


def _watch_candidate():
    m = {
        "close": 17.94, "price": 17.94, "stage": "pullback", "stage_label": "突破回踩",
        "watch_only": True, "market_blocked": True, "sw_industry": "纺织服饰", "sector_name": "纺织服饰",
        "change_pct": 1.014, "turnover_rate": 4.349, "volume_ratio": 0.98,
        "entry_trigger": 17.94, "support_price": 17.59, "support_ma": 17.592,
        "atr_stop": 16.221, "atr": 0.955, "stop_price": 16.59, "stop_pct": 7.5,
        "target_price": 20.9, "target_gain_pct": 16.5, "target_basis": "V2.5 第一目标 = 2.2×实际止损",
        "risk_reward": 2.2, "expected_value_pct": 1.75,
        "pullback": {"support": 17.59, "trigger_type": "ma_alignment", "trigger_label": "站稳中短期多头均线"},
        "resistances": [{"label": "布林上轨", "price": 18.96}, {"label": "20日箱体前高", "price": 20.0}],
        "sub_scores": {"market": 0.0, "sector": 10.0, "rs": 40.0, "pattern": 85.0, "volume_price": 20.0, "risk_reward": 60.0},
    }
    return {"code": "002612", "name": "朗姿股份", "price": 17.94, "change_pct": 1.014,
            "score": 61.99, "rating": "C", "reasons": ["市场弱势，仅观察"], "metrics": m}


def test_dashboard_falls_back_to_latest_watchlist_and_aligns_dates(tmp_path, monkeypatch):
    cfg = _cfg()
    db_path = tmp_path / "watch.sqlite3"
    storage = Storage(db_path, initial_capital=100000.0)
    regime = {
        "allow_new_positions": False, "max_total_position_pct": 0.0, "state": "weak",
        "evidence": {"as_of": "2026-12-18", "close": 3900.0},
        "v2_market": {"regime": "weak", "score": 20.0, "allow_long": False,
                      "block_reasons": ["上涨家数占比 29% 低于 35%", "涨跌比 0.44 低于 0.7"]},
    }
    stats = {"strategy": "mainline_leader_v2", "actionable_count": 0, "regime": regime,
             "market": {"allow_long": False, "breadth": {"up": 1200}}}
    storage.save_screen_run("2026-12-19", [_watch_candidate()], stats, batch_id="watch-1")
    svc = _FakeService(storage, tmp_path, cfg)
    monkeypatch.setattr(bridge, "_service", lambda: svc)
    monkeypatch.setattr(bridge, "_real_portfolio_view", lambda: {"positions": []})
    out = bridge.action_dashboard({})

    assert out["latest_run_date"] == "2026-12-19"
    assert out["plans"] == []
    assert out["executable_plan_count"] == 0 and out["watchlist_fallback"] is True
    assert [w["code"] for w in out["watchlist_plans"]] == ["002612"]
    w = out["watchlist_plans"][0]
    assert w["watch_only"] is True and w["actionable"] is False
    assert w["allocated_position_pct"] == 0.0 and w["total_shares"] == 0 and w["total_amount_yuan"] == 0.0
    assert w["risk_locked"] is True and "观察名单" in w["blocked_reason"]
    assert "实时风控锁定" in w["blocked_reason"] and "禁止新开仓" in w["blocked_reason"]
    assert w["entry_range_low"] == pytest.approx(17.59) and w["entry_range_high"] == pytest.approx(17.94)
    assert w["stop_loss_price"] == pytest.approx(16.59) and w["stop_loss_pct"] == pytest.approx(7.5)
    assert w["risk_reward_ratio"] == pytest.approx(2.2)
    assert w["entry_batches"][0]["requires"] == "watch"
    assert w["entry_batches"][0]["ratio"] == 0.0 and w["entry_batches"][0]["shares"] == 0
    assert w["take_profit_targets"][0]["price"] == pytest.approx(20.9)
    assert w["take_profit_targets"][0]["reduce_ratio"] == 0.0
    assert w["metrics"]["watch_only"] is True and w["metrics"]["sub_scores"]["sector"] == 10.0
    assert w["reason_tags"]
    ms = out["market_status"]
    assert ms["as_of"] == "2026-12-19" and ms["latest_run_date"] == "2026-12-19"
    assert ms["data_as_of"] == "2026-12-18"

    # 紧凑版（Agent 工具）同样返回观察名单回退字段。
    monkeypatch.setattr(bridge, "_service", lambda: _FakeService(Storage(db_path), tmp_path, cfg))
    compact = bridge.action_dashboard({"compact": True})
    assert compact["watchlist_fallback"] is True and compact["executable_plan_count"] == 0
    assert compact["watchlist_plans"][0]["code"] == "002612"
    assert compact["watchlist_plans"][0]["risk_locked"] is True
    assert compact["watchlist_plans"][0]["allocated_position_pct"] == 0.0
    assert compact["market_status"]["as_of"] == "2026-12-19"


def test_market_status_date_uses_latest_run_not_evidence_date(tmp_path, monkeypatch):
    regime = {**RISK_ON, "evidence": {"as_of": "2026-12-19", "close": 3900.0}}
    out, _ = _dashboard(tmp_path, monkeypatch, regime=regime)
    assert out["market_status"]["as_of"] == "2026-12-18"
    assert out["market_status"]["data_as_of"] == "2026-12-19"
    assert out["market_status"]["latest_run_date"] == "2026-12-18"
