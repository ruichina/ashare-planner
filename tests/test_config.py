"""config.yaml 与项目骨架的基础校验测试（第一步验收用）。"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def load() -> dict:
    with (ROOT / "config.yaml").open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def test_yaml_loads_and_has_sections():
    cfg = load()
    for section in ("app", "paths", "data_sources", "universe", "screener", "trade_planner", "tracker", "storage", "notifier", "ui", "runtime"):
        assert section in cfg, section


def test_data_source_priority_and_resilience():
    ds = load()["data_sources"]
    assert ds["quote_priority"] == ["tencent", "sina"]
    assert ds["history_priority"] == ["tencent", "sina"]
    assert ds["depth_priority"] == ["sina"]
    assert ds["eastmoney"]["enabled"] is False
    assert "eastmoney" not in load()["universe"]["stock_list_priority"]
    req = ds["request"]
    assert req["delay_seconds"] >= 0 and req["delay_jitter_seconds"] >= 0
    assert req["max_retries_per_source"] >= 1
    assert req["backoff_base_seconds"] > 0 and req["backoff_max_seconds"] >= req["backoff_base_seconds"]
    assert req["circuit_breaker"]["failure_threshold"] >= 1
    assert len(req["user_agents"]) >= 2
    assert req["rotate_user_agents"] is True
    assert ds["tencent"]["encoding"] == "gbk"
    assert ds["sina"]["encoding"] == "gb18030"
    assert ds["sina"]["referer"].startswith("https://sina.com.cn")
    assert ds["sina"]["enabled"] is True and ds["tencent"]["enabled"] is True


def test_cache_ttls_present():
    ttl = load()["data_sources"]["cache"]["ttl_seconds"]
    for key in ("quote", "history_daily", "fund_flow", "sector", "dragon_tiger", "stock_profile"):
        assert isinstance(ttl[key], int) and ttl[key] > 0, key
    assert ttl["stock_profile"] > ttl["quote"]


def test_universe_filters():
    u = load()["universe"]
    assert u["exclude_st"] is True
    assert u["exclude_bse"] is True and u["exclude_star_market"] is True
    assert "ST" in u["exclude_risky_names"]
    assert "688" in u["exclude_star_prefixes"]


def test_screener_thresholds():
    s = load()["screener"]
    # 旧版量价突破保留为基线策略（回测策略A），阈值结构保持
    st = s["strategies"][s["baseline_strategy"]]
    assert s["baseline_strategy"] == "volume_price_breakout"
    assert st["enabled"] is True
    assert st["min_above_ma20_pct"] >= 0
    assert st["turnover_rate_min"] < st["turnover_rate_max"]
    assert st["volume_ratio_min"] > 1.0
    assert st["min_change_pct"] < st["max_change_pct"]
    assert abs(sum(st["weights"].values()) - 1.0) < 1e-9
    assert 20 in st["ma_periods"] and 5 in st["ma_periods"]
    assert st["sector_effect"]["enabled"] is True
    # 新一代默认策略 mainline_leader_v2 六维权重与关键阈值
    assert s["active_strategy"] == "mainline_leader_v2"
    v2 = s["strategies"]["mainline_leader_v2"]
    assert v2["enabled"] is True
    w = v2["weights"]
    assert [w[k] for k in ("market", "sector", "rs", "pattern", "volume_price", "risk_reward")] == [15, 20, 20, 20, 15, 10]
    assert sum(w.values()) == 100
    assert v2["hard_filters"]["require_fresh_quote"] is True
    assert v2["hard_filters"]["require_uniform_adjust"] is True
    assert v2["trend"]["ma20_slope_min_pct"] > 0 and v2["trend"]["ma60_slope_min_pct"] < 0
    assert v2["risk"]["atr_stop_k"] > 0 and v2["risk"]["min_risk_reward"] == 2.0
    assert v2["sector"]["require_data"] is True


def test_trade_plan_rules():
    tp = load()["trade_planner"]
    rl = tp["risk_limits"]
    assert 0 < rl["max_single_position_pct"] <= rl["max_total_position_pct"] <= 100
    assert rl["max_holdings"] >= 1
    assert abs(sum(tp["entry"]["batch_ratios"]) - 1.0) < 1e-9
    assert tp["entry"]["batch_ratios"] == [0.3, 0.4, 0.3]
    sl = tp["stop_loss"]
    assert sl["hard_stop_pct"] == -5.0
    assert sl["use_support_break"] is True and sl["support_break_ma"] == 20
    assert sl["trailing_stop"]["activate_after_gain_pct"] > 0
    assert sl["trailing_stop"]["trail_distance_pct"] > 0
    tpo = tp["take_profit"]
    assert tpo["min_risk_reward_ratio"] == 2.0
    assert abs(sum(b["reduce_ratio"] for b in tpo["batches"]) - 1.0) < 1e-9
    gains = [b["gain_pct"] for b in tpo["batches"]]
    assert gains == sorted(gains) and len(set(gains)) == len(gains)
    mf = tp["market_filter"]
    assert mf["enabled"] is True and mf["benchmark_code"] == "sh000001"
    assert mf["below_ma_action"] in ("reduce", "empty")
    assert mf["below_ma_max_total_position_pct"] < rl["max_total_position_pct"]
    assert mf["data_missing_action"] in ("block_new", "allow")


def test_tracker_and_storage():
    cfg = load()
    tr = cfg["tracker"]
    assert tr["schedule"]["timezone"] == "Asia/Shanghai"
    assert tr["alerts"]["stop_loss_alert"] is True and tr["alerts"]["buy_alert"] is True
    assert tr["simulation"]["commission_rate"] > 0 and tr["simulation"]["stamp_duty_rate"] > 0
    assert cfg["storage"]["backend"] == "sqlite"
    assert cfg["runtime"]["paper_trading_only"] is True


def test_load_config_helper():
    import sys

    sys.path.insert(0, str(ROOT / "src"))
    from ashare_planner.config import load_config

    cfg = load_config()
    assert cfg["app"]["timezone"] == "Asia/Shanghai"
