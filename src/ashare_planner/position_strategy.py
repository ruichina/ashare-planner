"""持仓策略引擎（纯函数，无 IO）：为真实持仓给出清仓 / 减仓 / 加仓 / 做T 四类结构化方案。

设计：
    - 输入：持仓（成本/股数/现价/止损止盈）、实时行情快照、日K指标、止损止盈档位、市场环境、组合（现金/总资产/市值）、费率配置；
    - 输出：strategy = {clear, reduce, add, t_trade, badges, summary}，每类方案包含 eligible、关键价位、股数/金额、条件与不可行原因；
    - 只做研究参考，不自动下单；股数一律按整手（100 股）向下取整。
"""

from __future__ import annotations

import math
from typing import Any

DEFAULTS: dict[str, Any] = {
    "t_share_ratio": 1.0 / 3.0,     # 做 T 使用底仓比例（1/3）
    "t_min_amplitude_pct": 2.0,     # 5 日平均振幅下限
    "t_max_amplitude_pct": 6.0,     # 振幅上限（用于计算半振幅）
    "t_min_stop_distance_pct": 1.0, # 距止损不足该百分比不做 T
    "reduce_tiers": [0.30, 0.40, 0.30],
    "add_first_ratio": 0.33,        # 加仓首档：现有持仓的 1/3
    "add_second_ratio": 0.17,       # 加仓次档
    "add_pullback_tolerance_pct": 1.5,  # 回踩至 MA5/MA10 附近 ±1.5% 视为到位
    "add_min_market_cap_pct": 30.0,     # 大盘允许总仓位上限需 > 30% 才允许加仓
    "fees": {
        "commission_rate": 0.00025, "min_commission_yuan": 5.0, "stamp_duty_rate": 0.0005,
        "transfer_fee_rate": 0.00001, "slippage_bps": 5.0,
    },
}
LOT = 100


def _f(v: Any) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _r(v: float | None, digits: int = 2) -> float | None:
    return None if v is None else round(float(v), digits)


def _lot(shares: float) -> int:
    """整手向下取整（100 股）。"""
    if shares <= 0:
        return 0
    return int(math.floor(shares / LOT + 1e-6)) * LOT


def _fees(cfg: dict[str, Any]) -> dict[str, float]:
    src = (cfg or {}).get("fees") or {}
    d = DEFAULTS["fees"]
    return {k: float(src.get(k, d[k])) for k in d}


def _buy_fee(amount: float, f: dict[str, float]) -> float:
    """买入费用：佣金（最低 5 元）+ 过户费。"""
    commission = max(amount * f["commission_rate"], f["min_commission_yuan"])
    transfer = amount * f["transfer_fee_rate"]
    return round(commission + transfer, 2)


def _sell_fee(amount: float, f: dict[str, float]) -> float:
    """卖出费用：佣金（最低 5 元）+ 印花税 + 过户费。"""
    commission = max(amount * f["commission_rate"], f["min_commission_yuan"])
    stamp = amount * f["stamp_duty_rate"]
    transfer = amount * f["transfer_fee_rate"]
    return round(commission + stamp + transfer, 2)


def _merge_cfg(cfg: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(DEFAULTS)
    for k, v in (cfg or {}).items():
        if k == "fees" and isinstance(v, dict):
            out["fees"] = {**DEFAULTS["fees"], **v}
        elif v is not None:
            out[k] = v
    return out


# ---------------------------------------------------------------- 清仓
def _plan_clear(price: float, cost: float, shares: int, pnl_pct: float, stop: float, ind: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """清仓：止损/破位/深亏破 MA20 任一触发。"""
    ma10, ma20 = _f(ind.get("ma10")), _f(ind.get("ma20"))
    vr = _f(ind.get("volume_ratio"))
    low20 = _f(ind.get("low_20"))
    data_ok = bool(ind.get("data_ok"))
    above20 = price > ma20 if (ma20 and data_ok) else None
    triggers: list[str] = []
    if price <= stop:
        triggers.append(f"现价 {price:.2f} ≤ 止损价 {stop:.2f}")
    if data_ok and above20 is False and pnl_pct <= -5.0:
        triggers.append(f"跌破 MA20（{ma20:.2f}）且浮亏 {pnl_pct:+.2f}% ≤ -5%")
    if data_ok and above20 is False and low20 and price < low20 * 0.99 and (vr or 0) >= 1.5:
        triggers.append(f"放量（量比 {vr:.2f}）跌破 20 日平台下沿 {low20:.2f}")
    if data_ok and above20 is False and ma10 and price < ma10 and pnl_pct <= -8.0:
        triggers.append(f"浮亏 {pnl_pct:+.2f}% 且跌破 MA10/MA20，趋势走弱")
    eligible = bool(triggers)
    pnl_amt = (price - cost) * shares
    return {
        "eligible": eligible, "label": "清仓", "price": _r(price, 3), "shares": shares,
        "pnl_amt": _r(pnl_amt, 2), "pnl_pct": _r(pnl_pct, 2),
        "conditions": triggers, "reason": "；".join(triggers) if triggers else f"未触发：现价 {price:.2f} 在止损价 {stop:.2f} 上方",
        "execution": f"盘中触及止损价 {stop:.2f} 按止损价离场；收盘跌破则次日开盘清仓，不扛单、不补仓摊薄",
        "stop_ref": _r(stop, 2),
    }


# ---------------------------------------------------------------- 减仓
def _plan_reduce(price: float, cost: float, shares: int, pnl_pct: float, stop: float, targets: list[dict[str, Any]],
                 ind: dict[str, Any], quote: dict[str, Any], mode: str, cfg: dict[str, Any], saved_tp: float | None = None) -> dict[str, Any]:
    """减仓：到三档目标分批减；盘中冲高回落、加速段锁利、破位减半。"""
    tiers: list[dict[str, Any]] = []
    ratios = list(cfg.get("reduce_tiers") or [0.30, 0.40, 0.30])
    # 1) 三档目标减仓（台账止盈价作为第一目标优先）
    for i, t in enumerate(targets[:3]):
        tp = _f(t.get("price"))
        if tp is None:
            continue
        ratio = float(t.get("reduce_ratio") or (ratios[i] if i < len(ratios) else 0.0))
        label = t.get("label") or f"第{i + 1}目标"
        hit = price >= tp or (i == 0 and mode == "intraday" and quote.get("is_today") is True and (_f(quote.get("high")) or 0) >= tp)
        tier_shares = _lot(shares * ratio)
        tiers.append({
            "trigger": f"触及{label} {tp:.2f}" + ("（已到）" if hit else "（未到）"), "price": _r(tp, 2), "ratio": ratio,
            "shares": tier_shares, "amount": _r(tier_shares * tp, 2), "hit": bool(hit), "kind": "target",
            "anchor": t.get("anchor") or "",
        })
    # 2) 盘中冲高回落（仅当日实时）
    high = _f(quote.get("high")) if quote else None
    if mode == "intraday" and quote and quote.get("is_today") is True and high and price < high * 0.975 and pnl_pct > 0:
        tiers.append({"trigger": f"盘中冲高 {high:.2f} 回落至 {price:.2f}（回落 {(high - price) / high * 100:.1f}%）", "price": _r(price, 2),
                      "ratio": 0.3333, "shares": _lot(shares / 3.0), "amount": _r(_lot(shares / 3.0) * price, 2), "hit": True, "kind": "intraday_fade", "anchor": "冲高回落先兑现 1/3"})
    # 3) 浮盈≥25% 且加速段 → 减 1/3 锁利（阶段由 build_strategy 自算并写入 ind["stage"]）
    stage = str(ind.get("stage") or "")
    if pnl_pct >= 25 and stage == "accelerating":
        tiers.append({"trigger": f"浮盈 {pnl_pct:+.2f}% ≥ 25% 且处于加速高波动段", "price": _r(price, 2), "ratio": 0.3333,
                      "shares": _lot(shares / 3.0), "amount": _r(_lot(shares / 3.0) * price, 2), "hit": True, "kind": "profit_lock", "anchor": "先减 1/3 落袋锁利"})
    # 4) 浮盈≥5% 但跌破 MA20 → 减半
    ma20 = _f(ind.get("ma20"))
    data_ok = bool(ind.get("data_ok"))
    if data_ok and ma20 and price < ma20 and pnl_pct >= 5:
        tiers.append({"trigger": f"浮盈 {pnl_pct:+.2f}% 但跌破 MA20（{ma20:.2f}），趋势转弱", "price": _r(price, 2), "ratio": 0.5,
                      "shares": _lot(shares * 0.5), "amount": _r(_lot(shares * 0.5) * price, 2), "hit": True, "kind": "trend_break", "anchor": "先减半保护利润"})
    # 只保留股数>0的可行档；不可行档给出原因
    feasible = [t for t in tiers if t["shares"] > 0]
    skipped = [t for t in tiers if t["shares"] <= 0]
    for t in skipped:
        t["note"] = f"股数不足 1 手（持仓 {shares} 股 × {t['ratio'] * 100:.0f}% = {shares * t['ratio']:.0f} 股）"
    # 合计比例上限 100%
    total_ratio = sum(t["ratio"] for t in feasible)
    triggered = [t for t in feasible if t["hit"]]
    return {
        "eligible": bool(feasible), "label": "减仓", "tiers": feasible, "skipped": skipped, "total_ratio": _r(min(1.0, total_ratio), 3),
        "triggered": [{"trigger": t["trigger"], "price": t["price"], "shares": t["shares"], "ratio": t["ratio"], "kind": t["kind"]} for t in triggered],
        "reason": "已触发：" + "；".join(t["trigger"] for t in triggered) if triggered else ("到目标/出现走弱信号时按档位分批减仓" if feasible else "持仓不足 1 手，无法按比例减仓"),
    }


# ---------------------------------------------------------------- 加仓
def _plan_add(price: float, cost: float, shares: int, pnl_pct: float, stop: float, ind: dict[str, Any], market: dict[str, Any] | None,
              portfolio: dict[str, Any] | None, cfg: dict[str, Any]) -> dict[str, Any]:
    """加仓：市场允许 + 趋势完好 + 回踩支撑不追高 + 仓位/现金合规；否则列出 blockers。"""
    market = market or {}
    portfolio = portfolio or {}
    blockers: list[str] = []
    allow = bool(market.get("allow_new_positions", False))
    cap = _f(market.get("max_total_position_pct"))
    label = str(market.get("label") or "")
    state = str(market.get("state") or "")
    if not allow:
        blockers.append(f"大盘风控：{label or state or '禁止新开仓'}（allow_new_positions=False）")
    if cap is not None and cap <= float(cfg.get("add_min_market_cap_pct", 30.0)):
        blockers.append(f"大盘允许总仓位上限 {cap:g}% ≤ {float(cfg.get('add_min_market_cap_pct', 30.0)):g}%，弱市不加仓")
    # 趋势
    data_ok = bool(ind.get("data_ok"))
    ma5, ma10, ma20, ma60 = (_f(ind.get(k)) for k in ("ma5", "ma10", "ma20", "ma60"))
    aligned = bool(ind.get("ma_aligned"))
    if not data_ok:
        blockers.append("日K指标不足，无法确认趋势")
    else:
        if not (ma20 and price > ma20):
            blockers.append(f"现价 {price:.2f} 低于 MA20（{ma20:.2f}），趋势未确认")
        if not aligned:
            blockers.append("均线未多头排列（MA5≥MA10≥MA20 未满足）")
        if ma60 and price < ma60:
            blockers.append(f"现价低于 MA60（{ma60:.2f}）")
    # 位置：回踩 MA5/MA10/MA20 支撑附近（±tol），不追高
    tol = float(cfg.get("add_pullback_tolerance_pct", 1.5))
    supports = [v for v in (ma5, ma10, ma20) if v]
    near = any(abs(price - s) / s * 100 <= tol for s in supports) if supports else False
    if data_ok and not near:
        blockers.append(f"现价 {price:.2f} 未回踩至 MA5/MA10/MA20 支撑 ±{tol:g}% 内，不追高")
    # 盈亏纪律：浮亏超过 3% 不摊薄
    if pnl_pct <= -3.0:
        blockers.append(f"浮亏 {pnl_pct:+.2f}% ≤ -3%，不补仓摊薄")
    # 仓位约束
    cash = _f(portfolio.get("cash")) or 0.0
    total_assets = _f(portfolio.get("total_assets")) or 0.0
    market_value = _f(portfolio.get("market_value")) or 0.0
    max_single_pct = _f(portfolio.get("max_single_position_pct")) or 25.0
    max_total_pct = _f(portfolio.get("max_total_position_pct")) or 80.0
    min_cash_pct = _f(portfolio.get("min_cash_reserve_pct")) or 20.0
    mv = price * shares
    weight_pct = (mv / market_value * 100.0) if market_value > 0 else 0.0
    position_pct = (market_value / total_assets * 100.0) if total_assets > 0 else 0.0
    if weight_pct >= max_single_pct:
        blockers.append(f"单票占持仓市值 {weight_pct:.1f}% ≥ 单票上限 {max_single_pct:g}%，不加仓")
    if position_pct >= max_total_pct:
        blockers.append(f"总仓位 {position_pct:.1f}% ≥ 上限 {max_total_pct:g}%，不加仓")
    reserve_need = total_assets * min_cash_pct / 100.0 if total_assets > 0 else 0.0
    if cash <= reserve_need + 0.01:
        blockers.append(f"可用现金 {cash:,.2f} 元 ≤ 现金底线 {reserve_need:,.2f} 元（{min_cash_pct:g}%），无钱加仓")
    # 加仓档位：第一档 max(MA5, MA10) 回踩位；第二档 MA20
    first_price = _r(max([v for v in (ma5, ma10) if v] or [price]), 2)
    second_price = _r(ma20 if ma20 else price * 0.95, 2)
    first_ratio = float(cfg.get("add_first_ratio", 0.33))
    second_ratio = float(cfg.get("add_second_ratio", 0.17))
    tiers: list[dict[str, Any]] = []
    for ratio, tp, note in ((first_ratio, first_price, "回踩 MA5/MA10 支撑区缩量企稳"), (second_ratio, second_price, "回踩 MA20 不破")):
        if tp is None:
            continue
        sh = _lot(shares * ratio)
        amt = round(sh * tp, 2)
        tiers.append({"price": _r(tp, 2), "ratio": ratio, "shares": sh, "amount": _r(amt, 2), "note": note})
    # 现金/仓位是否足够执行第一档
    first_tier = tiers[0] if tiers else None
    if first_tier and first_tier["shares"] > 0:
        need = first_tier["amount"] + _buy_fee(first_tier["amount"], _fees(cfg))
        if need > cash - reserve_need:
            blockers.append(f"第一档加仓需 {need:,.2f} 元（含费），可用现金扣除底线后仅 {max(0.0, cash - reserve_need):,.2f} 元")
        projected_value = market_value + first_tier["amount"]
        if total_assets > 0 and projected_value / total_assets * 100.0 > max_total_pct:
            blockers.append(f"加仓后总仓位 {projected_value / total_assets * 100.0:.1f}% 将超过上限 {max_total_pct:g}%")
    elif first_tier and first_tier["shares"] == 0:
        blockers.append(f"按持仓 {shares} 股 × {first_ratio * 100:.0f}% 不足 1 手（100 股），无法加仓")
    # 加仓后新成本、新止损
    new_avg = None
    new_stop = None
    if first_tier and first_tier["shares"] > 0:
        total_sh = shares + first_tier["shares"]
        new_avg = round((cost * shares + first_tier["price"] * first_tier["shares"]) / total_sh, 4)
        # 新止损取原止损与 MA20 下方 2% 的较紧保护（较高者），但必须低于新成本（保本），且不高于新成本 × 0.97
        cand = [v for v in (stop, (ma20 or stop) * 0.98) if v and v > 0]
        new_stop = _r(min(max(cand), new_avg * 0.97), 2)
    eligible = not blockers
    return {
        "eligible": eligible, "label": "加仓", "blockers": blockers, "tiers": tiers,
        "first_tier": first_tier, "new_avg_cost": new_avg, "new_stop": new_stop,
        "weight_pct": _r(weight_pct, 1), "position_pct": _r(position_pct, 1),
        "reason": "满足趋势、回踩支撑、仓位与现金约束，可按档位分批加仓" if eligible else "不可加仓：" + "；".join(blockers),
    }


# ---------------------------------------------------------------- 做 T
def _plan_t(price: float, cost: float, shares: int, pnl_pct: float, stop: float, ind: dict[str, Any], quote: dict[str, Any], mode: str,
            cfg: dict[str, Any], market: dict[str, Any] | None = None) -> dict[str, Any]:
    """做 T：优先反 T（用底仓先高抛后回补），现金充足且价格在日内低位时给正 T 备选。"""
    market = market or {}
    blockers: list[str] = []
    swing_raw = _f(ind.get("swing_pct"))
    ma5, ma10, ma20 = (_f(ind.get(k)) for k in ("ma5", "ma10", "ma20"))
    atr = _f(ind.get("atr")) or 0.0
    min_amp = float(cfg.get("t_min_amplitude_pct", 2.0))
    max_amp = float(cfg.get("t_max_amplitude_pct", 6.0))
    min_stop_dist = float(cfg.get("t_min_stop_distance_pct", 1.0))
    fees = _fees(cfg)
    if shares < 200:
        blockers.append(f"持股 {shares} 股不足 200 股，拿不出 100 股做 T")
    if swing_raw is None:
        blockers.append("缺少近 5 日振幅数据，无法评估做 T 空间")
    elif swing_raw < min_amp:
        blockers.append(f"近 5 日平均振幅仅 {swing_raw:.2f}% < {min_amp:g}%，日内价差不够覆盖手续费与滑点")
    if stop and price <= stop * (1 + min_stop_dist / 100.0):
        blockers.append(f"现价 {price:.2f} 距止损 {stop:.2f} 不足 {min_stop_dist:g}%，已进入止损区，先按纪律处理仓位，不做 T")
    if not quote:
        blockers.append("缺少实时行情，无法给做 T 价位")
    # 涨停/跌停不追
    limit_up, limit_down = _f(quote.get("limit_up")), _f(quote.get("limit_down"))
    if limit_up and price >= limit_up * 0.999:
        blockers.append(f"现价 {price:.2f} 已涨停（涨停价 {limit_up:.2f}）：封板时高抛后大概率难以回补，易卖飞底仓，不做 T")
    if limit_down and price <= limit_down * 1.001:
        blockers.append(f"现价 {price:.2f} 已跌停（跌停价 {limit_down:.2f}）：流动性差、回补不可控，不做 T")
    if blockers:
        return {"eligible": False, "label": "做 T", "blockers": blockers, "reason": "不可做 T：" + "；".join(blockers), "t_type": None}
    use_swing = min(max(float(swing_raw or 2.5), 1.2), max_amp)
    half = use_swing / 2.0
    # 反 T（先卖后买）：高抛价取 现价×(1+半振幅) 与 MA5 上方 0.5×ATR 的较高者（但不超过 现价×(1+半振幅×1.2)）
    sell_base = price * (1 + half / 100.0)
    sell_ma5 = (ma5 + 0.5 * atr) if ma5 and atr else 0.0
    sell_price = max(sell_base, sell_ma5) if sell_ma5 and sell_ma5 < price * (1 + half * 1.2 / 100.0) else sell_base
    buy_base = price * (1 - half / 100.0)
    buy_ma10 = ma10 if ma10 and ma10 < price else 0.0
    buy_price = max(buy_base, buy_ma10) if buy_ma10 and buy_ma10 > price * (1 - half * 1.2 / 100.0) else buy_base
    sell_price, buy_price = round(sell_price, 2), round(buy_price, 2)
    t_shares = min(shares, _lot(shares * float(cfg.get("t_share_ratio", 1.0 / 3.0))) or min(shares, LOT))
    sell_amt = sell_price * t_shares
    buy_amt = buy_price * t_shares
    fee = round(_sell_fee(sell_amt, fees) + _buy_fee(buy_amt, fees), 2)
    spread = round((sell_price - buy_price) * t_shares, 2)
    net = round(spread - fee, 2)
    slip = round(price * float(fees.get("slippage_bps", 5.0)) / 10000.0 * t_shares * 2, 2)
    spread_pct = round((sell_price / price - 1.0) * 100.0 + (1.0 - buy_price / price) * 100.0, 2)
    # 正 T 备选：现金充足、现价接近日内低点时
    cash = _f((market or {}).get("cash")) or 0.0
    low = _f(quote.get("low")); high = _f(quote.get("high"))
    intraday_pos = ((price - low) / (high - low)) if (low and high and high > low) else None
    forward = None
    if cash >= buy_amt * 1.05 and intraday_pos is not None and intraday_pos <= 0.35:
        forward = {"buy_price": buy_price, "sell_price": sell_price, "shares": t_shares, "est_fee": fee, "est_profit": net,
                   "note": "现价处于日内低位且现金充足：可先低买后高卖（正 T，需 T+1 可卖）"}
    fresh = quote.get("is_today") is True
    intraday_note = ("盘中实时口径：高抛/回补以当日分时与量能为准，跌破回补价不补则视为减仓" if mode == "intraday" and fresh
                     else ("收盘口径：以下为次日做 T 预案，非当日实时分时" if mode == "close" else "当前行情非当日实时（最近交易日收盘），以下为基于收盘数据的做 T 预案，不代表盘中实时机会"))
    return {
        "eligible": True, "label": "做 T", "t_type": "reverse_t", "type_label": "反 T（先高抛后回补，用底仓）",
        "sell_price": sell_price, "buy_price": buy_price, "shares": t_shares, "spread_pct": spread_pct,
        "gross_profit": spread, "est_fee": fee, "est_slippage": slip, "est_net": net,
        "est_net_after_slippage": round(net - slip, 2),
        "swing_pct": _r(use_swing, 2), "raw_swing_pct": _r(swing_raw, 2),
        "sell_anchor": f"现价×(1+半振幅 {half:.2f}%) 与 MA5+0.5×ATR 取高", "buy_anchor": f"现价×(1−半振幅 {half:.2f}%) 与 MA10 支撑取高",
        "intraday_position": _r(intraday_pos, 2) if intraday_pos is not None else None,
        "forward_t": forward,
        "conditions": [
            f"反 T：在 {sell_price:.2f} 附近先高抛 {t_shares} 股（底仓 1/3），回落到 {buy_price:.2f} 附近回补 {t_shares} 股，赚取约 {spread_pct:.2f}% 价差",
            f"费用估算：佣金+印花税+过户费约 {fee:.2f} 元，滑点估算 {slip:.2f} 元，扣费后净收益约 {net - slip:+.2f} 元（价差 {spread:+.2f} 元）",
            f"T+1 约束：A 股当日买入不可卖出；反 T 只能用已有底仓（{shares} 股中拿 {t_shares} 股），回补后恢复原仓位",
            f"失败应对：若高抛后不回落反而放量突破，{t_shares} 股视为减仓、不追回；若跌破止损 {stop:.2f} 不做 T、先止损；底仓不动",
            intraday_note,
        ],
        "reason": f"{intraday_note} 反 T：高抛 {sell_price:.2f} / 回补 {buy_price:.2f}，{t_shares} 股，扣费后净收益约 {net - slip:+.2f} 元",
    }


# ---------------------------------------------------------------- 入口
def build_strategy(pos: dict[str, Any], quote: dict[str, Any] | None = None, indicators: dict[str, Any] | None = None,
                   levels: dict[str, Any] | None = None, mode: str = "close", market: dict[str, Any] | None = None,
                   portfolio: dict[str, Any] | None = None, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """为一只有持仓生成四类结构化策略方案 + 徽章摘要。"""
    quote = quote or {}
    indicators = indicators or {}
    levels = levels or {}
    cfg = _merge_cfg(cfg)
    cost = _f(pos.get("cost_price")) or 0.0
    shares = int(_f(pos.get("shares")) or 0)
    price = _f(quote.get("price")) or _f(pos.get("last_price")) or cost
    pnl_pct = ((price / cost - 1.0) * 100.0) if cost > 0 else 0.0
    stop = _f(levels.get("stop_loss")) or 0.0
    targets = list(levels.get("take_profit_targets") or [])
    saved_tp = _f(pos.get("take_profit"))
    if saved_tp and saved_tp > 0 and targets:
        # 台账已采纳止盈价作为第一目标
        targets[0] = {**targets[0], "price": saved_tp, "anchor": targets[0].get("anchor") or "台账止盈价"}
    saved_stop = _f(pos.get("stop_loss"))
    if saved_stop and saved_stop > 0 and saved_stop < price:
        stop = max(stop, saved_stop) if stop else saved_stop
    ind = dict(indicators or {})
    ind["data_ok"] = bool(ind.get("data_ok", all(ind.get(k) for k in ("ma5", "ma10", "ma20", "atr"))))
    if ind.get("stage") is None and levels.get("stage"):
        ind["stage"] = levels.get("stage")
    # 策略层自算趋势阶段（优先于外部传入的 stage）：加速段 = 均线多头 + 20 日涨幅 ≥30% + ATR% ≥5%
    if ind.get("data_ok"):
        atr_pct = _f(ind.get("atr_pct")) or ((_f(ind.get("atr")) or 0.0) / price * 100.0 if price > 0 else 0.0)
        ret20 = _f(ind.get("ret20")) or 0.0
        aligned_now = bool(ind.get("ma_aligned")) or bool(ind.get("ma5") and ind.get("ma10") and ind.get("ma20") and ind["ma5"] >= ind["ma10"] >= ind["ma20"])
        above_now = ind.get("above_ma20")
        if above_now is None and ind.get("ma20"):
            above_now = price > float(ind["ma20"])
        if above_now and aligned_now and atr_pct >= 5.0 and ret20 >= 30.0:
            ind["stage"] = "accelerating"
    pf = dict(portfolio or {})
    mk = dict(market or {})
    if "cash" not in mk and "cash" in pf:
        mk["cash"] = pf.get("cash")
    clear = _plan_clear(price, cost, shares, pnl_pct, stop, ind, cfg)
    reduce_ = _plan_reduce(price, cost, shares, pnl_pct, stop, targets, ind, quote, mode, cfg, saved_tp=saved_tp)
    add = _plan_add(price, cost, shares, pnl_pct, stop, ind, mk, pf, cfg)
    t = _plan_t(price, cost, shares, pnl_pct, stop, ind, quote, mode, cfg, market=mk)
    # 徽章摘要
    badges: list[str] = []
    if clear["eligible"]:
        badges.append("需清仓")
    if reduce_["triggered"]:
        badges.append("建议减仓")
    elif reduce_["eligible"]:
        badges.append("可分批减仓")
    badges.append("可加仓" if add["eligible"] else "不可加仓")
    badges.append("可做T" if t["eligible"] else "不可做T")
    # 摘要：给操作清单/组合汇总用
    return {
        "clear": clear, "reduce": reduce_, "add": add, "t_trade": t,
        "badges": badges,
        "summary": {
            "clear": bool(clear["eligible"]),
            "reduce": bool(reduce_["triggered"]),
            "add": bool(add["eligible"]),
            "t_trade": bool(t["eligible"]),
            "add_blockers": add["blockers"][:3],
            "t_reason": t.get("reason"),
            "t_net": t.get("est_net_after_slippage") if t.get("eligible") else None,
        },
    }
