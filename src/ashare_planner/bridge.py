"""DSH 插件桥接入口（单次调用、输出纯 JSON）。

由 DSH Host 插件（dsh-stock-planner）以子进程方式调用：

    python -m ashare_planner.bridge <action> [--payload-json '<json>']

    python -m ashare_planner.bridge --actions      # 列出可用动作（自检用）

约定：
    - 标准输出只写一行 JSON：{"ok": true, "value": ...} 或 {"ok": false, "error": {...}}；
    - 日志/告警一律走 stderr，不污染 stdout；
    - 所有金额/评分/阈值判断都由本模块背后的原选股系统（AppService）完成，
      Host 插件只做转发、状态汇总与展示。
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import logging
import math
import os
import re
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from ashare_planner import position_analysis, position_levels

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validate_date(value: Any) -> str | None:
    """交易日参数只允许空或 YYYY-MM-DD；日期会进入导出文件名，必须挡住路径穿越。"""
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    if not _DATE_RE.match(text):
        raise ValueError(f"date 必须是 YYYY-MM-DD，收到: {text!r}")
    datetime.strptime(text, "%Y-%m-%d")  # 校验真实存在的日期
    return text


def _project_root() -> Path:
    # src/ashare_planner/bridge.py -> 项目根目录；ASHARE_PLANNER_ROOT 仅供集成测试指定隔离根目录
    override = os.environ.get("ASHARE_PLANNER_ROOT")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2]


def _configure_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def _silence_logging(root: Path) -> None:
    """子进程日志只写 stderr，且尽量不落盘刷屏。"""
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    try:
        log_dir = root / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_dir / "stock_planner.log", encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers, force=True)


def _service():
    from ashare_planner.config import load_config
    from ashare_planner.service import AppService

    root = _project_root()
    config_path = os.environ.get("ASHARE_PLANNER_CONFIG")
    config = load_config(config_path) if config_path else load_config(root / "config.yaml")
    return AppService(config, root=root)


# ---------- 只读汇总 ----------

def _load_json(text: Any, default: Any) -> Any:
    if text is None:
        return default
    if isinstance(text, (dict, list)):
        return text
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        return default


def _expire_stale_plans(service, latest_run_date: str | None, latest_batch_id: str | None = None) -> int:
    """V2.0 跨日计划隔离：把「非最新交易日生成、仍未触发买入」的旧计划标记为 expired。

    具体规则见 storage.db.expire_plans_before；holding 的已有持仓计划保留（在持仓区展示），closed 不动。
    """
    return service.storage.expire_plans_before(latest_run_date, latest_batch_id)


def _plan_row(row: dict[str, Any], today: str | None = None) -> dict[str, Any]:
    plan = _load_json(row.get("plan_json"), {})
    metrics = plan.get("metrics") or {}
    targets = []
    for t in plan.get("take_profit_targets") or []:
        targets.append({
            "batch": t.get("batch"), "gain_pct": t.get("gain_pct"), "price": t.get("price"),
            "reduce_ratio": t.get("reduce_ratio"), "risk_reward_ratio": t.get("risk_reward_ratio"),
            "basis": t.get("basis"), "source": t.get("source"),
        })
    batches = []
    for b in plan.get("entry_batches") or []:
        batches.append({
            "batch": b.get("batch"), "label": b.get("label"), "ratio": b.get("ratio"), "price": b.get("price"),
            "price_range_low": b.get("price_range_low"), "price_range_high": b.get("price_range_high"),
            "trigger_note": b.get("trigger_note"), "position_pct_of_capital": b.get("position_pct_of_capital"),
            "amount_yuan": b.get("amount_yuan"), "shares": b.get("shares"), "lots": b.get("lots"),
        })
    return {
        "plan_id": row.get("plan_id"),
        "run_date": row.get("run_date"),
        "batch_id": row.get("batch_id"),
        "code": plan.get("code") or row.get("code"),
        "name": plan.get("name") or row.get("name"),
        "created_at": plan.get("created_at") or row.get("created_at"),
        "status": row.get("status"),
        "actionable": bool(plan.get("actionable")),
        "stale": bool(today and str(row.get("run_date") or "") and str(row.get("run_date")) != str(today)),
        "score": plan.get("score"),
        "rating": plan.get("rating"),
        "sector": plan.get("sector") or metrics.get("sw_industry") or "",
        "change_pct": metrics.get("change_pct", plan.get("change_pct")),
        "turnover_rate": metrics.get("turnover_rate", plan.get("turnover_rate")),
        "current_price": plan.get("current_price"),
        "trigger_type": plan.get("trigger_type"),
        "entry_mode": plan.get("entry_mode") or plan.get("trigger_type"),
        "entry_mode_label": plan.get("entry_mode_label") or ("突破追高" if plan.get("trigger_type") == "breakout" else "回踩低吸"),
        "chase_limit_pct": plan.get("chase_limit_pct"),
        "real_target_price": plan.get("real_target_price"),
        "real_target_basis": plan.get("real_target_basis"),
        "real_first_rr": plan.get("real_first_rr", plan.get("risk_reward_ratio")),
        "min_real_risk_reward": plan.get("min_real_risk_reward"),
        "resistance": plan.get("resistance"),
        "entry_trigger_price": plan.get("entry_trigger_price"),
        "entry_range_low": plan.get("entry_range_low"),
        "entry_range_high": plan.get("entry_range_high"),
        "entry_batches": batches,
        "stop_loss_price": plan.get("stop_loss_price"),
        "stop_loss_basis": plan.get("stop_loss_basis"),
        "stop_loss_pct": plan.get("stop_loss_pct"),
        "take_profit_targets": targets,
        "trailing_stop": plan.get("trailing_stop"),
        "risk_reward_ratio": plan.get("risk_reward_ratio"),
        "weighted_risk_reward_ratio": plan.get("weighted_risk_reward_ratio"),
        "risk_per_share": plan.get("risk_per_share"),
        "total_capital": plan.get("total_capital"),
        "max_position_pct": plan.get("max_position_pct"),
        "risk_based_position_pct": plan.get("risk_based_position_pct"),
        "allocated_position_pct": plan.get("allocated_position_pct"),
        "max_loss_amount": plan.get("max_loss_amount"),
        "max_loss_pct_of_capital": plan.get("max_loss_pct_of_capital"),
        "total_shares": plan.get("total_shares"),
        "total_amount_yuan": plan.get("total_amount_yuan"),
        "avg_entry_price": plan.get("avg_entry_price"),
        "max_holdings": plan.get("max_holdings"),
        "max_new_positions_per_day": plan.get("max_new_positions_per_day"),
        "min_cash_reserve_pct": plan.get("min_cash_reserve_pct"),
        "max_sector_concentration_pct": plan.get("max_sector_concentration_pct"),
        "market_regime": plan.get("market_regime"),
        "notes": plan.get("notes") or [],
        "reasons": plan.get("reasons") or [],
        "metrics": {
            k: metrics.get(k) for k in (
                "stage", "stage_label", "sw_industry", "excess_market", "excess_sector", "leader_percentile",
                "market_regime", "market_score", "market_summary", "atr_pct", "stop_pct", "risk_reward",
                "expected_value_pct", "sector_strength_score", "volume_ratio", "turnover_rate", "amount",
                "float_market_cap", "above_ma20_pct", "ma5", "ma10", "ma20", "ma60", "watch_only", "change_pct", "sub_scores",
                "close_position", "upper_shadow_ratio", "distribution_days", "adjust", "kline_date",
            ) if k in metrics
        },
    }


def _candidate_row(row: dict[str, Any]) -> dict[str, Any]:
    raw_metrics = row.get("metrics")
    metrics = raw_metrics if isinstance(raw_metrics, dict) else _load_json(row.get("metrics_json"), {})
    raw_reasons = row.get("reasons")
    reasons = raw_reasons if isinstance(raw_reasons, list) else _load_json(row.get("reasons_json"), [])
    return {
        "run_date": row.get("run_date"),
        "code": row.get("code"),
        "name": row.get("name"),
        "rank": row.get("rank"),
        "price": row.get("price"),
        "change_pct": row.get("change_pct"),
        "score": row.get("score"),
        "rating": row.get("rating"),
        "sector": row.get("sector"),
        "reasons": reasons,
        "metrics": metrics,
    }


def _watchlist_plan_row(row: dict[str, Any], *, run_date: str | None, batch_id: str | None,
                        created_at: str | None, cfg: dict[str, Any],
                        market_blocked: bool = False, market_blocked_reason: str = "") -> dict[str, Any]:
    """把研究用观察候选（metrics.watch_only）映射为只读的 plan-like 结构，供仪表盘常驻卡片复盘。

    观察名单永不生成交易计划：actionable=False、仓位/股数/金额=0，并强制 risk_locked=True。
    """
    c = _candidate_row(row)
    m = c.get("metrics") or {}

    def num(key: str) -> float | None:
        try:
            v = m.get(key)
            return float(v) if v is not None and v != "" else None
        except (TypeError, ValueError):
            return None

    try:
        price = float(c.get("price")) if c.get("price") is not None else num("close")
    except (TypeError, ValueError):
        price = num("close")
    trigger = num("entry_trigger") or price or num("close")
    support = num("support_price") or num("support_ma") or trigger
    stop = num("stop_price") or num("atr_stop")
    target = num("target_price")
    rr = num("risk_reward")
    stop_pct = num("stop_pct")
    gain = num("target_gain_pct")
    if gain is None and target is not None and price and price > 0:
        gain = round((target / price - 1.0) * 100.0, 2)
    lo_candidates = [x for x in (support, trigger) if x is not None]
    if len(lo_candidates) == 2:
        low, high = min(lo_candidates), max(lo_candidates)
    else:
        low = high = lo_candidates[0] if lo_candidates else None
    risk_ps = round(trigger - stop, 4) if trigger is not None and stop is not None and trigger > stop else None

    pull = m.get("pullback") if isinstance(m.get("pullback"), dict) else {}
    trigger_label = str(pull.get("trigger_label") or m.get("stage_label") or "观察触发条件")
    tp = cfg.get("trade_planner") or {}
    trailing = (tp.get("stop_loss") or {}).get("trailing_stop") or {}
    rl = tp.get("risk_limits") or {}
    try:
        total_capital = float(tp.get("total_capital") or 0.0)
    except (TypeError, ValueError):
        total_capital = 0.0
    try:
        max_pos = float(rl.get("max_single_position_pct") or tp.get("max_position_pct") or 0.0)
    except (TypeError, ValueError):
        max_pos = 0.0
    strat = ((cfg.get("screener") or {}).get("strategies") or {}).get("mainline_leader_v2") or {}
    try:
        target_r = float(((strat.get("v25") or {}).get("risk") or {}).get("target_r_multiple") or 2.2)
    except (TypeError, ValueError):
        target_r = 2.2

    tail = "今日可执行计划 0 条，回退加载观察名单；仅作技术结构与关键价位复盘，不生成交易计划、不分配仓位。"
    if market_blocked and market_blocked_reason:
        blocked = market_blocked_reason.rstrip("；;。 ") + "；" + tail
    else:
        blocked = "观察名单锁定：" + tail

    targets = []
    if target is not None:
        targets.append({
            "batch": 1, "gain_pct": gain, "price": target, "reduce_ratio": 0.0,
            "risk_reward_ratio": rr, "basis": m.get("target_basis") or f"V2.5 {target_r:g}R 技术目标参考",
            "source": "watchlist_research",
        })
    batches = [{
        "batch": 1, "label": trigger_label, "requires": "watch", "ratio": 0.0,
        "price": trigger, "price_range_low": low, "price_range_high": high,
        "trigger_note": "观察名单仅用于复盘，不生成建仓/加仓指令",
        "position_pct_of_capital": 0.0, "amount_yuan": 0.0, "shares": 0, "lots": 0,
    }]
    return {
        "plan_id": f"watch:{run_date or ''}:{c.get('code')}",
        "run_date": run_date, "batch_id": batch_id,
        "code": c.get("code"), "name": c.get("name"), "created_at": created_at,
        "status": "observing", "actionable": False, "stale": False,
        "watch_only": True, "research_only": True, "risk_locked": True, "blocked_reason": blocked,
        "score": c.get("score"), "rating": c.get("rating"),
        "sector": c.get("sector") or m.get("sw_industry") or "",
        "change_pct": c.get("change_pct"), "turnover_rate": m.get("turnover_rate"),
        "current_price": price, "trigger_type": "watchlist", "entry_mode": "watchlist", "entry_mode_label": "观察名单",
        "real_target_price": target, "real_target_basis": f"V2.5 {target_r:g}R 观察目标", "real_first_rr": rr,
        "entry_trigger_price": trigger, "entry_range_low": low, "entry_range_high": high,
        "entry_batches": batches, "stop_loss_price": stop, "stop_loss_pct": stop_pct,
        "take_profit_targets": targets, "trailing_stop": trailing,
        "risk_reward_ratio": rr, "weighted_risk_reward_ratio": rr, "risk_per_share": risk_ps,
        "total_capital": total_capital, "max_position_pct": max_pos, "risk_based_position_pct": 0.0,
        "allocated_position_pct": 0.0, "max_loss_amount": 0.0, "max_loss_pct_of_capital": 0.0,
        "total_shares": 0, "total_amount_yuan": 0.0, "avg_entry_price": None,
        "max_holdings": rl.get("max_holdings"), "max_new_positions_per_day": rl.get("max_new_positions_per_day"),
        "min_cash_reserve_pct": rl.get("min_cash_reserve_pct"),
        "max_sector_concentration_pct": rl.get("max_sector_concentration_pct"),
        "notes": [
            "观察名单回退：仅用于技术结构、量价与关键价位复盘，不生成交易计划、不占用资金或持仓名额。",
            "该标的未通过可执行门槛或当前大盘禁止新开仓；以上价位均为研究参考，不构成买卖建议。",
        ],
        "reasons": c.get("reasons") or [], "metrics": dict(m),
    }


def _db_conn(service):
    return service.storage._conn


# ---------- 界面辅助：入选理由标签 / 大盘状态 / 我的持仓（dsv-stock-tracker 台账） ----------

def _reason_tags(reasons: list[str], metrics: dict[str, Any]) -> list[dict[str, str]]:
    """把冗长的入选理由压缩成前端可渲染的标签（最多 4 个，按重要性）。"""
    tags: list[dict[str, str]] = []
    text = " ".join(str(r) for r in (reasons or []))
    m = metrics or {}

    def add(label: str, tone: str = "accent") -> None:
        if label and all(t["label"] != label for t in tags):
            tags.append({"label": label, "tone": tone})

    stage = m.get("stage_label") or m.get("stage")
    if stage:
        add(str(stage), "warn" if m.get("stage") in ("acceleration", "exhaustion") else "accent")
    sw = m.get("sw_industry") or m.get("sector_name")
    if sw:
        add(str(sw), "dim")
    em = m.get("excess_market")
    if em is not None:
        try:
            v = float(em)
            if v >= 8:
                add(f"20日超额 +{v:.1f}%", "up")
            elif v > 0:
                add(f"相对强度 +{v:.1f}%", "up")
        except (TypeError, ValueError):
            pass
    vr = m.get("volume_ratio")
    if vr is not None:
        try:
            if float(vr) >= 1.8:
                add(f"放量 {float(vr):.1f}x", "up")
        except (TypeError, ValueError):
            pass
    if "多头排列" in text or "均线多头" in text:
        add("均线多头", "dim")
    if "量价齐升" in text:
        add("量价齐升", "up")
    if "派发" in text and m.get("distribution_days") in (0, "0"):
        add("无派发", "dim")
    if m.get("watch_only"):
        add("仅观察", "warn")
    return tags[:4]


def _market_status(service, latest: dict[str, Any] | None, cfg: dict[str, Any]) -> dict[str, Any]:
    """顶部状态栏：大盘情绪 + 建议总仓位上限 + 阻断原因。"""
    regime = (latest or {}).get("regime") or {}
    stats = (latest or {}).get("stats") or {}
    v2 = stats.get("market") or regime.get("v2_market") or {}
    ev = regime.get("evidence") or {}
    allow = bool(regime.get("allow_new_positions", False)) and bool(v2.get("allow_long", True))
    state = str(v2.get("regime") or regime.get("state") or "unknown")
    labels = {"bull": "强势做多", "range": "震荡可做", "weak": "弱势空仓", "risk_on": "risk_on", "reduce": "reduce", "empty": "empty"}
    return {
        "state": state,
        "label": labels.get(state, state),
        "headline": regime.get("label") or ("暂无选股运行" if not latest else ""),
        "allow_new_positions": allow,
        "max_total_position_pct": float(regime.get("max_total_position_pct") or 0.0),
        "score": v2.get("score") if v2.get("score") is not None else stats.get("market", {}).get("score"),
        "block_reasons": v2.get("block_reasons") or stats.get("market", {}).get("block_reasons") or [],
        "evidence": ev,
        # 顶部日期与下方最新运行批次保持一致；行情证据日期单独保留，便于悬浮核对。
        "as_of": (latest or {}).get("run_date") or ev.get("as_of"),
        "data_as_of": ev.get("as_of"),
        "strategy": stats.get("strategy") or (latest or {}).get("strategy"),
        "latest_run_date": (latest or {}).get("run_date"),
    }


def _real_portfolio_path() -> Path:
    """真实持仓台账文件：项目内 data/portfolio/real_portfolio.json，可用环境变量覆盖（测试用）。"""
    override = os.environ.get("ASHARE_REAL_PORTFOLIO_FILE")
    if override:
        return Path(override)
    return _project_root() / "data" / "portfolio" / "real_portfolio.json"


def _real_portfolio_view() -> dict[str, Any]:
    from ashare_planner import real_portfolio

    state, imported = real_portfolio.load_state(_real_portfolio_path())
    return real_portfolio.view_state(state, _real_portfolio_path(), imported=imported)


def _real_positions_for_ui(view: dict[str, Any]) -> list[dict[str, Any]]:
    """把真实持仓整理成前端「我的持仓」表与操作建议使用的扁平结构（兼容旧 my_positions 字段）。"""
    out: list[dict[str, Any]] = []
    for p in view.get("positions") or []:
        out.append({
            "id": p.get("id"), "code": p.get("code"), "name": p.get("name"), "price": p.get("cost_price"), "cost_price": p.get("cost_price"),
            "quantity": p.get("shares"), "shares": p.get("shares"), "last_price": p.get("last_price"),
            "cost": p.get("cost_value"), "cost_value": p.get("cost_value"), "market_value": p.get("market_value"),
            "pnl": p.get("pnl"), "pnl_pct": p.get("pnl_pct"), "weight_pct": p.get("weight_pct"),
            "stop_loss": p.get("stop_loss"), "take_profit": p.get("take_profit"), "note": p.get("note"),
            "last_price_at": p.get("last_price_at"), "last_price_source": p.get("last_price_source"),
            "opened_at": p.get("opened_at"), "updated_at": p.get("updated_at"), "source": "real_portfolio",
            "plan_id": p.get("plan_id"),
        })
    return out


def action_real_portfolio(payload: dict[str, Any]) -> dict[str, Any]:
    """读取真实持仓台账（现金 + 持仓，按现价重算市值/浮盈）。"""
    return {"portfolio": _real_portfolio_view()}


def action_real_add(payload: dict[str, Any]) -> dict[str, Any]:
    """添加一只真实持仓（或对已有代码合并加仓，按加权平均成本）；不会改动现金。"""
    from ashare_planner import real_portfolio

    payload = dict(payload or {})
    code = real_portfolio.normalize_code(payload.get("code"))
    # 名称留空时补全：本地快照 → 实时行情（失败不影响写入）
    if not str(payload.get("name") or "").strip():
        try:
            snap = action_search({"query": code}).get("items") or []
            hit = next((x for x in snap if x.get("code") == code), None)
            if hit:
                payload["name"] = hit.get("name") or ""
        except Exception:  # noqa: BLE001
            pass
    result = real_portfolio.add_position(_real_portfolio_path(), payload)
    portfolio = result.pop("portfolio")
    return {"ok": True, "merged": result.get("merged"), "position": result.get("position"), "portfolio": portfolio, "real_portfolio": portfolio}


def action_real_update(payload: dict[str, Any]) -> dict[str, Any]:
    """编辑真实持仓：股数、成本价、止损/止盈价、备注。"""
    from ashare_planner import real_portfolio

    result = real_portfolio.update_position(_real_portfolio_path(), payload)
    portfolio = result.pop("portfolio")
    return {"ok": True, "position": result.get("position"), "portfolio": portfolio, "real_portfolio": portfolio}


def action_real_remove(payload: dict[str, Any]) -> dict[str, Any]:
    """从真实持仓中删除一只（仅删除记录，不产生模拟成交）。"""
    from ashare_planner import real_portfolio

    result = real_portfolio.remove_position(_real_portfolio_path(), payload)
    portfolio = result.pop("portfolio")
    return {"ok": True, "removed": result.get("removed"), "portfolio": portfolio, "real_portfolio": portfolio}


def action_real_cash(payload: dict[str, Any]) -> dict[str, Any]:
    """手动设置真实账户的可用现金。"""
    from ashare_planner import real_portfolio

    result = real_portfolio.set_cash(_real_portfolio_path(), payload)
    portfolio = result.pop("portfolio")
    return {"ok": True, "portfolio": portfolio, "real_portfolio": portfolio}


def action_real_refresh(payload: dict[str, Any]) -> dict[str, Any]:
    """用实时行情（腾讯主源，新浪兜底）刷新真实持仓现价与浮盈。"""
    from ashare_planner import real_portfolio

    path = _real_portfolio_path()
    state, imported = real_portfolio.load_state(path)
    codes = [p["code"] for p in state.get("positions") or []]
    quotes: dict[str, dict[str, Any]] = {}
    quote_error = None
    if codes:
        service = _service()
        try:
            try:
                quotes = service.tracker.fetch_latest_quote(codes, use_cache=False)
            except Exception as exc:  # noqa: BLE001
                quote_error = str(exc)[:160]
        finally:
            service.close()
    result = real_portfolio.apply_quotes(path, quotes)
    portfolio = result["portfolio"]
    if quote_error and not quotes:
        return {"ok": True, "updated": [], "failed": codes, "quote_error": quote_error, "portfolio": portfolio, "real_portfolio": portfolio}
    return {"ok": True, "updated": result.get("updated") or [], "failed": result.get("failed") or [], "portfolio": portfolio, "real_portfolio": portfolio}


def _fetch_indicators(service, code: str, count: int = 120) -> tuple[dict[str, Any], str | None]:
    """取日K并计算指标（MA/ATR/20日高低/量比等）；失败返回 ({}, 错误说明)。"""
    try:
        bars = service.fetcher.fetch_daily_bars(code, count=count, use_cache=True)
        if bars is None or len(bars) < 20:
            return {}, "日K数据不足（<20 根）"
        from ashare_planner.screener.v2_analysis import compute_v2_frame

        df = compute_v2_frame(bars)
        row = df.iloc[-1]
        recent = df.tail(5)
        amps = [((float(r["high"]) - float(r["low"])) / float(r["close"]) * 100.0) for _, r in recent.iterrows() if float(r["close"]) > 0 and float(r["high"]) >= float(r["low"])]
        ind = {
            "close": float(row["close"]), "ma5": _r(row["ma5"], 3), "ma10": _r(row["ma10"], 3), "ma20": _r(row["ma20"], 3), "ma60": _r(row["ma60"], 3),
            "atr": _r(row["atr"], 3), "high_5": _r(row.get("high_5")), "high_10": _r(row.get("high_10")), "high_20": _r(row["high_20"]), "low_20": _r(row["low_20"]),
            "high_60": _r(row.get("high_60")), "low_60": _r(row.get("low_60")),
            "ret5": _r(row.get("ret5")), "ret20": _r(row["ret20"]), "volume_ratio": _r(row["volume_ratio_20"]),
            "kline_date": str(row["date"])[:10] if "date" in df.columns else "",
            "above_ma20": bool(row["close"] > row["ma20"]) if pd.notna(row["ma20"]) else None,
            "ma_aligned": bool(row["ma5"] >= row["ma10"] >= row["ma20"]) if all(pd.notna(row[k]) for k in ("ma5", "ma10", "ma20")) else None,
            "swing_pct": _r(sum(amps) / len(amps), 2) if amps else None,
        }
        return ind, None
    except Exception as exc:  # noqa: BLE001
        return {}, f"日K获取失败：{str(exc)[:100]}"


def action_smart_levels(payload: dict[str, Any]) -> dict[str, Any]:
    """为真实持仓（全部或指定 code）智能推荐止损价与三档止盈价。联网取实时行情+日K。"""
    payload = payload or {}
    only = str(payload.get("code") or "").strip()
    if only:
        only = _validate_code(only)
    view = _real_portfolio_view()
    positions = [p for p in view.get("positions") or [] if not only or p["code"] == only]
    if not positions:
        raise ValueError("真实持仓里没有可分析的股票" if only else "真实持仓为空，请先添加持仓")
    service = _service()
    try:
        quotes: dict[str, dict[str, Any]] = {}
        try:
            quotes = service.tracker.fetch_latest_quote([p["code"] for p in positions], use_cache=False)
        except Exception:  # noqa: BLE001
            quotes = {}
        items: list[dict[str, Any]] = []
        for p in positions:
            q = quotes.get(p["code"]) or {}
            ind, err = _fetch_indicators(service, p["code"], 120)
            item = position_levels.recommend_levels(p, price=_r(q.get("price")) if q else None, indicators=ind, quote=q)
            if err:
                item["kline_warning"] = err
            items.append(item)
        return {"items": items, "count": len(items), "generated_at": datetime.now().isoformat(timespec="seconds")}
    finally:
        service.close()


def action_position_analysis(payload: dict[str, Any]) -> dict[str, Any]:
    """持仓分析：只分析真实持仓台账里的股票，结合盘中实时/收盘数据给出操作意见与建议。

    payload: {mode: 'auto'|'intraday'|'close', code?: 只分析一只}
    """
    payload = payload or {}
    only = str(payload.get("code") or "").strip()
    if only:
        only = _validate_code(only)
    view = _real_portfolio_view()
    positions = [p for p in view.get("positions") or [] if not only or p["code"] == only]
    phase = position_analysis.session_phase()
    mode = position_analysis.resolve_mode(payload.get("mode"), phase)
    service = _service()
    try:
        # 市场状态：复用最近一次运行的大盘环境（不额外联网拉全市场）
        market: dict[str, Any] = {}
        try:
            conn = _db_conn(service)
            latest = conn.execute("SELECT run_date, stats_json, regime_json FROM screen_runs ORDER BY run_date DESC LIMIT 1").fetchone()
            if latest is not None:
                latest_d = dict(latest)
                market = _market_status(service, {"run_date": latest_d.get("run_date"), "stats": _load_json(latest_d.get("stats_json"), {}), "regime": _load_json(latest_d.get("regime_json"), {})}, service.config)
        except Exception:  # noqa: BLE001
            market = {}
        items: list[dict[str, Any]] = []
        index_chg = None
        if positions:
            codes = [p["code"] for p in positions]
            quotes: dict[str, dict[str, Any]] = {}
            quote_error = None
            try:
                df = service.fetcher.fetch_quotes(codes + ["sh000001"], use_cache=False)
                for row in df.to_dict("records"):
                    c = str(row.get("code") or "").zfill(6)
                    px = _r(row.get("price"))
                    if px is None or px <= 0:
                        continue
                    quotes[c] = {
                        "price": px, "name": row.get("name"), "change_pct": _r(row.get("change_pct")), "prev_close": _r(row.get("prev_close")),
                        "open": _r(row.get("open")), "high": _r(row.get("high")), "low": _r(row.get("low")), "amplitude": _r(row.get("amplitude")),
                        "volume_ratio": _r(row.get("volume_ratio")), "turnover_rate": _r(row.get("turnover_rate")), "amount": row.get("amount"),
                        "limit_up": _r(row.get("limit_up")), "limit_down": _r(row.get("limit_down")),
                        "quote_time": str(row.get("quote_time") or ""), "source": row.get("source") or "", "fetched_at": str(row.get("fetched_at") or ""),
                    }
                sh = quotes.pop("000001", None) or quotes.pop("sh000001", None)
                if sh:
                    index_chg = _r(sh.get("change_pct"))
                # 标记行情是否为当日数据（非交易时段/节假日返回的是最近交易日收盘，不能当“盘中实时”）
                today = phase.get("date")
                for _q in quotes.values():
                    _q["is_today"] = bool(today and str(_q.get("quote_time") or "")[:10] == today)
            except Exception as exc:  # noqa: BLE001
                quote_error = str(exc)[:120]
            # 策略引擎参数：费率取 tracker.simulation 配置；组合约束取 trade_planner.risk_limits；策略阈值取 position_strategy（可选）
            tp_cfg = service.config.get("trade_planner", {}) or {}
            rl = tp_cfg.get("risk_limits", {}) or {}
            sim_cfg = (service.config.get("tracker", {}) or {}).get("simulation", {}) or {}
            strategy_cfg: dict[str, Any] = {**(service.config.get("position_strategy") or {})}
            strategy_cfg["fees"] = {k: sim_cfg.get(k) for k in ("commission_rate", "min_commission_yuan", "stamp_duty_rate", "transfer_fee_rate", "slippage_bps") if sim_cfg.get(k) is not None}
            portfolio_ctx: dict[str, Any] = {
                "cash": _r(view.get("cash")) or 0.0, "market_value": _r(view.get("market_value")) or 0.0, "total_assets": _r(view.get("total_assets")) or 0.0,
                "max_single_position_pct": float(rl.get("max_single_position_pct", 25.0)), "max_total_position_pct": float(rl.get("max_total_position_pct", 80.0)),
                "min_cash_reserve_pct": float(rl.get("min_cash_reserve_pct", 20.0)),
            }
            for p in positions:
                q = quotes.get(p["code"]) or {}
                ind, err = _fetch_indicators(service, p["code"], 120)
                # 策略方案（清仓/减仓/加仓/做T）由 position_strategy 在 analyze_position 内统一生成；
                # t_extra 不再由 bridge 自行用振幅拼凑，仅保留空占位（旧测试可显式传入覆盖）
                t_extra: dict[str, Any] = {"t_ok": False, "t_plan": None, "t_reason": ""}
                item = position_analysis.analyze_position(p, quote=q, indicators=ind, mode=mode, index_chg=index_chg, t_extra=t_extra,
                                                          market=market, portfolio=portfolio_ctx, strategy_cfg=strategy_cfg)
                if err:
                    item["kline_warning"] = err
                if q:
                    item["quote"]["is_today"] = bool(q.get("is_today"))
                    item["quote"]["stale"] = not bool(q.get("is_today"))
                if quote_error and not q:
                    item["quote_error"] = quote_error
                items.append(item)
        return position_analysis.summarize_portfolio(view, items, mode, phase, market=market, generated_at=datetime.now().isoformat(timespec="seconds"))
    finally:
        service.close()


def _validate_code(value: Any) -> str:
    code = str(value or "").strip()
    if not re.match(r"^\d{6}$", code):
        raise ValueError(f"股票代码必须是 6 位数字，收到: {value!r}")
    return code


def _validate_price(value: Any, label: str) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label}必须是数字")
    if not (n > 0) or n > 1e6:
        raise ValueError(f"{label}必须大于 0")
    return n


def _manual_position_view(st: dict[str, Any]) -> dict[str, Any]:
    """把 paper_positions 里的一条 manual 持仓整理成前端/工具用的扁平结构。"""
    shares = int(st.get("remaining_shares") or 0)
    avg_cost = float(st.get("avg_cost") or 0.0)
    last = float(st.get("last_price") or avg_cost or 0.0)
    mv = last * shares
    cost = avg_cost * shares
    targets = st.get("targets") or []
    return {
        "plan_id": st.get("plan_id"), "code": st.get("code"), "name": st.get("name"), "status": st.get("status"), "manual": True,
        "shares": shares, "avg_cost": round(avg_cost, 4), "last_price": round(last, 3), "cost_value": round(cost, 2), "market_value": round(mv, 2),
        "pnl": round(mv - cost, 2), "pnl_pct": round((last / avg_cost - 1.0) * 100.0, 2) if avg_cost > 0 else 0.0,
        "stop_loss_price": st.get("stop_loss_price"), "take_profit_price": targets[0].get("price") if targets else None,
        "peak_close": st.get("peak_close"), "opened_date": st.get("opened_date") or st.get("trade_date"), "realized_pnl": st.get("realized_pnl") or 0.0,
        "notes": st.get("notes") or [], "allocated_pct": st.get("allocated_pct") or 0.0,
    }


def _manual_positions(service) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for st in service.storage.get_positions():
        if st.get("manual") and st.get("status") == "holding":
            out.append(_manual_position_view(st))
    return out


def action_manual_add(payload: dict[str, Any]) -> dict[str, Any]:
    """手动添加/加仓一条模拟持仓（与桌面端同一 PaperTrader.add_manual_position）。"""
    payload = payload or {}
    code = _validate_code(payload.get("code"))
    shares = int(payload.get("shares") or 0)
    cost = _validate_price(payload.get("cost_price"), "成本价")
    stop = payload.get("stop_loss")
    take = payload.get("take_profit")
    stop_val = _validate_price(stop, "止损价") if stop not in (None, "") else None
    take_val = _validate_price(take, "止盈价") if take not in (None, "") else None
    name = str(payload.get("name") or "").strip()
    service = _service()
    try:
        if not name:
            # 名称留空时用本地快照/行情补全（失败不影响写入）
            try:
                snap = service.fetcher.fetch_market_snapshot(use_cache=True)
                hit = snap[snap["code"].astype(str).str.zfill(6) == code]
                if len(hit):
                    name = str(hit.iloc[0].get("name") or "").strip()
            except Exception:  # noqa: BLE001
                name = ""
        if not name:
            try:
                q = service.tracker.fetch_latest_quote([code], use_cache=False).get(code) or {}
                name = str(q.get("name") or "")
            except Exception:  # noqa: BLE001
                name = ""
        state = service.tracker.add_manual_position(code, name or code, shares, cost, stop_loss=stop_val, take_profit=take_val, note=str(payload.get("note") or ""))
        return {"ok": True, "position": _manual_position_view(state), "manual_positions": _manual_positions(service)}
    finally:
        service.close()


def action_manual_remove(payload: dict[str, Any]) -> dict[str, Any]:
    """删除一条手动录入的模拟持仓（仅 manual=True；按最新价退回模拟现金）。"""
    payload = payload or {}
    plan_id = str(payload.get("plan_id") or "").strip()
    if not plan_id:
        raise ValueError("缺少 plan_id")
    service = _service()
    try:
        ok = service.tracker.trader.remove_manual_position(plan_id)
        if not ok:
            raise ValueError("未找到该手动持仓（只能删除手动录入的持仓）")
        return {"ok": True, "removed": plan_id, "manual_positions": _manual_positions(service)}
    finally:
        service.close()


def action_search(payload: dict[str, Any]) -> dict[str, Any]:
    """按代码/名称搜索 A 股：直接读本地全市场快照缓存文件（毫秒级，不触发外网刷新）；
    快照缺失时退回腾讯实时行情（仅限 6 位代码）。"""
    payload = payload or {}
    query = str(payload.get("query") or "").strip()
    if not query:
        return {"items": []}
    root = _project_root()
    config_path = os.environ.get("ASHARE_PLANNER_CONFIG")
    from ashare_planner.config import load_config

    cfg = load_config(config_path) if config_path else load_config(root / "config.yaml")
    cache_dir = Path((cfg.get("paths", {}) or {}).get("cache_dir") or "data/cache")
    if not cache_dir.is_absolute():
        cache_dir = root / cache_dir
    rows: list[dict[str, Any]] = []
    snap_file = cache_dir / "market_snapshot.json"
    try:
        raw = json.loads(snap_file.read_text(encoding="utf-8"))
        rows = raw.get("rows") if isinstance(raw, dict) else raw
        if not isinstance(rows, list):
            rows = []
    except Exception:  # noqa: BLE001
        rows = []
    q = query.upper()
    items: list[dict[str, Any]] = []
    for r in rows:
        code = str(r.get("code") or "").zfill(6)
        name = str(r.get("name") or "")
        if q in code or q in name.upper():
            items.append({
                "code": code, "name": name, "price": float(r.get("price") or 0.0), "change_pct": r.get("change_pct"),
                "amount": r.get("amount"), "turnover_rate": r.get("turnover_rate"), "source": "snapshot",
            })
            if len(items) >= 12:
                break
    if not items and re.match(r"^\d{6}$", query):
        service = _service()
        try:
            try:
                one = service.tracker.fetch_latest_quote([query], use_cache=False).get(query)
                if one:
                    items.append({"code": query, "name": one.get("name") or query, "price": one.get("price"), "change_pct": one.get("change_pct"), "source": one.get("source") or "quote"})
            except Exception:  # noqa: BLE001
                pass
        finally:
            service.close()
    return {"items": items, "query": query}


def action_quote(payload: dict[str, Any]) -> dict[str, Any]:
    """实时行情（腾讯主源，新浪兜底）+ 日K指标，供手动录入表单自动带出名称/现价。"""
    payload = payload or {}
    code = _validate_code(payload.get("code"))
    service = _service()
    try:
        out: dict[str, Any] = {"code": code, "ok": False}
        try:
            q = service.tracker.fetch_latest_quote([code], use_cache=False).get(code)
            if q:
                out.update({"ok": True, "name": q.get("name"), "price": q.get("price"), "change_pct": q.get("change_pct"), "source": q.get("source")})
        except Exception as exc:  # noqa: BLE001
            out["quote_error"] = str(exc)[:120]
        try:
            bars = service.fetcher.fetch_daily_bars(code, count=80, use_cache=True)
            if bars is not None and len(bars) >= 20:
                from ashare_planner.screener.v2_analysis import compute_v2_frame

                df = compute_v2_frame(bars)
                row = df.iloc[-1]
                out["indicators"] = {
                    "close": float(row["close"]), "ma5": round(float(row["ma5"]), 3) if pd.notna(row["ma5"]) else None,
                    "ma10": round(float(row["ma10"]), 3) if pd.notna(row["ma10"]) else None,
                    "ma20": round(float(row["ma20"]), 3) if pd.notna(row["ma20"]) else None,
                    "ma60": round(float(row["ma60"]), 3) if pd.notna(row["ma60"]) else None,
                    "atr": round(float(row["atr"]), 3) if pd.notna(row["atr"]) else None,
                    "atr_pct": round(float(row["atr"]) / float(row["close"]) * 100.0, 2) if pd.notna(row["atr"]) and row["close"] else None,
                    "high_20": round(float(row["high_20"]), 2), "low_20": round(float(row["low_20"]), 2),
                    "ret20": round(float(row["ret20"]), 2) if pd.notna(row["ret20"]) else None,
                    "kline_date": str(row["date"])[:10] if "date" in df.columns else "",
                }
        except Exception as exc:  # noqa: BLE001
            out["indicator_error"] = str(exc)[:120]
        return out
    finally:
        service.close()


def action_dashboard(payload: dict[str, Any]) -> dict[str, Any]:
    """聚合首页：最新选股运行、大盘环境、模拟账户、活跃计划、数据源健康。"""
    service = _service()
    try:
        conn = _db_conn(service)
        runs = [dict(r) for r in conn.execute("SELECT run_date, created_at, strategy, stats_json, regime_json, candidate_count, actionable_count, batch_id FROM screen_runs ORDER BY run_date DESC, created_at DESC").fetchall()]
        for r in runs:
            r["stats"] = _load_json(r.pop("stats_json"), {})
            r["regime"] = _load_json(r.pop("regime_json"), {})
        # 以“最新生成批次”而非仅按交易日选择：同日重复选股时旧批次及其计划必须被隔离。
        latest = max(runs, key=lambda r: (str(r.get("created_at") or ""), str(r.get("run_date") or ""), str(r.get("batch_id") or ""))) if runs else None
        latest_run_date = (latest or {}).get("run_date")
        latest_batch_id = (latest or {}).get("batch_id")
        status = service.show_status()
        # V2.0 跨日计划隔离：先按「过期未触发 → expired」把旧计划落库（holding 保留，历史持仓在持仓区展示）
        try:
            _expire_stale_plans(service, latest_run_date, latest_batch_id)
        except Exception:  # noqa: BLE001
            pass
        # 仪表盘只展示「最新交易日」生成的选股计划；历史未触发的旧计划已标记 expired，不再混入今日选股
        if latest_run_date and latest_batch_id:
            _all_plan_rows = [dict(r) for r in conn.execute("SELECT plan_id, run_date, batch_id, status, actionable, allocated_pct, created_at, plan_json FROM trade_plans WHERE run_date=? AND batch_id=? ORDER BY allocated_pct DESC, code", (latest_run_date, latest_batch_id)).fetchall()]
        elif latest_run_date:
            _all_plan_rows = [dict(r) for r in conn.execute("SELECT plan_id, run_date, batch_id, status, actionable, allocated_pct, created_at, plan_json FROM trade_plans WHERE run_date=? ORDER BY allocated_pct DESC, code", (latest_run_date,)).fetchall()]
        else:
            _all_plan_rows = []
        plans = [_plan_row(r, today=latest_run_date) for r in _all_plan_rows]
        plans.sort(key=lambda p: (0 if p.get("actionable") else 1, -(p.get("allocated_position_pct") or 0.0), -(p.get("score") or 0.0), p.get("code") or ""))
        # 今日无计划但历史仍有持仓中（holding）计划：单独给出持仓计划供持仓区展示（不进入今日选股列表）
        if latest_batch_id:
            held_rows = [dict(r) for r in conn.execute("SELECT plan_id, run_date, batch_id, status, actionable, allocated_pct, created_at, plan_json FROM trade_plans WHERE status='holding' AND (run_date<>? OR batch_id IS NULL OR batch_id<>?) ORDER BY run_date DESC, code", (latest_run_date, latest_batch_id)).fetchall()]
        else:
            held_rows = [dict(r) for r in conn.execute("SELECT plan_id, run_date, batch_id, status, actionable, allocated_pct, created_at, plan_json FROM trade_plans WHERE status='holding' AND (? IS NULL OR run_date<>?) ORDER BY run_date DESC, code", (latest_run_date, latest_run_date)).fetchall()]
        held_plans = [_plan_row(r, today=latest_run_date) for r in held_rows]
        expired_count = int(conn.execute("SELECT count(*) FROM trade_plans WHERE status='expired'").fetchone()[0])
        positions = []
        for r in conn.execute("SELECT plan_id, code, name, status, state_json, updated_at FROM paper_positions ORDER BY plan_id").fetchall():
            r = dict(r)
            st = _load_json(r.get("state_json"), {})
            positions.append({
                "plan_id": r.get("plan_id"), "code": r.get("code"), "name": r.get("name"), "status": r.get("status"),
                "avg_cost": st.get("avg_cost"), "remaining_shares": st.get("remaining_shares"),
                "original_shares": st.get("original_shares"), "stop_loss_price": st.get("stop_loss_price"),
                "entry_trigger_price": st.get("entry_trigger_price"), "ma20": st.get("ma20"),
                "updated_at": r.get("updated_at"), "state": st,
            })
        events = []
        for r in conn.execute("SELECT event_date, plan_id, code, name, event_type, price, shares, amount, pnl, message, created_at FROM plan_events ORDER BY event_date DESC, id DESC LIMIT 100").fetchall():
            events.append(dict(r))
        reports = sorted(p.name for p in (service._export_dir("reports")).glob("daily_*.md"))
        backtest_path = service._export_dir("backtest") / "backtest_latest.json"
        backtest = None
        if backtest_path.exists():
            try:
                bt = json.loads(backtest_path.read_text(encoding="utf-8"))
                rep = bt.get("report") or {}
                strategies: dict[str, Any] = {}
                for key, strat in (rep.get("strategies") or {}).items():
                    if not isinstance(strat, dict):
                        continue
                    strategies[key] = {
                        "label": strat.get("label"),
                        "signal_count": strat.get("signal_count"),
                        "metrics": strat.get("metrics") or {},
                        "equity_curve": [{"date": p.get("date"), "equity": p.get("equity"), "cash": p.get("cash"), "market_value": p.get("market_value"), "positions": p.get("positions")} for p in strat.get("equity_curve") or []],
                        "forward": strat.get("forward") or {},
                        "score_buckets": strat.get("score_buckets") or {},
                    }
                folds = []
                for fold in (bt.get("walk_forward") or {}).get("folds") or []:
                    folds.append({
                        "fold": fold.get("fold"), "start": fold.get("start"), "end": fold.get("end"),
                        "trading_days": fold.get("trading_days"),
                        "strategies": {k: {"label": (v or {}).get("label"), "metrics": (v or {}).get("metrics") or {},
                                           "sufficient": (v or {}).get("sufficient")} for k, v in (fold.get("strategies") or {}).items()},
                    })
                ho = bt.get("holdout") or None
                holdout = None
                if ho and ho.get("strategies"):
                    holdout = {
                        "split": ho.get("split"), "dev": ho.get("dev") or {}, "holdout": ho.get("holdout") or {},
                        "warmup_days": ho.get("warmup_days"),
                        "strategies": {k: {"label": (v or {}).get("label"), "metrics": (v or {}).get("metrics") or {},
                                           "sufficient": (v or {}).get("sufficient")} for k, v in (ho.get("strategies") or {}).items()},
                    }
                backtest = {"created_at": rep.get("created_at"), "universe": rep.get("universe"), "max_hold_days": rep.get("max_hold_days"), "strategies": strategies, "notes": rep.get("notes"), "folds": folds, "holdout": holdout}
            except Exception:  # noqa: BLE001
                backtest = None
        cfg = service.config
        real_portfolio = _real_portfolio_view()
        my_positions = _real_positions_for_ui(real_portfolio)
        manual_positions = _manual_positions(service)
        market_status = _market_status(service, latest, cfg)
        for p in plans:
            p["reason_tags"] = _reason_tags(p.get("reasons") or [], p.get("metrics") or {})
        for p in held_plans:
            p["reason_tags"] = _reason_tags(p.get("reasons") or [], p.get("metrics") or {})
        # V2.0 实时风控联动：当日市场禁止新开仓 / 建议总仓位 ≤ 0 时，所有「今日新计划」在展示层强制风控锁定
        market_status = _market_status(service, latest, cfg)
        risk_locked = (not bool(market_status.get("allow_new_positions", False))) or float(market_status.get("max_total_position_pct") or 0.0) <= 0.0
        blocked_reason = ""
        if risk_locked:
            blocked_parts = [str(x) for x in (market_status.get("block_reasons") or []) if x]
            if not bool(market_status.get("allow_new_positions", False)):
                blocked_parts.insert(0, "当前大盘禁止新开仓")
            if float(market_status.get("max_total_position_pct") or 0.0) <= 0.0:
                blocked_parts.append("当前建议总仓位为0%")
            blocked_reason = "实时风控锁定：" + "；".join(dict.fromkeys(blocked_parts))
            for p in plans:
                if p.get("status") in ("watching", "active") or (p.get("status") not in ("holding", "closed")):
                    p["actionable"] = False
                    p["allocated_position_pct"] = 0.0
                    p["risk_locked"] = True
                    p["blocked_reason"] = blocked_reason
        for p in plans + held_plans:
            p["risk_locked"] = bool(p.get("risk_locked") or (risk_locked and p.get("status") not in ("holding", "closed")))
        # 空仓期复盘回退：把最新批次的研究用观察候选映射为只读计划卡（永不生成交易计划）
        watchlist_plans: list[dict[str, Any]] = []
        if latest_run_date:
            try:
                candidate_rows = service.storage.get_candidates(latest_run_date)
            except Exception:  # noqa: BLE001
                candidate_rows = []
            for row in candidate_rows:
                if not (row.get("metrics") or {}).get("watch_only"):
                    continue
                w = _watchlist_plan_row(
                    row, run_date=latest_run_date, batch_id=latest_batch_id,
                    created_at=(latest or {}).get("created_at"), cfg=cfg,
                    market_blocked=risk_locked, market_blocked_reason=blocked_reason,
                )
                w["reason_tags"] = _reason_tags(w.get("reasons") or [], w.get("metrics") or {})
                watchlist_plans.append(w)
        executable_plan_count = sum(1 for p in plans if p.get("actionable") and not p.get("risk_locked"))
        watchlist_fallback = bool(executable_plan_count == 0 and watchlist_plans)
        if (payload or {}).get("compact"):
            # 给 Agent 工具用的精简版：去掉大体积曲线与明细，只保留摘要。
            compact_backtest = None
            if backtest:
                compact_backtest = {
                    "created_at": backtest.get("created_at"), "universe": backtest.get("universe"), "max_hold_days": backtest.get("max_hold_days"),
                    "notes": backtest.get("notes"),
                    "strategies": {k: {"label": v.get("label"), "signal_count": v.get("signal_count"), "metrics": v.get("metrics")} for k, v in (backtest.get("strategies") or {}).items()},
                    "folds": [{"fold": f.get("fold"), "start": f.get("start"), "end": f.get("end"),
                               "sufficient": {k: bool((v or {}).get("sufficient")) for k, v in (f.get("strategies") or {}).items()},
                               "returns_pct": {k: (v.get("metrics") or {}).get("total_return_pct") for k, v in (f.get("strategies") or {}).items()}} for f in backtest.get("folds") or []],
                    "holdout": ({"start": (backtest.get("holdout") or {}).get("holdout", {}).get("start"),
                                 "end": (backtest.get("holdout") or {}).get("holdout", {}).get("end"),
                                 "returns_pct": {k: (v.get("metrics") or {}).get("total_return_pct") for k, v in ((backtest.get("holdout") or {}).get("strategies") or {}).items()},
                                 "sufficient": {k: bool((v or {}).get("sufficient")) for k, v in ((backtest.get("holdout") or {}).get("strategies") or {}).items()}}
                                if backtest.get("holdout") else None),
                }
            def _compact_plan(p: dict[str, Any]) -> dict[str, Any]:
                return {k: p.get(k) for k in (
                    "plan_id", "code", "name", "run_date", "batch_id", "status", "actionable", "score",
                    "allocated_position_pct", "current_price", "entry_trigger_price", "stop_loss_price",
                    "risk_reward_ratio", "market_regime", "risk_locked", "blocked_reason", "change_pct",
                    "watch_only", "entry_mode", "entry_mode_label", "entry_range_low", "entry_range_high",
                )} | {"take_profit_prices": [t.get("price") for t in p.get("take_profit_targets") or []]}
            compact_plans = [_compact_plan(p) for p in plans]
            compact_watchlist = [_compact_plan(p) for p in watchlist_plans]
            compact_positions = [{k: p.get(k) for k in ("plan_id", "code", "name", "status", "avg_cost", "remaining_shares", "stop_loss_price", "entry_trigger_price", "updated_at")} for p in positions]
            compact_latest = None
            if latest:
                stats = latest.get("stats") or {}
                compact_latest = {k: latest.get(k) for k in ("run_date", "created_at", "strategy", "candidate_count", "actionable_count", "regime", "batch_id")}
                compact_latest["stats"] = {k: stats.get(k) for k in ("strategy", "started_at", "finished_at", "snapshot_total", "snapshot_source", "snapshot_stale", "market", "mainline_industries", "watchlist_industries", "after_universe", "in_mainline_industries", "after_hard_filters", "after_kline", "v2_qualified", "candidates", "watchlist_count", "actionable_pool", "actionable_count") if k in stats}
                compact_latest["stats"]["industry_top"] = (stats.get("industry_top") or [])[:10]
                compact_latest["stats"]["regime"] = None
            return {
                "generated_at": datetime.now().isoformat(timespec="seconds"),
                "latest_run": compact_latest,
                "runs": [{k: r.get(k) for k in ("run_date", "created_at", "strategy", "candidate_count", "actionable_count", "batch_id")} for r in runs],
                "account": status["stats"],
                "market_status": market_status,
                "latest_run_date": latest_run_date,
                "latest_batch_id": latest_batch_id,
                "executable_plan_count": executable_plan_count,
                "watchlist_fallback": watchlist_fallback,
                "watchlist_plans": compact_watchlist,
                "risk_locked": bool(risk_locked),
                "expired_plans": expired_count,
                "my_positions": [{k: p.get(k) for k in ("code", "name", "price", "quantity", "last_price", "pnl", "pnl_pct")} for p in my_positions],
                "real_portfolio": real_portfolio,
                "manual_positions": manual_positions,
                "plans": compact_plans,
                "positions": compact_positions,
                "reports": reports,
                "backtest": compact_backtest,
                "config": {
                    "active_strategy": cfg.get("screener", {}).get("active_strategy"),
                    "quote_priority": cfg.get("data_sources", {}).get("quote_priority"),
                    "history_priority": cfg.get("data_sources", {}).get("history_priority"),
                    "eastmoney_enabled": cfg.get("data_sources", {}).get("eastmoney", {}).get("enabled"),
                    "universe": cfg.get("universe"),
                    "trade_planner": {k: cfg.get("trade_planner", {}).get(k) for k in ("total_capital", "max_position_pct", "max_total_position_pct", "max_holdings", "max_new_positions_per_day", "min_cash_reserve_pct", "max_sector_concentration_pct", "risk_per_trade_pct", "portfolio_max_loss_pct")} | (cfg.get("trade_planner", {}).get("risk_limits") or {}),
                },
                "db_path": str(service.storage.db_path),
                "root": str(service.root),
                "generated_at": datetime.now().isoformat(timespec="seconds"),
            }
        return {
            "runs": runs,
            "latest_run": latest,
            "latest_run_date": latest_run_date,
            "latest_batch_id": latest_batch_id,
            "executable_plan_count": executable_plan_count,
            "watchlist_fallback": watchlist_fallback,
            "watchlist_plans": watchlist_plans,
            "risk_locked": bool(risk_locked),
            "expired_plans": expired_count,
            "held_plans": held_plans,
            "account": status["stats"],
            "plans": plans,
            "positions": positions,
            "manual_positions": manual_positions,
            "my_positions": my_positions,
            "real_portfolio": real_portfolio,
            "market_status": market_status,
            "events": events,
            "trades": status["trades"],
            "equity_curve": status["equity_curve"],
            "reports": reports,
            "backtest": backtest,
            "config": {
                "active_strategy": cfg.get("screener", {}).get("active_strategy"),
                "quote_priority": cfg.get("data_sources", {}).get("quote_priority"),
                "history_priority": cfg.get("data_sources", {}).get("history_priority"),
                "eastmoney_enabled": cfg.get("data_sources", {}).get("eastmoney", {}).get("enabled"),
                "universe": cfg.get("universe"),
                "trade_planner": {k: cfg.get("trade_planner", {}).get(k) for k in ("total_capital", "max_position_pct", "max_total_position_pct", "max_holdings", "max_new_positions_per_day", "min_cash_reserve_pct", "max_sector_concentration_pct", "risk_per_trade_pct", "portfolio_max_loss_pct")} | (cfg.get("trade_planner", {}).get("risk_limits") or {}),
            },
            "db_path": str(service.storage.db_path),
            "root": str(service.root),
            "generated_at": datetime.now().isoformat(timespec="seconds"),
        }
    finally:
        service.close()


def action_run_detail(payload: dict[str, Any]) -> dict[str, Any]:
    """某次选股运行的明细：候选、计划、观察名单、市场环境与筛选漏斗。"""
    run_date = (payload or {}).get("run_date")
    service = _service()
    try:
        conn = _db_conn(service)
        if run_date:
            row = conn.execute("SELECT * FROM screen_runs WHERE run_date=?", (run_date,)).fetchone()
        else:
            row = conn.execute("SELECT * FROM screen_runs ORDER BY run_date DESC LIMIT 1").fetchone()
        if row is None:
            return {"found": False, "run_date": run_date, "candidates": [], "plans": [], "watchlist": []}
        run = dict(row)
        run["stats"] = _load_json(run.pop("stats_json"), {})  # noqa: E501
        run["regime"] = _load_json(run.pop("regime_json"), {})
        cands = [_candidate_row(dict(r)) for r in conn.execute("SELECT * FROM candidates WHERE run_date=? ORDER BY rank", (run["run_date"],)).fetchall()]
        for c in cands:
            c["reason_tags"] = _reason_tags(c.get("reasons") or [], c.get("metrics") or {})
        watchlist = [c for c in cands if (c.get("metrics") or {}).get("watch_only")]
        executable = [c for c in cands if not (c.get("metrics") or {}).get("watch_only")]
        if run.get("batch_id"):
            plan_rows = [dict(r) for r in conn.execute("SELECT plan_id, run_date, batch_id, status, actionable, allocated_pct, created_at, plan_json FROM trade_plans WHERE run_date=? AND batch_id=? ORDER BY allocated_pct DESC, code", (run["run_date"], run["batch_id"])).fetchall()]
        else:
            plan_rows = [dict(r) for r in conn.execute("SELECT plan_id, run_date, batch_id, status, actionable, allocated_pct, created_at, plan_json FROM trade_plans WHERE run_date=? ORDER BY allocated_pct DESC, code", (run["run_date"],)).fetchall()]
        plans = [_plan_row(r) for r in plan_rows]
        return {"found": True, "run": run, "run_date": run["run_date"], "candidates": executable, "watchlist": watchlist, "all_candidates": cands, "plans": plans}
    finally:
        service.close()


def action_regime(payload: dict[str, Any]) -> dict[str, Any]:
    """实时市场环境与行业强度榜（等同 main.py --action regime）。"""
    service = _service()
    try:
        from ashare_planner.screener.market_context import MarketContext

        cfg = service.config
        ctx = MarketContext(cfg, service.fetcher, logger=service.logger, use_cache=True)
        snap = service.fetcher.fetch_market_snapshot(use_cache=True)
        market = ctx.load_market(snapshot=snap)
        inds = ctx.load_industries()
        rows = []
        for r in inds:
            st = ctx.sector_status(r["name"])
            rows.append({
                "code": r.get("code"), "name": r.get("name"), "strength_rank": r.get("strength_rank"), "strength_score": r.get("strength_score"),
                "zdf": r.get("zdf"), "zdf_d5": r.get("zdf_d5"), "zdf_d20": r.get("zdf_d20"), "zdf_d60": r.get("zdf_d60"),
                "rs_5d": r.get("rs_5d"), "rs_20d": r.get("rs_20d"), "rs_60d": r.get("rs_60d"),
                "main_net_inflow": r.get("main_net_inflow"), "main_net_inflow_5d": r.get("main_net_inflow_5d"),
                "up_count": r.get("up_count"), "stock_count": r.get("stock_count"), "up_ratio": r.get("up_ratio"),
                "leader_name": r.get("leader_name"), "leader_change_pct": r.get("leader_change_pct"),
                "is_mainline": bool(st.get("is_mainline")), "reasons": st.get("reasons") or [],
            })
        mainline = [r["name"] for r in rows if r["is_mainline"]]
        return {"market": market, "industries": rows, "mainline_industries": mainline, "generated_at": datetime.now().isoformat(timespec="seconds")}
    finally:
        service.close()


def action_status(payload: dict[str, Any]) -> dict[str, Any]:
    service = _service()
    try:
        return service.show_status()
    finally:
        service.close()


def action_screen(payload: dict[str, Any]) -> dict[str, Any]:
    """执行一次真实的选股（会联网、较慢，约 1-3 分钟）。"""
    payload = payload or {}
    trade_date = _validate_date(payload.get("date"))
    service = _service()
    try:
        result = service.run_daily_screen(trade_date=trade_date, use_cache=not payload.get("no_cache", False), attach_sector=not payload.get("no_sector", False))
        # result["candidates"] 同时包含可执行池与研究用观察名单；这里拆开返回，避免计数重复。
        all_records = result.get("candidates") or []
        executable = [c for c in all_records if not (c.get("metrics") or {}).get("watch_only")]
        watchlist = [c for c in all_records if (c.get("metrics") or {}).get("watch_only")]
        # 结果已落库；这里返回摘要，避免把巨量明细塞进子进程 stdout。
        return {
            "trade_date": result["trade_date"], "regime": result["regime"], "stats": result["stats"],
            "candidates": [_candidate_row({"run_date": result["trade_date"], **c}) for c in executable],
            "plans": [_plan_row({"plan_id": p.get("plan_id"), "run_date": result["trade_date"], "status": p.get("saved_status") or p.get("status"), "plan_json": p, "created_at": p.get("created_at")}) for p in result.get("plans") or []],
            "watchlist": [_candidate_row({"run_date": result["trade_date"], **c}) for c in watchlist],
            "report_path": result.get("report_path"),
        }
    finally:
        service.close()


def action_track(payload: dict[str, Any]) -> dict[str, Any]:
    """盘后追踪复盘（拉取最新价、触发提醒、写报告）。"""
    payload = payload or {}
    trade_date = _validate_date(payload.get("date"))
    service = _service()
    try:
        report = service.run_after_close_track(trade_date=trade_date, use_cache=not payload.get("no_cache", False), print_console=False)
        return {"report": report, "report_path": report.get("report_path")}
    finally:
        service.close()


def action_test(payload: dict[str, Any]) -> dict[str, Any]:
    service = _service()
    try:
        return {"results": service.test_data_sources()}
    finally:
        service.close()


def action_report(payload: dict[str, Any]) -> dict[str, Any]:
    """读取已生成的报告文本（只允许 reports / alerts / backtest 目录下的 md/json/csv）。"""
    payload = payload or {}
    service = _service()
    try:
        name = str(payload.get("name") or "")
        kind = str(payload.get("kind") or "reports")
        if kind not in ("reports", "alerts", "backtest", "source"):
            raise ValueError("非法的报告类型")
        base = service._export_dir(kind).resolve()
        target = (base / name).resolve()
        if base not in target.parents:
            raise ValueError("非法的报告路径")
        if target.suffix.lower() not in (".md", ".json", ".csv", ".txt", ".py") or not target.is_file():
            raise FileNotFoundError(name)
        return {"name": name, "kind": kind, "content": target.read_text(encoding="utf-8", errors="replace")}
    finally:
        service.close()


def _r(v: Any, digits: int = 2) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(n) or math.isinf(n):
        return None
    return round(n, digits)


def _advice_levels(price: float, ind: dict[str, Any]) -> dict[str, Any]:
    """结构价位：建仓(试仓)/加仓档/减仓压力/清仓止损。全部来自日K指标，缺失时退回比例兜底并标注 basis。"""
    ma5, ma10, ma20, ma60 = (ind.get(k) for k in ("ma5", "ma10", "ma20", "ma60"))
    atr = ind.get("atr")
    high20, low20 = ind.get("high_20"), ind.get("low_20")
    supports = [("MA5", ma5), ("MA10", ma10), ("MA20", ma20), ("MA60", ma60)]
    below = sorted([(n, v) for n, v in supports if v and v < price * 0.998], key=lambda x: -x[1])
    if below:
        trial, trial_anchor = below[0][1], below[0][0]
    elif low20 and low20 < price:
        trial, trial_anchor = low20, "20日平台下沿"
    else:
        trial, trial_anchor = price * 0.96, "现价×0.96（无均线支撑）"
    deeper = [(n, v) for n, v in below if v < trial * 0.998]
    if deeper:
        add1, add1_anchor = deeper[0][1], deeper[0][0]
    elif atr:
        add1, add1_anchor = trial - atr * 0.8, "试仓价 − 0.8×ATR"
    else:
        add1, add1_anchor = trial * 0.97, "试仓价×0.97"
    add2 = deeper[1][1] if len(deeper) > 1 else None
    if high20 and high20 > price * 1.002:
        reduce, reduce_anchor = high20, "20日平台高点"
    elif atr:
        reduce, reduce_anchor = price + atr * 1.5, "现价 + 1.5×ATR"
    else:
        reduce, reduce_anchor = price * 1.08, "现价×1.08"
    # 结构止损：平台下沿与 2×ATR 取较紧者；宽不超过 14%，窄不低于 4%
    candidates = []
    if low20:
        candidates.append(("20日平台下沿", low20 * 0.99))
    if atr:
        candidates.append(("现价 − 2×ATR", price - 2 * atr))
    if candidates:
        stop_anchor, stop = max(candidates, key=lambda x: x[1])
        if stop > price * 0.96:
            stop, stop_anchor = price * 0.96, stop_anchor + "（钳制到 −4%）"
        if stop < price * 0.86:
            stop, stop_anchor = price * 0.86, stop_anchor + "（钳制到 −14%）"
    else:
        stop, stop_anchor = price * 0.93, "现价×0.93（数据不足）"
    return {
        "trial": _r(trial), "trial_anchor": trial_anchor,
        "add1": _r(add1), "add1_anchor": add1_anchor,
        "add2": _r(add2) if add2 is not None else None,
        "reduce": _r(reduce), "reduce_anchor": reduce_anchor,
        "stop": _r(stop), "stop_anchor": stop_anchor,
    }


def action_advice(payload: dict[str, Any]) -> dict[str, Any]:
    """给一只持仓（手动模拟持仓 / 计划持仓 / 真实台账持仓）或候选股生成可执行建议：
    建仓 / 加仓 / 做T / 减仓 / 清仓 / 持有观察 —— 规则化、带证据。
    payload: {code, cost?, shares?, stop?, plan_id?, kind?}；cost/shares 缺省时按 kind 从库里取。
    """
    payload = payload or {}
    code = _validate_code(payload.get("code"))
    service = _service()
    try:
        # 1) 定位持仓：优先 plan_id 精确匹配；否则按 code 从 manual/paper/ledger 里找
        pos: dict[str, Any] | None = None
        kind = str(payload.get("kind") or "")
        manual = _manual_positions(service)
        paper = service.storage.get_positions("holding")
        ledger = _real_positions_for_ui(_real_portfolio_view())
        if payload.get("plan_id"):
            for p in manual:
                if p["plan_id"] == payload["plan_id"]:
                    pos = p; kind = "manual"; break
            if pos is None:
                for st in paper:
                    if st.get("plan_id") == payload["plan_id"]:
                        pos = {"code": st["code"], "name": st.get("name"), "avg_cost": st.get("avg_cost"), "shares": st.get("remaining_shares"), "stop_loss_price": st.get("stop_loss_price"), "plan_id": st.get("plan_id"), "manual": bool(st.get("manual")), "kind": "paper"}
                        kind = "manual" if st.get("manual") else "paper"
                        break
        if pos is None and kind != "candidate":
            if kind == "ledger" or (not kind and any(l["code"] == code for l in ledger)):
                for l in ledger:
                    if l["code"] == code:
                        pos = {"code": l["code"], "name": l["name"], "avg_cost": l["price"], "shares": l["quantity"], "stop_loss_price": l.get("stop_loss"), "plan_id": l.get("id"), "manual": False, "kind": "ledger"}
                        kind = "ledger"; break
            if pos is None and kind in ("", "manual"):
                for p in manual:
                    if p["code"] == code:
                        pos = p; kind = "manual"; break
            if pos is None and kind in ("", "paper"):
                for st in paper:
                    if st.get("code") == code and not st.get("manual"):
                        pos = {"code": st["code"], "name": st.get("name"), "avg_cost": st.get("avg_cost"), "shares": st.get("remaining_shares"), "stop_loss_price": st.get("stop_loss_price"), "plan_id": st.get("plan_id"), "manual": False, "kind": "paper"}
                        kind = "paper"; break
        # 2) 行情 + 日K指标
        quote: dict[str, Any] = {}
        try:
            quote = service.tracker.fetch_latest_quote([code], use_cache=False).get(code) or {}
        except Exception:  # noqa: BLE001
            quote = {}
        ind: dict[str, Any] = {}
        kline_warning = None
        try:
            bars = service.fetcher.fetch_daily_bars(code, count=120, use_cache=True)
            if bars is not None and len(bars) >= 20:
                from ashare_planner.screener.v2_analysis import compute_v2_frame

                df = compute_v2_frame(bars)
                row = df.iloc[-1]
                ind = {
                    "close": float(row["close"]), "ma5": _r(row["ma5"], 3), "ma10": _r(row["ma10"], 3), "ma20": _r(row["ma20"], 3), "ma60": _r(row["ma60"], 3),
                    "atr": _r(row["atr"], 3), "atr_pct": _r(float(row["atr"]) / float(row["close"]) * 100.0, 2) if pd.notna(row["atr"]) and row["close"] else None,
                    "high_5": _r(row.get("high_5")), "high_10": _r(row.get("high_10")),
                    "high_20": _r(row["high_20"]), "low_20": _r(row["low_20"]), "high_60": _r(row["high_60"]),
                    "ret20": _r(row["ret20"]), "ret5": _r(row["ret5"]), "volume_ratio": _r(row["volume_ratio_20"]),
                    "kline_date": str(row["date"])[:10] if "date" in df.columns else "",
                    "above_ma20": bool(row["close"] > row["ma20"]) if pd.notna(row["ma20"]) else None,
                    "ma_aligned": bool(row["ma5"] >= row["ma10"] >= row["ma20"]) if all(pd.notna(row[k]) for k in ("ma5", "ma10", "ma20")) else None,
                }
                # 近 5 日平均振幅（做 T 依据）
                recent = df.tail(5)
                amps = [((float(r["high"]) - float(r["low"])) / float(r["close"]) * 100.0) for _, r in recent.iterrows() if float(r["close"]) > 0 and float(r["high"]) >= float(r["low"])]
                ind["swing_pct"] = _r(sum(amps) / len(amps), 2) if amps else None
            else:
                kline_warning = "日K数据不足（<20 根），指标与建议可能不准确"
        except Exception as exc:  # noqa: BLE001
            kline_warning = f"日K获取失败：{str(exc)[:100]}"
        price = _r(quote.get("price")) or ind.get("close") or (pos or {}).get("avg_cost") or 0.0
        change_pct = _r(quote.get("change_pct"))
        levels = _advice_levels(price, ind) if price > 0 else {}
        # 3) 决策
        cost = _r(payload.get("cost")) if payload.get("cost") not in (None, "") else (_r((pos or {}).get("avg_cost")) or None)
        shares = int(payload.get("shares")) if payload.get("shares") not in (None, "") else int((pos or {}).get("shares") or 0)
        stop_override = _r(payload.get("stop")) if payload.get("stop") not in (None, "") else (_r((pos or {}).get("stop_loss_price")) or None)
        holding = pos is not None or (cost is not None and shares > 0)
        pnl_pct = _r((price / cost - 1.0) * 100.0) if holding and cost else None
        pnl_amt = _r((price - cost) * shares) if holding and cost and shares else None
        # 有效止损：用户/计划止损优先，否则结构止损；浮盈 >=10% 上移到 max(成本, MA10)
        effective_stop = stop_override or levels.get("stop")
        stop_rule = "计划/手动止损价" if stop_override else f"结构止损（{levels.get('stop_anchor')}）"
        if holding and pnl_pct is not None and pnl_pct >= 10 and ind.get("ma10"):
            trail = max(cost, ind["ma10"])
            if trail > (effective_stop or 0):
                effective_stop, stop_rule = _r(trail), "浮盈≥10%：止损上移到 max(成本, MA10)"
        elif holding and pnl_pct is not None and pnl_pct >= 5 and cost and cost > (effective_stop or 0):
            effective_stop, stop_rule = _r(cost), "浮盈≥5%：止损上移到成本线"
        stop_dist_pct = _r((price - effective_stop) / price * 100.0) if effective_stop and price else None
        trend_broken = (ind.get("above_ma20") is False) or (ind.get("ma_aligned") is False and ind.get("above_ma20") is False)
        # 做 T 评估：振幅 >= 2% 且不在清仓区，且确为持仓
        t_plan = None
        t_ok = False
        t_reason = ""
        swing = ind.get("swing_pct")
        if holding and price > 0:
            if swing is not None and swing < 2.0:
                t_reason = f"近 5 日平均振幅仅 {swing}%，日内价差不够覆盖手续费与滑点"
            elif effective_stop and price <= effective_stop:
                t_reason = f"现价 {price:.2f} 已在止损区（{effective_stop:.2f}）内，先按纪律处理仓位，不做 T"
            elif shares < 200:
                t_reason = f"持股 {shares} 股不足 200 股，拿不出 100 股做 T，先以持有/减仓纪律为主"
            else:
                use_swing = min(max(float(swing or 2.5), 1.2), 6.0)
                half = use_swing / 2.0
                t_shares = min(shares, int(shares // 3 // 100) * 100)
                if t_shares <= 0:
                    t_shares = min(shares, 100)
                t_ok = True
                t_reason = f"近 5 日平均振幅 {use_swing:.2f}%：高抛参考 {price * (1 + half / 100):.2f}，回补参考 {price * (1 - half / 100):.2f}；只用底仓 1/3（约 {t_shares} 股）做 T，底仓不动"
                t_plan = {
                    "sell_price": _r(price * (1 + half / 100)), "buy_price": _r(price * (1 - half / 100)), "swing_pct": _r(use_swing, 2),
                    "t_shares": t_shares,
                    "size_hint": f"用底仓 1/3（约 {t_shares} 股）做 T，回补后恢复原仓位",
                    "warning": "若价格直接突破高抛价不回头，T 出去的部分可能接不回：那只是少赚，不会伤到本金；真正要防的是跌破止损还继续扛。",
                }
        action, tone, confidence, one_liner = "watch", "secondary", 0.4, ""
        reasons: list[str] = []
        risks: list[str] = []
        if not holding:
            # 建仓评估
            above20 = ind.get("above_ma20")
            aligned = ind.get("ma_aligned")
            ret20 = ind.get("ret20")
            if kline_warning or not ind:
                action, tone, confidence, one_liner = "watch", "secondary", 0.3, "缺少日K指标，暂不给出建仓建议。"
                reasons.append(kline_warning or "日K指标缺失")
            elif above20 and aligned and (ret20 or 0) >= 0 and price >= (ind.get("ma20") or price) * 0.995:
                action, tone, confidence = "open", "brand", 0.65
                one_liner = f"站上 MA20 且均线多头排列（20日涨幅 {ret20:+.1f}%），可按计划分批建仓。"
                reasons += [f"现价 {price:.2f} 在 MA20（{ind.get('ma20')}）上方", f"MA5 {ind.get('ma5')} ≥ MA10 {ind.get('ma10')} ≥ MA20 {ind.get('ma20')}",
                            f"试仓参考价 {levels.get('trial')}（{levels.get('trial_anchor')}），止损 {effective_stop}（{stop_rule}），减仓压力 {levels.get('reduce')}（{levels.get('reduce_anchor')}）"]
                risks += [f"跌破 {effective_stop} 按纪律止损离场", "建仓只用试仓仓位，趋势延续再加仓"]
            elif above20:
                action, tone, confidence = "wait", "secondary", 0.5
                one_liner = f"站上 MA20 但均线尚未多头排列/动能一般，等回踩 {levels.get('trial')} 附近再考虑。"
                reasons += [f"MA5 {ind.get('ma5')} / MA10 {ind.get('ma10')} / MA20 {ind.get('ma20')}，排列未完成", f"20日涨幅 {ret20:+.1f}%", f"回踩试仓参考 {levels.get('trial')}（{levels.get('trial_anchor')}）"]
                risks += [f"跌破 {effective_stop} 说明判断错误，不扛单"]
            else:
                action, tone, confidence = "watch", "secondary", 0.4
                one_liner = f"现价 {price:.2f} 低于 MA20（{ind.get('ma20')}），趋势未确认，先观察不动仓位。"
                reasons += [f"20日涨幅 {ret20:+.1f}%，趋势偏弱", f"等站回 MA20（{ind.get('ma20')}）上方再评估"]
                risks += [f"左侧抄底风险：跌破 {ind.get('low_20') or levels.get('stop')} 说明下跌延续"]
        else:
            below_stop = effective_stop and price <= effective_stop
            if below_stop:
                action, tone, confidence = "close", "loss", 0.9
                one_liner = f"现价 {price:.2f} 已在止损价 {effective_stop:.2f} 之下，规则优先于情绪，按纪律离场。"
                reasons += [f"成本 {cost:.2f}，浮亏/浮盈 {pnl_pct:+.2f}%，只剩纪律能保护本金", f"止损位 {effective_stop:.2f}（{stop_rule}）跌破即离场，不因为“再等等”而改"]
                risks += ["若清仓后快速反弹，会错过修复行情；但那是新的一笔决策，不该用旧仓位去赌"]
            elif pnl_pct is not None and pnl_pct >= 10 and trend_broken:
                action, tone, confidence = "reduce", "warn", 0.6
                one_liner = f"浮盈 {pnl_pct:+.2f}% 但收盘跌破 MA20/均线走弱，先落袋一部分。"
                reasons += [f"浮盈已达 {pnl_pct:.2f}%，趋势转弱时优先保护利润", f"参考减仓压力位 {levels.get('reduce')}（{levels.get('reduce_anchor')}），跌破 MA20 减仓一半"]
                risks += [f"若趋势重新走强，可用更小仓位再接回"]
            elif pnl_pct is not None and pnl_pct <= -5 and trend_broken:
                action, tone, confidence = "close", "loss", 0.75
                one_liner = f"浮亏 {pnl_pct:.2f}%，收盘跌破 MA20，继续持有的理由不足。"
                reasons += [f"现价 {price:.2f} 低于 MA20（{ind.get('ma20')}），均线走弱", f"距离止损 {effective_stop:.2f} 还有 {stop_dist_pct:.2f}%，越拖机会成本越高"]
                risks += [f"跌破 {effective_stop} 必须无条件离场"]
            elif trend_broken and (ind.get("above_ma20") is False):
                action, tone, confidence = "reduce", "warn", 0.6
                one_liner = "收盘跌破 MA20，先减仓一半，保留观察资格。"
                reasons += [f"现价 {price:.2f} 低于 MA20（{ind.get('ma20')}），趋势转弱", f"参考减仓价 {levels.get('reduce')}（{levels.get('reduce_anchor')}）；反弹到 MA20 附近先减一半"]
                risks += [f"若跌破 {effective_stop} 则清仓"]
            elif pnl_pct is not None and pnl_pct >= 8 and ind.get("ma_aligned"):
                action, tone, confidence = "hold", "secondary", 0.55
                one_liner = f"浮盈 {pnl_pct:+.2f}%，趋势完好，可继续持有并用移动止盈保护利润。"
                reasons += [f"MA5 {ind.get('ma5')} ≥ MA10 {ind.get('ma10')} ≥ MA20 {ind.get('ma20')}，多头排列未破", f"移动止盈：浮盈≥8% 启动，回撤 5% 触发；≥15% 后收紧到 3%", f"有效止损 {effective_stop:.2f}（{stop_rule}）"]
                risks += ["若放量跌破 MA10/MA20，按移动止盈或破位纪律减仓"]
            elif pnl_pct is not None and pnl_pct >= 5:
                action, tone, confidence = "hold", "secondary", 0.5
                one_liner = f"浮盈 {pnl_pct:+.2f}%，趋势未破，持有观察，止损上移到成本线。"
                reasons += [f"有效止损 {effective_stop:.2f}（{stop_rule}）", f"压力位 {levels.get('reduce')}（{levels.get('reduce_anchor')}）附近可减仓 1/3"]
                risks += [f"跌破 {effective_stop} 保本离场"]
            elif pnl_pct is not None and pnl_pct > -5 and ind.get("above_ma20") and ind.get("ma_aligned"):
                action, tone, confidence = "add", "brand", 0.6
                one_liner = f"趋势完好（站上 MA20、均线多头），浮盈/浮亏 {pnl_pct:+.2f}%，回踩支撑不破可加仓。"
                reasons += [f"第一档加仓参考 {levels.get('add1')}（{levels.get('add1_anchor')}）" + (f"，第二档 {levels.get('add2')}" if levels.get('add2') else ""), f"现价 {price:.2f}，止损 {effective_stop:.2f}（{stop_rule}）", "加仓只加计划内的量，不因当天涨得猛追高"]
                risks += [f"跌破 {effective_stop} 说明判断错误，按纪律止损"]
            elif pnl_pct is not None and pnl_pct <= -5:
                action, tone, confidence = "watch", "secondary", 0.5
                one_liner = f"浮亏 {pnl_pct:.2f}% 但尚未跌破 MA20，先观察，不加仓摊薄。"
                reasons += [f"现价 {price:.2f} 仍在 MA20（{ind.get('ma20')}）上方" if ind.get("above_ma20") else "趋势待确认", f"止损 {effective_stop:.2f}（{stop_rule}），跌破无条件离场"]
                risks += ["亏损中加仓摊薄是散户最常见的错误，不在计划内的加仓一律不做"]
            else:
                action, tone, confidence = "hold", "secondary", 0.5
                one_liner = f"信号中性（浮盈/浮亏 {pnl_pct:+.2f}%），继续持有并盯住止损 {effective_stop:.2f}。"
                reasons += [f"有效止损 {effective_stop:.2f}（{stop_rule}）", f"压力位 {levels.get('reduce')}（{levels.get('reduce_anchor')}）附近可减仓 1/3"]
                risks += [f"跌破 {effective_stop} 按纪律离场"]
        labels = {"open": "建仓", "add": "加仓", "hold": "持有观察", "watch": "观察", "wait": "观察待回踩", "reduce": "减仓", "close": "清仓"}
        return {
            "code": code, "name": (pos or {}).get("name") or quote.get("name") or "", "kind": kind or ("candidate" if not holding else "manual"),
            "price": price, "change_pct": change_pct, "quote_source": quote.get("source"), "kline_date": ind.get("kline_date"), "kline_warning": kline_warning,
            "holding": bool(holding), "cost": cost, "shares": shares, "pnl_pct": pnl_pct, "pnl_amt": pnl_amt,
            "effective_stop": effective_stop, "stop_rule": stop_rule, "stop_dist_pct": stop_dist_pct,
            "indicators": ind, "levels": levels,
            "verdict": {"action": action, "action_label": labels.get(action, action), "tone": tone, "confidence": confidence, "one_liner": one_liner, "reasons": reasons, "risks": risks},
            "t_plan": t_plan, "t_ok": t_ok, "t_reason": t_reason,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
        }
    finally:
        service.close()


def action_source(payload: dict[str, Any]) -> dict[str, Any]:
    """读取核心引擎源码文件（只读，供插件内嵌的代码视图展示；白名单限定在 src/ashare_planner 下）。"""
    payload = payload or {}
    name = str(payload.get("name") or "")
    root = _project_root()
    src_root = (root / "src" / "ashare_planner").resolve()
    target = (src_root / name).resolve()
    if src_root not in target.parents:
        raise ValueError("非法的源码路径")
    if target.suffix.lower() != ".py" or not target.is_file():
        raise FileNotFoundError(name)
    return {"name": name, "content": target.read_text(encoding="utf-8", errors="replace")}


def action_health(payload: dict[str, Any]) -> dict[str, Any]:
    """接口连接状态（不联网、不拉起引擎服务）：数据库可读性、最近运行/报告时间、行情源优先级。"""
    root = _project_root()
    config_path = os.environ.get("ASHARE_PLANNER_CONFIG")
    from ashare_planner.config import load_config

    cfg = load_config(config_path) if config_path else load_config(root / "config.yaml")
    db_file = (cfg.get("storage", {}).get("sqlite", {}) or {}).get("file") or (cfg.get("paths", {}) or {}).get("database_file") or "data/db/stock_planner.sqlite3"
    db_path = Path(db_file)
    if not db_path.is_absolute():
        db_path = root / db_path
    db_ok = False
    db_error = None
    try:
        if db_path.is_file():
            import sqlite3

            con = sqlite3.connect(str(db_path), timeout=3)
            con.execute("SELECT 1").fetchone()
            con.close()
            db_ok = True
        else:
            db_error = "数据库文件不存在"
    except Exception as exc:  # noqa: BLE001
        db_error = str(exc)[:200]
    export_base = Path((cfg.get("tracker", {}).get("review", {}).get("export_dir") or "data/exports"))
    if not export_base.is_absolute():
        export_base = root / export_base
    latest_report = None
    try:
        files = sorted((export_base / "reports").glob("daily_*.md"), key=lambda p: p.stat().st_mtime)
        if files:
            latest_report = {"name": files[-1].name, "mtime": datetime.fromtimestamp(files[-1].stat().st_mtime).isoformat(timespec="seconds")}
    except OSError:
        pass
    return {
        "engine": {"root": str(root), "python": sys.executable, "ok": True},
        "database": {"path": str(db_path), "ok": db_ok, "error": db_error, "bytes": db_path.stat().st_size if db_path.is_file() else 0},
        "quotes": {
            "priority": cfg.get("data_sources", {}).get("quote_priority") or [],
            "history_priority": cfg.get("data_sources", {}).get("history_priority") or [],
            "eastmoney_enabled": bool(cfg.get("data_sources", {}).get("eastmoney", {}).get("enabled")),
        },
        "active_strategy": cfg.get("screener", {}).get("active_strategy"),
        "latest_report": latest_report,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
    }


def action_reports_list(payload: dict[str, Any]) -> dict[str, Any]:
    """列出 reports / alerts / backtest 目录下可读取的报告文件（只读，不创建目录）。"""
    root = _project_root()
    config_path = os.environ.get("ASHARE_PLANNER_CONFIG")
    from ashare_planner.config import load_config

    cfg = load_config(config_path) if config_path else load_config(root / "config.yaml")
    export_base = (cfg.get("tracker", {}).get("review", {}).get("export_dir") or "data/exports")
    base = Path(export_base)
    if not base.is_absolute():
        base = root / base
    out: dict[str, list[str]] = {}
    for kind, pattern in (("reports", ("*.md", "*.csv")), ("alerts", ("*.json",)), ("backtest", ("backtest_latest.md", "backtest_latest.json"))):
        folder = base / kind
        names: list[str] = []
        if folder.is_dir():
            for pat in pattern:
                names.extend(p.name for p in folder.glob(pat) if p.is_file())
        out[kind] = sorted(set(names))
    return out


ACTIONS = {
    "dashboard": action_dashboard,
    "run_detail": action_run_detail,
    "regime": action_regime,
    "status": action_status,
    "screen": action_screen,
    "track": action_track,
    "test": action_test,
    "report": action_report,
    "reports_list": action_reports_list,
    "source": action_source,
    "health": action_health,
    "advice": action_advice,
    "manual_add": action_manual_add,
    "manual_remove": action_manual_remove,
    "search": action_search,
    "quote": action_quote,
    "real_portfolio": action_real_portfolio,
    "real_add": action_real_add,
    "real_update": action_real_update,
    "real_remove": action_real_remove,
    "real_cash": action_real_cash,
    "real_refresh": action_real_refresh,
    "smart_levels": action_smart_levels,
    "position_analysis": action_position_analysis,
}


def main(argv: list[str] | None = None) -> int:
    _configure_streams()
    parser = argparse.ArgumentParser(prog="ashare_planner.bridge")
    parser.add_argument("action", nargs="?")
    parser.add_argument("--payload-json", default="{}")
    parser.add_argument("--actions", action="store_true")
    args = parser.parse_args(argv)
    if args.actions or not args.action:
        print(json.dumps({"ok": True, "value": {"actions": sorted(ACTIONS)}}, ensure_ascii=False))
        return 0
    fn = ACTIONS.get(args.action)
    if fn is None:
        print(json.dumps({"ok": False, "error": {"code": "UNKNOWN_ACTION", "message": f"未知动作: {args.action}"}}, ensure_ascii=False))
        return 2
    root = _project_root()
    if str(root / "src") not in sys.path:
        sys.path.insert(0, str(root / "src"))
    _silence_logging(root)
    try:
        payload = json.loads(args.payload_json or "{}")
        # 把第三方库/业务里误用 print 的输出重定向到 stderr，保证 stdout 只有最终 JSON
        sink = io.StringIO()
        with contextlib.redirect_stdout(sink):
            value = fn(payload)
        stray = sink.getvalue().strip()
        if stray:
            sys.stderr.write(stray + "\n")
        sys.stdout.write(json.dumps({"ok": True, "value": value}, ensure_ascii=False, default=str) + "\n")
        sys.stdout.flush()
        return 0
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(traceback.format_exc())
        sys.stdout.write(json.dumps({"ok": False, "error": {"code": type(exc).__name__, "message": str(exc)}}, ensure_ascii=False, default=str) + "\n")
        sys.stdout.flush()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
