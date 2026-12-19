"""持仓分析引擎（纯函数，无 IO）：结合盘中实时数据 / 收盘数据，对真实持仓给出操作意见。

与 position_levels 的分工：
    - position_levels: 只算「止损价 + 三档止盈价」；
    - position_analysis: 在两者基础上加入行情快照、五维评分、操作意见、触发条件、组合级清单。

两个模式：
    - intraday: 盘中实时（9:30-11:30 / 13:00-15:00 交易日）——看当日分时强弱、量比换手、是否触及关键位；
    - close:    收盘综合（15:00 后或非交易日）——看趋势结构、均线排列、量价配合，给次日预案。
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from ashare_planner import position_levels as pl
from ashare_planner import position_strategy as pst

CN_TZ = timezone(timedelta(hours=8))


def _f(value: Any) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _r(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(float(value), digits)


# ------------------------------------------------------------------ session
def session_phase(now: datetime | None = None) -> dict[str, Any]:
    """判断当前 A 股交易时段。now 缺省为北京时间当前时间（测试可注入）。"""
    now = now or datetime.now(CN_TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=CN_TZ)
    else:
        now = now.astimezone(CN_TZ)
    weekday = now.weekday()  # 0=Mon .. 6=Sun
    minutes = now.hour * 60 + now.minute
    t = now.strftime("%H:%M")
    if weekday >= 5:
        return {"phase": "closed_day", "label": "非交易日", "mode": "close", "is_trading": False, "is_intraday": False, "time": t, "date": now.strftime("%Y-%m-%d")}
    if minutes < 9 * 60 + 15:
        return {"phase": "pre_open", "label": "盘前", "mode": "close", "is_trading": False, "is_intraday": False, "time": t, "date": now.strftime("%Y-%m-%d")}
    if minutes < 9 * 60 + 30:
        return {"phase": "auction", "label": "集合竞价", "mode": "intraday", "is_trading": False, "is_intraday": True, "time": t, "date": now.strftime("%Y-%m-%d")}
    if minutes <= 11 * 60 + 30:
        return {"phase": "morning", "label": "盘中交易", "mode": "intraday", "is_trading": True, "is_intraday": True, "time": t, "date": now.strftime("%Y-%m-%d")}
    if minutes < 13 * 60:
        return {"phase": "lunch", "label": "午间休市", "mode": "intraday", "is_trading": False, "is_intraday": True, "time": t, "date": now.strftime("%Y-%m-%d")}
    if minutes < 15 * 60:
        return {"phase": "afternoon", "label": "盘中交易", "mode": "intraday", "is_trading": True, "is_intraday": True, "time": t, "date": now.strftime("%Y-%m-%d")}
    return {"phase": "closed", "label": "已收盘", "mode": "close", "is_trading": False, "is_intraday": False, "time": t, "date": now.strftime("%Y-%m-%d")}


def resolve_mode(requested: str | None, phase: dict[str, Any]) -> str:
    """auto/intraday/close → 实际使用的模式。"""
    req = (requested or "auto").strip().lower()
    if req in ("intraday", "close"):
        return req
    return phase["mode"]


# ------------------------------------------------------------------ scoring
def _trend_score(price: float, ind: dict[str, Any]) -> tuple[int, list[str]]:
    """趋势结构 0–30：均线位置与排列。"""
    score, notes = 0, []
    if not ind.get("data_ok"):
        return 10, ["日K指标不足，趋势分按中性 10 分计"]
    ma5, ma10, ma20, ma60 = (ind.get(k) for k in ("ma5", "ma10", "ma20", "ma60"))
    if ma20 and price > ma20:
        score += 10; notes.append("站上 MA20(+10)")
    else:
        notes.append("低于 MA20(+0)")
    if ma5 and price > ma5:
        score += 5; notes.append("站上 MA5(+5)")
    if ma10 and price > ma10:
        score += 5; notes.append("站上 MA10(+5)")
    if ind.get("ma_aligned"):
        score += 5; notes.append("MA5≥MA10≥MA20 多头排列(+5)")
    if ma60 and price > ma60:
        score += 5; notes.append("站上 MA60(+5)")
    return min(30, score), notes


def _momentum_score(price: float, ind: dict[str, Any], quote: dict[str, Any], mode: str) -> tuple[int, list[str]]:
    """量价动能 0–20。盘中看当日量比/换手/日内位置；收盘看 5/20 日涨幅与 20 日量比。"""
    score, notes = 0, []
    if mode == "intraday" and quote:
        chg = _f(quote.get("change_pct")) or 0.0
        vr = _f(quote.get("volume_ratio")) or 0.0
        tr = _f(quote.get("turnover_rate")) or 0.0
        high, low = _f(quote.get("high")), _f(quote.get("low"))
        if chg > 0:
            score += 5; notes.append(f"当日上涨 {chg:+.2f}%(+5)")
        elif chg > -2:
            score += 2; notes.append(f"当日小跌 {chg:+.2f}%(+2)")
        if vr >= 1.5:
            score += 5; notes.append(f"量比 {vr:.2f} 放量(+5)")
        elif vr >= 1.0:
            score += 3; notes.append(f"量比 {vr:.2f} 平量(+3)")
        if 3.0 <= tr <= 20.0:
            score += 4; notes.append(f"换手 {tr:.2f}% 活跃(+4)")
        elif tr > 0:
            score += 2; notes.append(f"换手 {tr:.2f}%(+2)")
        if high and low and high > low:
            pos = max(0.0, min(1.0, (price - low) / (high - low)))
            pts = int(round(pos * 6))
            score += pts; notes.append(f"日内位于振幅 {pos * 100:.0f}% 位置(+{pts})")
        else:
            score += 3
        return min(20, score), notes
    # close / fallback: daily indicators
    ret5, ret20 = ind.get("ret5"), ind.get("ret20")
    vr20 = ind.get("volume_ratio")
    if ret5 is not None:
        if ret5 > 0:
            score += 5; notes.append(f"5 日涨幅 {ret5:+.2f}%(+5)")
        elif ret5 > -3:
            score += 2; notes.append(f"5 日涨幅 {ret5:+.2f}%(+2)")
    if ret20 is not None:
        if ret20 > 0:
            score += 5; notes.append(f"20 日涨幅 {ret20:+.2f}%(+5)")
        elif ret20 > -5:
            score += 2; notes.append(f"20 日涨幅 {ret20:+.2f}%(+2)")
    if vr20 is not None:
        if vr20 >= 1.2:
            score += 5; notes.append(f"20 日量比 {vr20:.2f} 放量(+5)")
        elif vr20 >= 0.8:
            score += 3; notes.append(f"20 日量比 {vr20:.2f}(+3)")
    if ind.get("above_ma20") and ind.get("ma_aligned"):
        score += 5; notes.append("多头排列且站上 MA20(+5)")
    return min(20, score), notes


def _rs_score(price: float, ind: dict[str, Any], quote: dict[str, Any], index_chg: float | None, mode: str) -> tuple[int, list[str]]:
    """相对强度 0–15：盘中用个股涨跌幅 − 上证涨跌幅；收盘用 20 日涨幅相对基准。"""
    notes = []
    if mode == "intraday" and quote and index_chg is not None:
        chg = _f(quote.get("change_pct"))
        if chg is None:
            return 7, ["缺少当日涨跌幅，相对强度按中性 7 分"]
        diff = chg - index_chg
        if diff >= 3:
            pts = 15
        elif diff >= 1:
            pts = 12
        elif diff >= 0:
            pts = 9
        elif diff >= -1:
            pts = 6
        elif diff >= -3:
            pts = 3
        else:
            pts = 0
        notes.append(f"当日涨跌 {chg:+.2f}% vs 上证 {index_chg:+.2f}%，超额 {diff:+.2f}%(+{pts})")
        return pts, notes
    ret20 = ind.get("ret20")
    if ret20 is None:
        return 7, ["缺少 20 日涨幅，相对强度按中性 7 分"]
    if ret20 >= 20:
        pts = 15
    elif ret20 >= 5:
        pts = 12
    elif ret20 >= 0:
        pts = 9
    elif ret20 >= -5:
        pts = 6
    elif ret20 >= -10:
        pts = 3
    else:
        pts = 0
    notes.append(f"20 日涨幅 {ret20:+.2f}%(+{pts})")
    return pts, notes


def _rr_score(price: float, stop: float, tp1: float, ind: dict[str, Any], targets: list[dict[str, Any]] | None = None) -> tuple[int, list[str], float | None]:
    """风险收益 0–20：计划加权盈亏比（按 30/40/30 减仓比例加权三档目标）为主，波动率过高/止损过宽扣分。"""
    notes = []
    if price <= stop:
        return 0, ["现价已触及/跌破止损价，风险收益 0 分"], 0.0
    risk = price - stop
    tg = targets or []
    if tg:
        reward = sum(max(0.0, float(t["price"]) - price) * float(t.get("reduce_ratio") or 0.0) for t in tg)
    else:
        reward = max(0.0, tp1 - price)
    rr = _r(reward / risk, 2) if risk > 0 else None
    if rr is None:
        return 8, ["无法计算盈亏比，按 8 分"], None
    if rr >= 1.5:
        pts = 20
    elif rr >= 1.2:
        pts = 16
    elif rr >= 0.9:
        pts = 12
    elif rr >= 0.5:
        pts = 8
    else:
        pts = 4
    notes.append(f"计划加权盈亏比 {rr:.2f}（按三档目标减仓比例加权）(+{pts})")
    atr_pct = ind.get("atr_pct")
    if atr_pct is not None and atr_pct > 7.0:
        pts = max(0, pts - 3); notes.append(f"日均波动 {atr_pct:.1f}% 偏高(-3)")
    dist = (price - stop) / price * 100.0 if price > 0 else 0.0
    if dist > 12.0:
        pts = max(0, pts - 2); notes.append(f"止损距离 {dist:.1f}% 偏宽(-2)")
    return min(20, pts), notes, rr


def _profit_score(pnl_pct: float, has_stop: bool) -> tuple[int, list[str]]:
    """持仓盈亏与纪律 0–15。"""
    if pnl_pct >= 25:
        pts = 15
    elif pnl_pct >= 10:
        pts = 13
    elif pnl_pct >= 5:
        pts = 11
    elif pnl_pct >= 0:
        pts = 8
    elif pnl_pct >= -5:
        pts = 5
    else:
        pts = 2
    notes = [f"浮动盈亏 {pnl_pct:+.2f}%(+{pts})"]
    if not has_stop and pnl_pct < 0:
        pts = max(0, pts - 2); notes.append("浮亏且未设止损价(-2)")
    return pts, notes


def _grade(score: int) -> tuple[str, str]:
    if score >= 85:
        return "A", "强势持有"
    if score >= 70:
        return "B", "健康持有"
    if score >= 55:
        return "C", "中性观察"
    if score >= 40:
        return "D", "偏弱减仓"
    return "E", "风险处置"


def _decide(price: float, cost: float, pnl_pct: float, stop: float, tp1: float, tp2: float, ind: dict[str, Any],
            quote: dict[str, Any], mode: str, levels: dict[str, Any], score: int) -> dict[str, Any]:
    """根据价位是否触及 + 趋势 + 量价，给出操作动作、置信度、一句话结论与触发条件。"""
    triggers: list[str] = []
    high = _f(quote.get("high")) if quote else None
    low = _f(quote.get("low")) if quote else None
    open_ = _f(quote.get("open")) if quote else None
    prev_close = _f(quote.get("prev_close")) if quote else None
    chg = _f(quote.get("change_pct")) if quote else None
    vr = _f(quote.get("volume_ratio")) if quote else None
    data_ok = bool(ind.get("data_ok"))
    ma5, ma10, ma20 = ind.get("ma5"), ind.get("ma10"), ind.get("ma20")
    above20 = price > ma20 if (ma20 and data_ok) else None
    broken = data_ok and above20 is False
    # 1) 触及/跌破止损
    if price <= stop:
        return {"action": "stop", "action_label": "止损/清仓", "tone": "danger", "confidence": 0.9,
                "one_liner": f"现价 {price:.2f} 已跌破止损价 {stop:.2f}，规则优先于情绪，按纪律离场，不扛单。",
                "triggers": [f"已触发：现价 {price:.2f} ≤ 止损价 {stop:.2f}", f"清仓参考价 {price:.2f} 附近，或反抽 {stop:.2f} 不过则果断离场"]}
    # 2) 触及第一目标：现价站上第一目标，或盘中（仅当日实时行情）当日最高触及第一目标
    fresh = quote.get("is_today") is True if quote else False
    intraday_hit = mode == "intraday" and fresh and high is not None and high >= tp1
    hit_tp1 = intraday_hit or price >= tp1
    if hit_tp1:
        return {"action": "take_profit", "action_label": "减仓/止盈", "tone": "warn", "confidence": 0.8,
                "one_liner": f"价格已到第一目标 {tp1:.2f}（现价 {price:.2f}），按计划减仓 30% 落袋，剩余仓位把止损上移到成本之上继续持有。",
                "triggers": [f"已触发：{'当日最高 ' + format(high, '.2f') + ' 触及' if intraday_hit and price < tp1 else '现价 ' + format(price, '.2f') + ' 达到'}第一目标 {tp1:.2f}", f"减仓后剩余仓位止损上移到 {max(cost, stop):.2f}（成本线之上）", f"下一目标 {tp2:.2f}（减仓 40%）"]}
    # 3) 盘中冲高回落（仅当日实时行情）：自最高回落 ≥2.5% 且上影明显，浮盈状态下先兑现一部分
    if mode == "intraday" and fresh and high and price < high * 0.975 and (high - max(open_ or price, price)) / max(high, 1e-9) * 100 >= 1.5 and chg is not None and chg > 0 and pnl_pct > 0:
        return {"action": "trim", "action_label": "冲高回落·部分止盈", "tone": "warn", "confidence": 0.65,
                "one_liner": f"盘中最高 {high:.2f} 回落至 {price:.2f}，上影明显（回落 {(high - price) / high * 100:.1f}%），浮盈 {pnl_pct:+.2f}% 可先兑现一部分，避免利润回吐。",
                "triggers": [f"已触发：最高 {high:.2f} → 现价 {price:.2f}，回落 {(high - price) / high * 100:.1f}%", f"可减仓 1/3 锁定利润；若尾盘重新站回 {high:.2f} 上方可继续持有"]}
    # 4) 趋势走弱（跌破 MA20）且浮盈/浮亏明显
    if broken:
        if pnl_pct >= 5:
            return {"action": "reduce", "action_label": "减仓", "tone": "warn", "confidence": 0.7,
                    "one_liner": f"收盘/现价 {price:.2f} 跌破 MA20（{ma20:.2f}），趋势转弱但仍有 {pnl_pct:+.2f}% 浮盈，先减仓一半保护利润。",
                    "triggers": [f"已触发：现价 {price:.2f} < MA20 {ma20:.2f}", f"反弹至 MA20 {ma20:.2f} 附近减仓一半", f"剩余仓位跌破 {stop:.2f} 清仓"]}
        if pnl_pct <= -5:
            return {"action": "stop", "action_label": "止损/清仓", "tone": "danger", "confidence": 0.78,
                    "one_liner": f"浮亏 {pnl_pct:+.2f}% 且跌破 MA20（{ma20:.2f}），继续持有理由不足，按纪律离场或反抽减仓。",
                    "triggers": [f"已触发：现价 {price:.2f} < MA20 {ma20:.2f} 且浮亏 {pnl_pct:+.2f}%", f"反抽 {ma20:.2f} 附近不过则清仓；跌破 {stop:.2f} 无条件离场"]}
        return {"action": "watch", "action_label": "观察·不加仓", "tone": "warn", "confidence": 0.6,
                "one_liner": f"现价 {price:.2f} 跌破 MA20（{ma20:.2f}），趋势转弱，暂不加仓；等重新站回 MA20 上方再评估。",
                "triggers": [f"已触发：现价 {price:.2f} < MA20 {ma20:.2f}", f"防守位 {stop:.2f}，跌破离场；重新站上 {ma20:.2f} 且放量再考虑加仓"]}
    # 5) 浮亏但未破位
    if pnl_pct <= -5:
        return {"action": "watch", "action_label": "观察·不加仓摊薄", "tone": "warn", "confidence": 0.55,
                "one_liner": f"浮亏 {pnl_pct:+.2f}% 但尚未跌破 MA20，先观察，不加仓摊薄；跌破止损 {stop:.2f} 无条件离场。",
                "triggers": [f"防守位 {stop:.2f}（距现价 {(price - stop) / price * 100:.2f}%）", f"反弹到 {tp1:.2f} 附近先减仓"]}
    # 6) 趋势完好（站上 MA20 且均线多头）→ 持有；浮盈≥5% 给做T参考
    trend_ok = bool(data_ok and above20 and ind.get("ma_aligned"))
    if trend_ok:
        if pnl_pct >= 5:
            t_ok = bool(levels.get("t_ok"))
            if mode == "intraday" and t_ok and levels.get("t_plan"):
                t = levels["t_plan"]
                return {"action": "hold", "action_label": "持有·可做T", "tone": "accent", "confidence": 0.72,
                        "one_liner": f"浮盈 {pnl_pct:+.2f}%，趋势完好（站上 MA20、均线多头），持有为主；盘中可用底仓 1/3 在 {t.get('sell_price'):.2f} 附近高抛、{t.get('buy_price'):.2f} 附近回补。",
                        "triggers": [f"止损上移 {stop:.2f}（距现价 {(price - stop) / price * 100:.2f}%）", f"做T参考：高抛 {t.get('sell_price'):.2f} / 回补 {t.get('buy_price'):.2f}（仅用底仓 1/3）", f"第一目标 {tp1:.2f} 减仓 30%"]}
            return {"action": "hold", "action_label": "持有观察", "tone": "accent", "confidence": 0.72,
                    "one_liner": f"浮盈 {pnl_pct:+.2f}%，趋势完好（站上 MA20、均线多头），可继续持有并用移动止盈保护利润。",
                    "triggers": [f"止损 {stop:.2f}（距现价 {(price - stop) / price * 100:.2f}%）", f"第一目标 {tp1:.2f} 减仓 30%", f"第二目标 {tp2:.2f} 减仓 40%"]}
        return {"action": "hold", "action_label": "持有观察", "tone": "accent", "confidence": 0.65,
                "one_liner": f"当前盈亏 {pnl_pct:+.2f}%，趋势完好（站上 MA20、均线多头），继续持有；跌破止损 {stop:.2f} 离场，到 {tp1:.2f} 先减仓三成。",
                "triggers": [f"止损 {stop:.2f}（距现价 {(price - stop) / price * 100:.2f}%）", f"第一目标 {tp1:.2f} 减仓 30%", f"第二目标 {tp2:.2f} 减仓 40%"]}
    # 7) 趋势不完整：按浮盈档位给持有观察或观察
    if pnl_pct >= 5:
        return {"action": "hold", "action_label": "持有观察", "tone": "accent", "confidence": 0.6,
                "one_liner": f"浮盈 {pnl_pct:+.2f}%，趋势中性（均线未多头排列），继续持有并盯住止损 {stop:.2f}；到 {tp1:.2f} 先减仓三成。",
                "triggers": [f"止损 {stop:.2f}", f"第一目标 {tp1:.2f} 减仓 30%"]}
    if pnl_pct >= 0:
        return {"action": "watch", "action_label": "观察", "tone": "dim", "confidence": 0.55,
                "one_liner": f"小幅浮盈 {pnl_pct:+.2f}%，趋势中性，观察为主；跌破止损 {stop:.2f} 离场" + (f"，重新站上 MA20 {ma20:.2f} 且放量再考虑加仓。" if ma20 else "。"),
                "triggers": [f"防守位 {stop:.2f}", f"第一目标 {tp1:.2f} 减仓 30%"]}
    return {"action": "watch", "action_label": "观察", "tone": "dim", "confidence": 0.5,
            "one_liner": f"浮亏 {pnl_pct:+.2f}%，信号中性，先观察；跌破止损 {stop:.2f} 离场。",
            "triggers": [f"防守位 {stop:.2f}"]}


# ------------------------------------------------------------------ per position
def analyze_position(pos: dict[str, Any], quote: dict[str, Any] | None = None, indicators: dict[str, Any] | None = None,
                     mode: str = "close", index_chg: float | None = None, t_extra: dict[str, Any] | None = None,
                     market: dict[str, Any] | None = None, portfolio: dict[str, Any] | None = None,
                     strategy_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """分析一只真实持仓。pos 为 real_portfolio 持仓视图；quote 为实时行情快照（可为空）；indicators 为日K指标。

    除原有五维评分/止损止盈外，额外输出 strategy（清仓/减仓/加仓/做T 四类结构化方案，由 position_strategy 生成）。
    """
    quote = quote or {}
    t_extra = t_extra or {}
    cost = _f(pos.get("cost_price")) or 0.0
    shares = int(_f(pos.get("shares")) or 0)
    px = _f(quote.get("price")) or _f(pos.get("last_price")) or cost
    if px <= 0:
        return {"ok": False, "code": pos.get("code"), "name": pos.get("name"), "error": "缺少有效现价，无法分析"}
    lv = pl.recommend_levels(pos, price=px, indicators=indicators or {}, quote=quote)
    if lv.get("ok") is False:
        return {"ok": False, "code": pos.get("code"), "name": pos.get("name"), "error": lv.get("error") or "分析失败"}
    ind = lv.get("indicators") or {}
    pnl_pct = lv.get("pnl_pct") or 0.0
    stop = lv["stop_loss"]
    targets = lv.get("take_profit_targets") or []
    tp1 = targets[0]["price"] if targets else px * 1.08
    tp2 = targets[1]["price"] if len(targets) > 1 else px * 1.15
    # 台账里已采纳的止盈价就是「计划第一目标」：现价/盘中最高触及它即触发止盈，不因目标被重算而错过
    saved_tp = _f(pos.get("take_profit"))
    plan_tp1 = saved_tp if saved_tp and saved_tp > 0 else tp1
    # 台账已采纳的止损价若比模型更紧（更高），作为纪律位优先
    saved_stop = _f(pos.get("stop_loss"))
    plan_stop = max(stop, saved_stop) if saved_stop and saved_stop > 0 and saved_stop < px else stop
    # 五维评分
    s_trend, n_trend = _trend_score(px, ind)
    s_mom, n_mom = _momentum_score(px, ind, quote, mode)
    s_rs, n_rs = _rs_score(px, ind, quote, index_chg, mode)
    s_rr, n_rr, rr = _rr_score(px, stop, tp1, ind, targets)
    has_stop = pos.get("stop_loss") not in (None, "", 0)
    s_pf, n_pf = _profit_score(pnl_pct, has_stop)
    score = int(round(s_trend + s_mom + s_rs + s_rr + s_pf))
    grade, grade_label = _grade(score)
    # 策略方案（清仓 / 减仓 / 加仓 / 做T）：由 position_strategy 统一生成
    strategy = pst.build_strategy(pos, quote=quote, indicators=ind, levels=lv, mode=mode, market=market, portfolio=portfolio, cfg=strategy_cfg)
    t_trade = strategy.get("t_trade") or {}
    # 兼容旧字段 t_ok / t_plan / t_reason：优先用调用方显式传入的 t_extra（测试/旧接口），否则取策略引擎的做T结论
    if t_extra.get("t_ok") and t_extra.get("t_plan"):
        t_plan_out, t_ok_out, t_reason_out = t_extra.get("t_plan"), True, t_extra.get("t_reason") or ""
    else:
        t_ok_out = bool(t_trade.get("eligible"))
        t_plan_out = ({"sell_price": t_trade.get("sell_price"), "buy_price": t_trade.get("buy_price"), "swing_pct": t_trade.get("swing_pct"), "t_shares": t_trade.get("shares")} if t_ok_out else None)
        t_reason_out = t_trade.get("reason") or (t_extra.get("t_reason") or "")
    # 操作意见（带做T参考）
    levels_for_decide = {"t_ok": t_ok_out, "t_plan": t_plan_out}
    verdict = _decide(px, cost, pnl_pct, plan_stop, plan_tp1, tp2, ind, quote, mode, levels_for_decide, score)
    # 关键价位轨道
    high20, low20 = ind.get("high_20"), ind.get("low_20")
    rng_low = min([v for v in (low20, stop, cost) if v and v > 0] or [px * 0.9]) * 0.98
    rng_high = max([v for v in (high20, tp1, tp2, targets[2]["price"] if len(targets) > 2 else None, px) if v and v > 0] or [px * 1.2]) * 1.02
    reasons = list(lv.get("reasons") or [])
    reasons.append(f"综合评分 {score}（{grade} · {grade_label}）：趋势 {s_trend}/30、动能 {s_mom}/20、相对强度 {s_rs}/15、风险收益 {s_rr}/20、持仓盈亏 {s_pf}/15")
    risks = list(lv.get("risks") or [])
    if not has_stop:
        risks.insert(0, f"台账尚未设置止损价，建议以 {stop:.2f} 作为纪律防守位（可点「采纳止损」写入）")
    return {
        "ok": True, "id": pos.get("id"), "code": pos.get("code"), "name": pos.get("name"),
        "cost_price": _r(cost, 4), "shares": shares, "price": _r(px, 4), "price_source": lv.get("price_source"),
        "change_pct": _r(_f(quote.get("change_pct"))), "pnl_pct": _r(pnl_pct), "pnl_amt": lv.get("pnl_amt"),
        "market_value": _r(px * shares, 2), "cost_value": _r(cost * shares, 2),
        "quote": {k: quote.get(k) for k in ("open", "high", "low", "prev_close", "volume_ratio", "turnover_rate", "amplitude", "amount", "limit_up", "limit_down", "quote_time", "source", "fetched_at", "is_today")} if quote else {},
        "stage": lv.get("stage"), "stage_text": lv.get("stage_text"),
        "score": score, "grade": grade, "grade_label": grade_label,
        "scores": {"trend": s_trend, "momentum": s_mom, "relative": s_rs, "risk_reward": s_rr, "profit": s_pf},
        "score_notes": {"trend": n_trend, "momentum": n_mom, "relative": n_rs, "risk_reward": n_rr, "profit": n_pf},
        "verdict": verdict,
        "stop_loss": stop, "stop_distance_pct": lv.get("stop_distance_pct"), "stop_anchor": lv.get("stop_anchor"),
        "take_profit_targets": targets, "risk_reward_ratio": rr,
        "max_loss_amount": lv.get("max_loss_amount"), "locked_profit_at_stop": lv.get("locked_profit_at_stop"),
        "saved": {"stop_loss": pos.get("stop_loss"), "take_profit": pos.get("take_profit")},
        "strategy": strategy,
        "t_ok": t_ok_out, "t_plan": t_plan_out, "t_reason": t_reason_out,
        "range": {"low": _r(rng_low), "high": _r(rng_high)},
        "indicators": ind, "reasons": reasons, "risks": risks,
        "data_ok": bool(lv.get("data_ok")), "kline_date": lv.get("kline_date"),
        "kline_warning": lv.get("kline_warning"),
    }


ACTION_ORDER = {"clear": 0, "stop": 0, "reduce": 1, "take_profit": 2, "trim": 3, "watch": 4, "hold": 5}
MODE_LABELS = {"intraday": "盘中实时", "close": "收盘综合"}


def summarize_portfolio(portfolio: dict[str, Any], items: list[dict[str, Any]], mode: str, phase: dict[str, Any],
                        market: dict[str, Any] | None = None, generated_at: str | None = None) -> dict[str, Any]:
    """组合级汇总：总览 + 按优先级排序的操作清单 + 风险提示。"""
    market = market or {}
    ok_items = [x for x in items if x and x.get("ok")]
    cash = _f(portfolio.get("cash")) or 0.0
    mv = sum(_f(x.get("market_value")) or 0.0 for x in ok_items)
    cost_value = sum(_f(x.get("cost_value")) or 0.0 for x in ok_items)
    pnl = mv - cost_value
    total = cash + mv
    winners = [x for x in ok_items if (x.get("pnl_pct") or 0) > 0]
    losers = [x for x in ok_items if (x.get("pnl_pct") or 0) < 0]
    worst = min(ok_items, key=lambda x: x.get("pnl_pct") or 0) if ok_items else None
    best = max(ok_items, key=lambda x: x.get("pnl_pct") or 0) if ok_items else None
    action_list = sorted(ok_items, key=lambda x: (ACTION_ORDER.get(x["verdict"]["action"], 9), -(x.get("score") or 0)))
    action_counts: dict[str, int] = {}
    for x in ok_items:
        lbl = x["verdict"]["action_label"]
        action_counts[lbl] = action_counts.get(lbl, 0) + 1
    alerts: list[dict[str, Any]] = []
    pos_pct = mv / total * 100.0 if total > 0 else 0.0
    if ok_items:
        if pos_pct > 80:
            alerts.append({"level": "warn", "text": f"总仓位 {pos_pct:.1f}% 偏高（现金 {cash:,.2f} 元），注意留足现金应对波动"})
        for x in ok_items:
            w = (x.get("market_value") or 0) / mv * 100.0 if mv > 0 else 0.0
            if w >= 40 and len(ok_items) > 1:
                alerts.append({"level": "warn", "text": f"{x['name']} {x['code']} 占持仓市值 {w:.1f}%，单票集中度偏高"})
        if len(losers) >= 2:
            alerts.append({"level": "info", "text": f"持仓中 {len(losers)} 只浮亏（占 {len(losers)}/{len(ok_items)}），注意弱势股及时执行止损"})
        no_stop = [x for x in ok_items if x.get("saved", {}).get("stop_loss") in (None, "")]
        if no_stop:
            alerts.append({"level": "info", "text": f"{len(no_stop)} 只持仓尚未在台账设置止损价：{'、'.join(x['name'] for x in no_stop[:4])}{' 等' if len(no_stop) > 4 else ''}，可逐只点「采纳止损」"})
        urgent = [x for x in ok_items if x["verdict"]["action"] in ("stop", "reduce", "take_profit", "trim")]
        if urgent:
            alerts.insert(0, {"level": "danger", "text": f"{len(urgent)} 只触发操作信号：{'、'.join(x['name'] + '(' + x['verdict']['action_label'] + ')' for x in urgent[:5])}"})
    if not market.get("allow_new_positions"):
        alerts.append({"level": "info", "text": "大盘环境当前不允许新开仓，以上操作仅针对已持仓的止盈/止损/减仓，不构成加仓建议"})
    # 策略方案汇总：清仓/减仓/加仓/做T 各自可行数量（来自 position_strategy）
    strategy_counts = {"clear": 0, "reduce": 0, "add": 0, "t_trade": 0}
    for x in ok_items:
        s = (x.get("strategy") or {}).get("summary") or {}
        if s.get("clear"):
            strategy_counts["clear"] += 1
        if s.get("reduce"):
            strategy_counts["reduce"] += 1
        if s.get("add"):
            strategy_counts["add"] += 1
        if s.get("t_trade"):
            strategy_counts["t_trade"] += 1
    if ok_items:
        parts = []
        if strategy_counts["clear"]:
            parts.append(f"需清仓 {strategy_counts['clear']} 只")
        if strategy_counts["reduce"]:
            parts.append(f"建议减仓 {strategy_counts['reduce']} 只")
        parts.append(f"可加仓 {strategy_counts['add']} 只" + ("（大盘闸门未过）" if not market.get("allow_new_positions") and strategy_counts["add"] == 0 else ""))
        parts.append(f"可做T {strategy_counts['t_trade']} 只")
        alerts.append({"level": "info", "text": "策略方案汇总：" + " · ".join(parts)})
    stale = any((x.get("quote") or {}).get("is_today") is False for x in ok_items)
    if stale:
        qt = next((x.get("quote") or {}).get("quote_time") for x in ok_items if (x.get("quote") or {}).get("quote_time"))
        alerts.append({"level": "warn", "text": f"行情时间 {qt or '—'} 不是今日数据（非交易日/未开盘），当前展示的是最近交易日收盘口径，不是实时盘中价"})
    return {
        "mode": mode, "mode_label": MODE_LABELS.get(mode, mode),
        "phase": phase, "generated_at": generated_at or datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "quote_stale": stale,
        "count": len(ok_items), "failed": [x for x in items if x and x.get("ok") is False],
        "overview": {
            "cash": _r(cash), "market_value": _r(mv), "cost_value": _r(cost_value), "pnl": _r(pnl),
            "pnl_pct": _r(pnl / cost_value * 100.0) if cost_value > 0 else None,
            "total_assets": _r(total), "position_pct": _r(pos_pct),
            "winners": len(winners), "losers": len(losers),
            "best": {"code": best["code"], "name": best["name"], "pnl_pct": best.get("pnl_pct")} if best else None,
            "worst": {"code": worst["code"], "name": worst["name"], "pnl_pct": worst.get("pnl_pct")} if worst else None,
            "avg_score": _r(sum(x.get("score") or 0 for x in ok_items) / len(ok_items), 1) if ok_items else None,
        },
        "action_counts": action_counts,
        "action_list": [{"code": x["code"], "name": x["name"], "action": x["verdict"]["action"], "action_label": x["verdict"]["action_label"], "tone": x["verdict"]["tone"], "one_liner": x["verdict"]["one_liner"], "score": x.get("score"), "grade": x.get("grade"), "price": x.get("price"), "pnl_pct": x.get("pnl_pct"), "stop_loss": x.get("stop_loss"),
                         "badges": (x.get("strategy") or {}).get("badges") or [], "strategy_summary": (x.get("strategy") or {}).get("summary") or {}} for x in action_list],
        "strategy_counts": strategy_counts,
        "alerts": alerts,
        "market": {k: market.get(k) for k in ("label", "state", "score", "allow_new_positions", "max_total_position_pct", "headline", "as_of")} if market else {},
        "items": ok_items,
        "disclaimer": "规则化研究参考，不构成投资建议；A 股 T+1，不自动下单。盘中模式基于实时行情快照，收盘模式基于最近交易日收盘数据。",
    }
